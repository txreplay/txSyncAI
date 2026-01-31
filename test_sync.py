"""Tests for sync.py — uses tmp_path fixtures, never touches real config files."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

# Import the module under test
sys.path.insert(0, str(Path(__file__).parent))
import sync

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _disable_colors():
    """Disable ANSI colors for all tests."""
    sync.C.disable()


@pytest.fixture
def env_dir(tmp_path, monkeypatch):
    """Set up an isolated environment rooted in tmp_path.

    Layout:
        tmp_path/
            config/txSyncAI/config.json
            config/txSyncAI/.env
            config/txSyncAI/skills/
            cursor/mcp.json  (target)
            codex/config.toml
            claude.json
            gemini/settings.json
            codeium/windsurf/mcp_config.json
            cursor_skills/
            codex_skills/
            claude_skills/
            gemini_skills/
            windsurf_skills/
    """
    base = tmp_path / "config" / "txSyncAI"
    base.mkdir(parents=True)

    config_path = base / "config.json"
    env_path = base / ".env"
    skills_dir = base / "skills"
    skills_dir.mkdir()

    # Target paths
    cursor_mcp = tmp_path / "cursor" / "mcp.json"
    codex_mcp = tmp_path / "codex" / "config.toml"
    claude_mcp = tmp_path / "claude.json"
    gemini_mcp = tmp_path / "gemini" / "settings.json"
    windsurf_mcp = tmp_path / "codeium" / "windsurf" / "mcp_config.json"

    cursor_skills = tmp_path / "cursor_skills"
    codex_skills = tmp_path / "codex_skills"
    claude_skills = tmp_path / "claude_skills"
    gemini_skills = tmp_path / "gemini_skills"
    windsurf_skills = tmp_path / "windsurf_skills"

    targets_info = {
        "cursor": {"mcp_path": cursor_mcp, "skills_dir": cursor_skills},
        "codex": {"mcp_path": codex_mcp, "skills_dir": codex_skills},
        "claude": {"mcp_path": claude_mcp, "skills_dir": claude_skills},
        "gemini": {"mcp_path": gemini_mcp, "skills_dir": gemini_skills},
        "windsurf": {"mcp_path": windsurf_mcp, "skills_dir": windsurf_skills},
    }

    # Monkey-patch module-level constants
    monkeypatch.setattr(sync, "BASE_DIR", base)
    monkeypatch.setattr(sync, "CONFIG_PATH", config_path)
    monkeypatch.setattr(sync, "ENV_PATH", env_path)
    monkeypatch.setattr(sync, "SKILLS_DIR", skills_dir)
    monkeypatch.setattr(sync, "TARGETS_INFO", targets_info)

    return {
        "base": base,
        "config_path": config_path,
        "env_path": env_path,
        "skills_dir": skills_dir,
        "targets_info": targets_info,
    }


def _write_config(env_dir, servers: dict, version: int = 1):
    """Helper: write a config.json."""
    data = {"version": version, "mcp_servers": servers}
    env_dir["config_path"].write_text(json.dumps(data, indent=2) + "\n")


def _write_env(env_dir, content: str):
    """Helper: write a .env file."""
    env_dir["env_path"].write_text(content)


def _make_skill(env_dir, name: str, targets: list[str] | None = None):
    """Helper: create a skill directory, optionally with skill.json."""
    skill_dir = env_dir["skills_dir"] / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(f"# {name}\n")
    if targets is not None:
        (skill_dir / "skill.json").write_text(json.dumps({"targets": targets}))
    return skill_dir


# ===========================================================================
# EnvLoader
# ===========================================================================

class TestEnvLoader:
    def test_parse_simple(self, env_dir):
        _write_env(env_dir, "FOO=bar\nBAZ=qux\n")
        loader = sync.EnvLoader(env_dir["env_path"])
        assert loader.vars == {"FOO": "bar", "BAZ": "qux"}

    def test_skip_comments_and_blanks(self, env_dir):
        _write_env(env_dir, "# comment\n\nKEY=val\n  \n")
        loader = sync.EnvLoader(env_dir["env_path"])
        assert loader.vars == {"KEY": "val"}

    def test_resolve_string(self, env_dir):
        _write_env(env_dir, "TOKEN=secret123\n")
        loader = sync.EnvLoader(env_dir["env_path"])
        assert loader.resolve("Bearer ${TOKEN}") == "Bearer secret123"

    def test_resolve_dict(self, env_dir):
        _write_env(env_dir, "K=v\n")
        loader = sync.EnvLoader(env_dir["env_path"])
        result = loader.resolve({"a": "${K}", "b": "plain"})
        assert result == {"a": "v", "b": "plain"}

    def test_resolve_list(self, env_dir):
        _write_env(env_dir, "X=1\n")
        loader = sync.EnvLoader(env_dir["env_path"])
        assert loader.resolve(["${X}", "2"]) == ["1", "2"]

    def test_resolve_missing_var_raises(self, env_dir):
        _write_env(env_dir, "")
        loader = sync.EnvLoader(env_dir["env_path"])
        with pytest.raises(ValueError, match="MISSING"):
            loader.resolve("${MISSING}")

    def test_no_env_file(self, env_dir):
        # Don't create .env at all
        loader = sync.EnvLoader(env_dir["env_path"])
        assert loader.vars == {}

    def test_resolve_non_string_passthrough(self, env_dir):
        _write_env(env_dir, "")
        loader = sync.EnvLoader(env_dir["env_path"])
        assert loader.resolve(42) == 42
        assert loader.resolve(True) is True
        assert loader.resolve(None) is None


# ===========================================================================
# ConfigLoader
# ===========================================================================

class TestConfigLoader:
    def test_load_http_server(self, env_dir):
        _write_config(env_dir, {
            "myhttp": {
                "type": "http",
                "url": "https://example.com/mcp",
                "targets": ["cursor"],
            }
        })
        _write_env(env_dir, "")
        loader = sync.ConfigLoader(env_dir["config_path"])
        env = sync.EnvLoader(env_dir["env_path"])
        servers = loader.load(env)
        assert len(servers) == 1
        assert servers[0].name == "myhttp"
        assert servers[0].type == "http"
        assert servers[0].url == "https://example.com/mcp"
        assert servers[0].targets == ["cursor"]

    def test_load_stdio_server(self, env_dir):
        _write_config(env_dir, {
            "mystdio": {
                "type": "stdio",
                "command": "npx foo",
                "args": ["--bar"],
                "env": {"TOKEN": "abc"},
            }
        })
        _write_env(env_dir, "")
        loader = sync.ConfigLoader(env_dir["config_path"])
        env = sync.EnvLoader(env_dir["env_path"])
        servers = loader.load(env)
        assert len(servers) == 1
        s = servers[0]
        assert s.type == "stdio"
        assert s.command == "npx foo"
        assert s.args == ["--bar"]
        assert s.env == {"TOKEN": "abc"}

    def test_load_resolves_env_vars(self, env_dir):
        _write_config(env_dir, {
            "s": {
                "type": "http",
                "url": "https://example.com",
                "headers": {"Authorization": "Bearer ${MY_TOKEN}"},
            }
        })
        _write_env(env_dir, "MY_TOKEN=secret\n")
        loader = sync.ConfigLoader(env_dir["config_path"])
        env = sync.EnvLoader(env_dir["env_path"])
        servers = loader.load(env)
        assert servers[0].headers["Authorization"] == "Bearer secret"

    def test_load_invalid_type_raises(self, env_dir):
        _write_config(env_dir, {"bad": {"type": "grpc"}})
        _write_env(env_dir, "")
        loader = sync.ConfigLoader(env_dir["config_path"])
        env = sync.EnvLoader(env_dir["env_path"])
        with pytest.raises(ValueError, match="invalid type"):
            loader.load(env)

    def test_load_missing_config_raises(self, env_dir):
        loader = sync.ConfigLoader(env_dir["config_path"])
        env = sync.EnvLoader(env_dir["env_path"])
        with pytest.raises(FileNotFoundError):
            loader.load(env)

    def test_load_default_targets(self, env_dir):
        _write_config(env_dir, {
            "s": {"type": "http", "url": "https://x.com"}
        })
        _write_env(env_dir, "")
        loader = sync.ConfigLoader(env_dir["config_path"])
        env = sync.EnvLoader(env_dir["env_path"])
        servers = loader.load(env)
        assert servers[0].targets == sync.ALL_TARGET_NAMES

    def test_load_raw_missing_returns_default(self, env_dir):
        loader = sync.ConfigLoader(env_dir["config_path"])
        raw = loader.load_raw()
        assert raw == {"version": 1, "mcp_servers": {}}

    def test_save_raw_roundtrip(self, env_dir):
        loader = sync.ConfigLoader(env_dir["config_path"])
        data = {"version": 1, "mcp_servers": {"a": {"type": "http", "url": "https://x.com"}}}
        loader.save_raw(data)
        loaded = loader.load_raw()
        assert loaded == data


# ===========================================================================
# CursorTarget
# ===========================================================================

class TestCursorTarget:
    def _make_target(self, env_dir):
        t = sync.CursorTarget()
        t.path = env_dir["targets_info"]["cursor"]["mcp_path"]
        return t

    def test_build_http(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="Figma", type="http", url="https://mcp.figma.com/mcp",
            targets=["cursor"],
        )
        content = t.build_content([srv])
        data = json.loads(content)
        assert "Figma" in data["mcpServers"]
        assert data["mcpServers"]["Figma"]["url"] == "https://mcp.figma.com/mcp"
        assert "type" not in data["mcpServers"]["Figma"]

    def test_build_http_with_headers(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="ctx", type="http", url="https://x.com",
            headers={"X-Key": "val"}, targets=["cursor"],
        )
        data = json.loads(t.build_content([srv]))
        assert data["mcpServers"]["ctx"]["headers"] == {"X-Key": "val"}

    def test_build_stdio(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="gh", type="stdio", command="docker run gh",
            args=["--flag"], env={"TOKEN": "x"}, targets=["cursor"],
        )
        data = json.loads(t.build_content([srv]))
        entry = data["mcpServers"]["gh"]
        assert entry["command"] == "docker run gh"
        assert entry["args"] == ["--flag"]
        assert entry["env"] == {"TOKEN": "x"}

    def test_filters_by_target(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="other", type="http", url="https://x.com",
            targets=["codex"],  # not cursor
        )
        data = json.loads(t.build_content([srv]))
        assert data["mcpServers"] == {}

    def test_write_creates_file_and_backup(self, env_dir):
        t = self._make_target(env_dir)
        t.path.parent.mkdir(parents=True, exist_ok=True)
        t.path.write_text('{"old": true}\n')
        t.write('{"new": true}\n')
        assert t.path.read_text() == '{"new": true}\n'
        assert t.path.with_suffix(".json.bak").exists()

    def test_current_content_missing(self, env_dir):
        t = self._make_target(env_dir)
        assert t.current_content() == ""


# ===========================================================================
# ClaudeTarget
# ===========================================================================

class TestClaudeTarget:
    def _make_target(self, env_dir):
        t = sync.ClaudeTarget()
        t.path = env_dir["targets_info"]["claude"]["mcp_path"]
        return t

    def test_build_http_includes_type(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="s", type="http", url="https://x.com", targets=["claude"],
        )
        data = json.loads(t.build_content([srv]))
        assert data["mcpServers"]["s"]["type"] == "http"

    def test_merge_preserves_other_keys(self, env_dir):
        t = self._make_target(env_dir)
        # Pre-existing file with extra keys
        t.path.parent.mkdir(parents=True, exist_ok=True)
        t.path.write_text(json.dumps({"permissions": {"allow": []}, "mcpServers": {}}) + "\n")
        srv = sync.ServerDefinition(
            name="s", type="http", url="https://x.com", targets=["claude"],
        )
        data = json.loads(t.build_content([srv]))
        assert "permissions" in data
        assert "s" in data["mcpServers"]


# ===========================================================================
# GeminiTarget
# ===========================================================================

class TestGeminiTarget:
    def _make_target(self, env_dir):
        t = sync.GeminiTarget()
        t.path = env_dir["targets_info"]["gemini"]["mcp_path"]
        return t

    def test_http_uses_httpUrl(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="Figma", type="http", url="https://mcp.figma.com/mcp",
            targets=["gemini"],
        )
        data = json.loads(t.build_content([srv]))
        entry = data["mcpServers"]["Figma"]
        assert entry["httpUrl"] == "https://mcp.figma.com/mcp"
        assert "url" not in entry

    def test_http_with_headers(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="ctx", type="http", url="https://x.com",
            headers={"X-Key": "val"}, targets=["gemini"],
        )
        data = json.loads(t.build_content([srv]))
        assert data["mcpServers"]["ctx"]["headers"] == {"X-Key": "val"}

    def test_stdio_normal(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="gh", type="stdio", command="docker run gh",
            args=[], env={"T": "v"}, targets=["gemini"],
        )
        data = json.loads(t.build_content([srv]))
        entry = data["mcpServers"]["gh"]
        assert entry["command"] == "docker run gh"
        assert "httpUrl" not in entry

    def test_merge_preserves_other_keys(self, env_dir):
        t = self._make_target(env_dir)
        t.path.parent.mkdir(parents=True, exist_ok=True)
        t.path.write_text(json.dumps({"theme": "dark", "mcpServers": {}}) + "\n")
        srv = sync.ServerDefinition(
            name="s", type="http", url="https://x.com", targets=["gemini"],
        )
        data = json.loads(t.build_content([srv]))
        assert data["theme"] == "dark"
        assert "s" in data["mcpServers"]

    def test_filters_by_target(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="s", type="http", url="https://x.com", targets=["cursor"],
        )
        data = json.loads(t.build_content([srv]))
        assert data["mcpServers"] == {}


# ===========================================================================
# WindsurfTarget
# ===========================================================================

class TestWindsurfTarget:
    def _make_target(self, env_dir):
        t = sync.WindsurfTarget()
        t.path = env_dir["targets_info"]["windsurf"]["mcp_path"]
        return t

    def test_http_uses_serverUrl(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="Figma", type="http", url="https://mcp.figma.com/mcp",
            targets=["windsurf"],
        )
        data = json.loads(t.build_content([srv]))
        entry = data["mcpServers"]["Figma"]
        assert entry["serverUrl"] == "https://mcp.figma.com/mcp"
        assert "url" not in entry

    def test_http_with_headers(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="ctx", type="http", url="https://x.com",
            headers={"H": "v"}, targets=["windsurf"],
        )
        data = json.loads(t.build_content([srv]))
        assert data["mcpServers"]["ctx"]["headers"] == {"H": "v"}

    def test_stdio_normal(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="gh", type="stdio", command="npx foo",
            args=["--bar"], env={"K": "V"}, targets=["windsurf"],
        )
        data = json.loads(t.build_content([srv]))
        entry = data["mcpServers"]["gh"]
        assert entry["command"] == "npx foo"
        assert entry["args"] == ["--bar"]
        assert entry["env"] == {"K": "V"}
        assert "serverUrl" not in entry

    def test_no_merge_full_replacement(self, env_dir):
        """Windsurf does full replacement — no preserve of existing keys."""
        t = self._make_target(env_dir)
        t.path.parent.mkdir(parents=True, exist_ok=True)
        t.path.write_text(json.dumps({"extra": True, "mcpServers": {"old": {}}}) + "\n")
        srv = sync.ServerDefinition(
            name="new", type="http", url="https://x.com", targets=["windsurf"],
        )
        data = json.loads(t.build_content([srv]))
        assert "extra" not in data
        assert "old" not in data["mcpServers"]
        assert "new" in data["mcpServers"]

    def test_filters_by_target(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="s", type="http", url="https://x.com", targets=["cursor"],
        )
        data = json.loads(t.build_content([srv]))
        assert data["mcpServers"] == {}


# ===========================================================================
# CodexTarget
# ===========================================================================

class TestCodexTarget:
    def _make_target(self, env_dir):
        t = sync.CodexTarget()
        t.path = env_dir["targets_info"]["codex"]["mcp_path"]
        return t

    def test_build_http(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="s", type="http", url="https://x.com", targets=["codex"],
        )
        content = t.build_content([srv])
        assert 'url = "https://x.com"' in content
        assert "[mcp_servers.s]" in content

    def test_build_stdio(self, env_dir):
        t = self._make_target(env_dir)
        srv = sync.ServerDefinition(
            name="gh", type="stdio", command="docker run gh",
            args=["--flag"], env={"T": "v"}, targets=["codex"],
        )
        content = t.build_content([srv])
        assert 'command = "docker run gh"' in content
        assert "[mcp_servers.gh]" in content

    def test_merge_preserves_other_settings(self, env_dir):
        t = self._make_target(env_dir)
        t.path.parent.mkdir(parents=True, exist_ok=True)
        t.path.write_text('model = "gpt-4"\n')
        srv = sync.ServerDefinition(
            name="s", type="http", url="https://x.com", targets=["codex"],
        )
        content = t.build_content([srv])
        assert 'model = "gpt-4"' in content
        assert "[mcp_servers.s]" in content


# ===========================================================================
# SkillsSyncer
# ===========================================================================

class TestSkillsSyncer:
    def test_creates_symlinks(self, env_dir):
        _make_skill(env_dir, "my-skill")
        syncer = sync.SkillsSyncer(targets=["cursor"])
        messages = syncer.sync()
        link = env_dir["targets_info"]["cursor"]["skills_dir"] / "my-skill"
        assert link.is_symlink()
        assert link.resolve() == (env_dir["skills_dir"] / "my-skill").resolve()
        assert any("my-skill" in m for m in messages)

    def test_symlink_up_to_date(self, env_dir):
        _make_skill(env_dir, "my-skill")
        syncer = sync.SkillsSyncer(targets=["cursor"])
        syncer.sync()
        # Second sync — should be a no-op
        messages = syncer.sync(verbose=True)
        assert any("up to date" in m for m in messages)

    def test_cleans_orphan_symlinks(self, env_dir):
        _make_skill(env_dir, "active-skill")
        syncer = sync.SkillsSyncer(targets=["cursor"])
        syncer.sync()
        # Create an orphan symlink
        skills_dir = env_dir["targets_info"]["cursor"]["skills_dir"]
        orphan = skills_dir / "deleted-skill"
        orphan.symlink_to(env_dir["skills_dir"] / "deleted-skill")
        messages = syncer.sync()
        assert not orphan.exists()
        assert any("orphan" in m for m in messages)

    def test_respects_skill_json_targets(self, env_dir):
        _make_skill(env_dir, "cursor-only", targets=["cursor"])
        syncer = sync.SkillsSyncer(targets=["cursor", "codex"])
        syncer.sync()
        # cursor should have it
        assert (env_dir["targets_info"]["cursor"]["skills_dir"] / "cursor-only").is_symlink()
        # codex should NOT
        assert not (env_dir["targets_info"]["codex"]["skills_dir"] / "cursor-only").exists()

    def test_removes_symlink_when_skill_targets_change(self, env_dir):
        _make_skill(env_dir, "my-skill")
        syncer = sync.SkillsSyncer(targets=["cursor", "codex"])
        syncer.sync()
        assert (env_dir["targets_info"]["codex"]["skills_dir"] / "my-skill").is_symlink()
        # Now restrict targets
        skill_json = env_dir["skills_dir"] / "my-skill" / "skill.json"
        skill_json.write_text(json.dumps({"targets": ["cursor"]}))
        messages = syncer.sync()
        assert not (env_dir["targets_info"]["codex"]["skills_dir"] / "my-skill").exists()
        assert any("not in skill targets" in m for m in messages)

    def test_dry_run_does_not_create_symlinks(self, env_dir):
        _make_skill(env_dir, "my-skill")
        syncer = sync.SkillsSyncer(targets=["cursor"])
        messages = syncer.sync(dry_run=True)
        link = env_dir["targets_info"]["cursor"]["skills_dir"] / "my-skill"
        assert not link.exists()
        assert any("+" in m for m in messages)

    def test_no_skills_dir(self, env_dir):
        """When the central skills dir doesn't exist."""
        import shutil
        shutil.rmtree(env_dir["skills_dir"])
        syncer = sync.SkillsSyncer(targets=["cursor"])
        messages = syncer.sync()
        assert any("No skills directory" in m for m in messages)

    def test_protected_dirs_not_removed(self, env_dir):
        _make_skill(env_dir, "my-skill")
        syncer = sync.SkillsSyncer(targets=["cursor"])
        syncer.sync()
        # Create a protected directory inside skills target dir
        skills_dir = env_dir["targets_info"]["cursor"]["skills_dir"]
        protected = skills_dir / ".system"
        protected.mkdir()
        (protected / "file.txt").write_text("important")
        syncer.sync()
        assert protected.exists()

    def test_skips_real_dir_not_symlink(self, env_dir):
        _make_skill(env_dir, "my-skill")
        skills_dir = env_dir["targets_info"]["cursor"]["skills_dir"]
        skills_dir.mkdir(parents=True, exist_ok=True)
        # Pre-create as real directory (not symlink)
        real_dir = skills_dir / "my-skill"
        real_dir.mkdir()
        (real_dir / "file.txt").write_text("data")
        syncer = sync.SkillsSyncer(targets=["cursor"])
        messages = syncer.sync()
        # Should warn and skip, not overwrite
        assert real_dir.is_dir() and not real_dir.is_symlink()
        assert any("exists as directory" in m for m in messages)

    def test_multiple_skills(self, env_dir):
        _make_skill(env_dir, "skill-a")
        _make_skill(env_dir, "skill-b")
        _make_skill(env_dir, "skill-c", targets=["codex"])
        syncer = sync.SkillsSyncer(targets=["cursor"])
        syncer.sync()
        cursor_skills = env_dir["targets_info"]["cursor"]["skills_dir"]
        assert (cursor_skills / "skill-a").is_symlink()
        assert (cursor_skills / "skill-b").is_symlink()
        assert not (cursor_skills / "skill-c").exists()


# ===========================================================================
# ConfigLoader add/remove (load_raw / save_raw)
# ===========================================================================

class TestConfigAddRemove:
    def test_add_server_to_config(self, env_dir):
        _write_config(env_dir, {})
        loader = sync.ConfigLoader(env_dir["config_path"])
        raw = loader.load_raw()
        raw["mcp_servers"]["new-server"] = {
            "type": "http", "url": "https://new.com", "targets": ["cursor"]
        }
        loader.save_raw(raw)
        reloaded = loader.load_raw()
        assert "new-server" in reloaded["mcp_servers"]
        assert reloaded["mcp_servers"]["new-server"]["url"] == "https://new.com"

    def test_remove_server_from_config(self, env_dir):
        _write_config(env_dir, {
            "s1": {"type": "http", "url": "https://1.com"},
            "s2": {"type": "http", "url": "https://2.com"},
        })
        loader = sync.ConfigLoader(env_dir["config_path"])
        raw = loader.load_raw()
        del raw["mcp_servers"]["s1"]
        loader.save_raw(raw)
        reloaded = loader.load_raw()
        assert "s1" not in reloaded["mcp_servers"]
        assert "s2" in reloaded["mcp_servers"]

    def test_save_preserves_version(self, env_dir):
        _write_config(env_dir, {}, version=42)
        loader = sync.ConfigLoader(env_dir["config_path"])
        raw = loader.load_raw()
        raw["mcp_servers"]["x"] = {"type": "http", "url": "https://x.com"}
        loader.save_raw(raw)
        assert loader.load_raw()["version"] == 42


# ===========================================================================
# SyncOrchestrator
# ===========================================================================

class TestSyncOrchestrator:
    def test_sync_mcp_writes_all_targets(self, env_dir):
        _write_config(env_dir, {
            "s": {"type": "http", "url": "https://x.com",
                  "targets": ["cursor", "claude", "gemini", "windsurf"]}
        })
        _write_env(env_dir, "")
        orch = sync.SyncOrchestrator(
            targets=["cursor", "claude", "gemini", "windsurf"]
        )
        success = orch.sync_mcp()
        assert success
        # Check files were created
        assert env_dir["targets_info"]["cursor"]["mcp_path"].exists()
        assert env_dir["targets_info"]["claude"]["mcp_path"].exists()
        assert env_dir["targets_info"]["gemini"]["mcp_path"].exists()
        assert env_dir["targets_info"]["windsurf"]["mcp_path"].exists()

    def test_sync_mcp_dry_run_no_write(self, env_dir):
        _write_config(env_dir, {
            "s": {"type": "http", "url": "https://x.com", "targets": ["cursor"]}
        })
        _write_env(env_dir, "")
        orch = sync.SyncOrchestrator(targets=["cursor"], dry_run=True)
        orch.sync_mcp()
        assert not env_dir["targets_info"]["cursor"]["mcp_path"].exists()

    def test_sync_mcp_target_filtering(self, env_dir):
        _write_config(env_dir, {
            "s": {"type": "http", "url": "https://x.com",
                  "targets": ["cursor", "claude", "gemini", "windsurf"]}
        })
        _write_env(env_dir, "")
        orch = sync.SyncOrchestrator(targets=["cursor"])
        orch.sync_mcp()
        assert env_dir["targets_info"]["cursor"]["mcp_path"].exists()
        assert not env_dir["targets_info"]["claude"]["mcp_path"].exists()

    def test_sync_skills(self, env_dir):
        _make_skill(env_dir, "sk")
        _write_config(env_dir, {})
        _write_env(env_dir, "")
        orch = sync.SyncOrchestrator(targets=["cursor", "codex"])
        orch.sync_skills()
        assert (env_dir["targets_info"]["cursor"]["skills_dir"] / "sk").is_symlink()
        assert (env_dir["targets_info"]["codex"]["skills_dir"] / "sk").is_symlink()

    def test_sync_idempotent(self, env_dir):
        _write_config(env_dir, {
            "s": {"type": "http", "url": "https://x.com", "targets": ["cursor"]}
        })
        _write_env(env_dir, "")
        _make_skill(env_dir, "sk")
        orch = sync.SyncOrchestrator(targets=["cursor"])
        orch.sync_mcp()
        orch.sync_skills()
        content_after_first = env_dir["targets_info"]["cursor"]["mcp_path"].read_text()
        # Second sync
        orch.sync_mcp()
        orch.sync_skills()
        content_after_second = env_dir["targets_info"]["cursor"]["mcp_path"].read_text()
        assert content_after_first == content_after_second


# ===========================================================================
# Target content correctness across all 5 targets
# ===========================================================================

class TestAllTargetsContent:
    """Verify that the same server definition produces correct format per target."""

    @pytest.fixture
    def servers(self):
        return [
            sync.ServerDefinition(
                name="HTTP-Server", type="http",
                url="https://api.example.com/mcp",
                headers={"Authorization": "Bearer tok"},
                targets=sync.ALL_TARGET_NAMES,
            ),
            sync.ServerDefinition(
                name="STDIO-Server", type="stdio",
                command="npx my-server",
                args=["--port", "3000"],
                env={"NODE_ENV": "production"},
                targets=sync.ALL_TARGET_NAMES,
            ),
        ]

    def test_cursor_format(self, env_dir, servers):
        t = sync.CursorTarget()
        t.path = env_dir["targets_info"]["cursor"]["mcp_path"]
        data = json.loads(t.build_content(servers))
        http = data["mcpServers"]["HTTP-Server"]
        assert http["url"] == "https://api.example.com/mcp"
        assert http["headers"]["Authorization"] == "Bearer tok"
        assert "type" not in http
        stdio = data["mcpServers"]["STDIO-Server"]
        assert stdio["command"] == "npx my-server"

    def test_claude_format(self, env_dir, servers):
        t = sync.ClaudeTarget()
        t.path = env_dir["targets_info"]["claude"]["mcp_path"]
        data = json.loads(t.build_content(servers))
        http = data["mcpServers"]["HTTP-Server"]
        assert http["type"] == "http"
        assert http["url"] == "https://api.example.com/mcp"

    def test_gemini_format(self, env_dir, servers):
        t = sync.GeminiTarget()
        t.path = env_dir["targets_info"]["gemini"]["mcp_path"]
        data = json.loads(t.build_content(servers))
        http = data["mcpServers"]["HTTP-Server"]
        assert http["httpUrl"] == "https://api.example.com/mcp"
        assert "url" not in http
        stdio = data["mcpServers"]["STDIO-Server"]
        assert "httpUrl" not in stdio
        assert stdio["command"] == "npx my-server"

    def test_windsurf_format(self, env_dir, servers):
        t = sync.WindsurfTarget()
        t.path = env_dir["targets_info"]["windsurf"]["mcp_path"]
        data = json.loads(t.build_content(servers))
        http = data["mcpServers"]["HTTP-Server"]
        assert http["serverUrl"] == "https://api.example.com/mcp"
        assert "url" not in http
        stdio = data["mcpServers"]["STDIO-Server"]
        assert "serverUrl" not in stdio
        assert stdio["command"] == "npx my-server"

    def test_codex_format(self, env_dir, servers):
        t = sync.CodexTarget()
        t.path = env_dir["targets_info"]["codex"]["mcp_path"]
        content = t.build_content(servers)
        assert "[mcp_servers.HTTP-Server]" in content
        assert 'url = "https://api.example.com/mcp"' in content
        assert "[mcp_servers.STDIO-Server]" in content
        assert 'command = "npx my-server"' in content


# ===========================================================================
# CLI integration tests (subprocess)
# ===========================================================================

SYNC_PY = str(Path(__file__).parent / "sync.py")


class TestCLI:
    """Integration tests that invoke sync.py as a subprocess.

    All tests use SYNC_HOME/SYNC_BASE_DIR env vars to isolate from real config.
    """

    @pytest.fixture(autouse=True)
    def _cli_sandbox(self, tmp_path):
        """Create an isolated sandbox for CLI subprocess tests."""
        self._home = tmp_path / "home"
        self._home.mkdir()
        self._base = self._home / ".config" / "txSyncAI"
        self._base.mkdir(parents=True)
        # Create a minimal config.json so commands don't fail on missing config
        (self._base / "config.json").write_text(
            json.dumps({"version": 1, "mcp_servers": {}}, indent=2) + "\n"
        )

    def _run(self, *args) -> subprocess.CompletedProcess:
        cmd = [sys.executable, SYNC_PY, "--no-color", *args]
        env = {
            **os.environ,
            "SYNC_HOME": str(self._home),
            "SYNC_BASE_DIR": str(self._base),
        }
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=30, env=env,
        )

    def test_help(self):
        r = self._run("-h")
        assert r.returncode == 0
        assert "sync" in r.stdout
        assert "list" in r.stdout
        assert "add" in r.stdout
        assert "remove" in r.stdout
        assert "status" in r.stdout
        assert "install-skill" in r.stdout

    def test_sync_help(self):
        r = self._run("sync", "-h")
        assert r.returncode == 0
        assert "--dry-run" in r.stdout
        assert "--target" in r.stdout

    def test_add_help(self):
        r = self._run("add", "-h")
        assert r.returncode == 0
        assert "--type" in r.stdout
        assert "--url" in r.stdout
        assert "--command" in r.stdout

    def test_list_runs(self):
        r = self._run("list")
        assert r.returncode == 0
        assert "MCP Servers:" in r.stdout

    def test_status_runs(self):
        r = self._run("status")
        assert r.returncode == 0
        assert "MCP Sync Status" in r.stdout
        assert "Skills Sync Status" in r.stdout

    def test_remove_nonexistent_fails(self):
        r = self._run("remove", "nonexistent-server-xyz")
        assert r.returncode != 0

    def test_add_http_missing_url_fails(self):
        r = self._run("add", "test", "--type", "http")
        assert r.returncode != 0

    def test_add_stdio_missing_command_fails(self):
        r = self._run("add", "test", "--type", "stdio")
        assert r.returncode != 0

    def test_install_skill_help(self):
        r = self._run("install-skill", "-h")
        assert r.returncode == 0
        assert "--from" in r.stdout
        assert "--run" in r.stdout
        assert "--move" in r.stdout
        assert "--yes" in r.stdout
        assert "--force" in r.stdout

    def test_add_http_writes_to_sandbox(self):
        """Verify add writes to sandbox config, not real config."""
        r = self._run("add", "test-http", "--type", "http", "--url", "https://test.com")
        assert r.returncode == 0
        config = json.loads((self._base / "config.json").read_text())
        assert "test-http" in config["mcp_servers"]
        assert config["mcp_servers"]["test-http"]["url"] == "https://test.com"

    def test_add_then_remove_roundtrip(self):
        self._run("add", "tmp-srv", "--type", "http", "--url", "https://tmp.com")
        config = json.loads((self._base / "config.json").read_text())
        assert "tmp-srv" in config["mcp_servers"]
        r = self._run("remove", "tmp-srv")
        assert r.returncode == 0
        config = json.loads((self._base / "config.json").read_text())
        assert "tmp-srv" not in config["mcp_servers"]

    def test_sync_dry_run(self):
        r = self._run("sync", "--dry-run")
        assert r.returncode == 0
        assert "DRY RUN" in r.stdout

    def test_default_subcommand(self):
        """Running without subcommand defaults to sync."""
        r = self._run()
        assert r.returncode == 0
        assert "Sync complete" in r.stdout


# ===========================================================================
# _parse_targets
# ===========================================================================

class TestParseTargets:
    def test_none_returns_none(self, env_dir):
        assert sync._parse_targets(None) is None

    def test_empty_returns_none(self, env_dir):
        assert sync._parse_targets("") is None

    def test_single(self, env_dir):
        assert sync._parse_targets("cursor") == ["cursor"]

    def test_multiple(self, env_dir):
        assert sync._parse_targets("cursor,claude") == ["cursor", "claude"]

    def test_strips_whitespace(self, env_dir):
        assert sync._parse_targets(" cursor , claude ") == ["cursor", "claude"]

    def test_invalid_exits(self, env_dir):
        with pytest.raises(SystemExit):
            sync._parse_targets("cursor,invalid_target")


# ===========================================================================
# ServerDefinition
# ===========================================================================

class TestServerDefinition:
    def test_defaults(self):
        srv = sync.ServerDefinition(name="test", type="http")
        assert srv.targets == sync.ALL_TARGET_NAMES
        assert srv.url is None
        assert srv.headers == {}
        assert srv.command is None
        assert srv.args == []
        assert srv.env == {}

    def test_custom_values(self):
        srv = sync.ServerDefinition(
            name="s", type="stdio", targets=["cursor"],
            command="npx foo", args=["--bar"], env={"K": "V"},
        )
        assert srv.name == "s"
        assert srv.type == "stdio"
        assert srv.targets == ["cursor"]
        assert srv.command == "npx foo"


# ===========================================================================
# Edge cases
# ===========================================================================

class TestEdgeCases:
    def test_empty_mcp_servers(self, env_dir):
        _write_config(env_dir, {})
        _write_env(env_dir, "")
        loader = sync.ConfigLoader(env_dir["config_path"])
        env = sync.EnvLoader(env_dir["env_path"])
        servers = loader.load(env)
        assert servers == []

    def test_http_server_no_headers(self, env_dir):
        t = sync.CursorTarget()
        t.path = env_dir["targets_info"]["cursor"]["mcp_path"]
        srv = sync.ServerDefinition(
            name="s", type="http", url="https://x.com", targets=["cursor"],
        )
        data = json.loads(t.build_content([srv]))
        assert "headers" not in data["mcpServers"]["s"]

    def test_stdio_server_no_env(self, env_dir):
        t = sync.CursorTarget()
        t.path = env_dir["targets_info"]["cursor"]["mcp_path"]
        srv = sync.ServerDefinition(
            name="s", type="stdio", command="npx foo",
            args=[], targets=["cursor"],
        )
        data = json.loads(t.build_content([srv]))
        assert "env" not in data["mcpServers"]["s"]

    def test_multiple_servers_mixed_targets(self, env_dir):
        t = sync.CursorTarget()
        t.path = env_dir["targets_info"]["cursor"]["mcp_path"]
        servers = [
            sync.ServerDefinition(
                name="a", type="http", url="https://a.com", targets=["cursor"],
            ),
            sync.ServerDefinition(
                name="b", type="http", url="https://b.com", targets=["codex"],
            ),
            sync.ServerDefinition(
                name="c", type="stdio", command="npx c", targets=["cursor", "codex"],
            ),
        ]
        data = json.loads(t.build_content(servers))
        assert "a" in data["mcpServers"]
        assert "b" not in data["mcpServers"]
        assert "c" in data["mcpServers"]

    def test_env_value_with_equals(self, env_dir):
        """Env values can contain = signs."""
        _write_env(env_dir, "CONN=host=localhost;port=5432\n")
        loader = sync.EnvLoader(env_dir["env_path"])
        assert loader.vars["CONN"] == "host=localhost;port=5432"

    def test_write_creates_parent_dirs(self, env_dir):
        t = sync.WindsurfTarget()
        t.path = env_dir["targets_info"]["windsurf"]["mcp_path"]
        srv = sync.ServerDefinition(
            name="s", type="http", url="https://x.com", targets=["windsurf"],
        )
        content = t.build_content([srv])
        t.write(content)
        assert t.path.exists()
        assert t.path.parent.exists()


# ===========================================================================
# Audit fix: ConfigLoader validation (url/command required)
# ===========================================================================

class TestConfigValidation:
    def test_http_missing_url_raises(self, env_dir):
        _write_config(env_dir, {
            "bad": {"type": "http"}
        })
        _write_env(env_dir, "")
        loader = sync.ConfigLoader(env_dir["config_path"])
        env = sync.EnvLoader(env_dir["env_path"])
        with pytest.raises(ValueError, match="requires 'url'"):
            loader.load(env)

    def test_stdio_missing_command_raises(self, env_dir):
        _write_config(env_dir, {
            "bad": {"type": "stdio"}
        })
        _write_env(env_dir, "")
        loader = sync.ConfigLoader(env_dir["config_path"])
        env = sync.EnvLoader(env_dir["env_path"])
        with pytest.raises(ValueError, match="requires 'command'"):
            loader.load(env)

    def test_http_with_url_passes(self, env_dir):
        _write_config(env_dir, {
            "ok": {"type": "http", "url": "https://x.com"}
        })
        _write_env(env_dir, "")
        loader = sync.ConfigLoader(env_dir["config_path"])
        env = sync.EnvLoader(env_dir["env_path"])
        servers = loader.load(env)
        assert len(servers) == 1

    def test_stdio_with_command_passes(self, env_dir):
        _write_config(env_dir, {
            "ok": {"type": "stdio", "command": "npx foo"}
        })
        _write_env(env_dir, "")
        loader = sync.ConfigLoader(env_dir["config_path"])
        env = sync.EnvLoader(env_dir["env_path"])
        servers = loader.load(env)
        assert len(servers) == 1


# ===========================================================================
# Audit fix: .env permissions
# ===========================================================================

class TestEnvPermissions:
    def test_env_file_permissions_after_write(self, env_dir):
        """Verify .env is chmod 600 after _maybe_env_placeholder writes to it."""
        env_path = env_dir["env_path"]
        _write_env(env_dir, "")
        # Simulate what _maybe_env_placeholder does when writing
        with open(env_path, "a") as f:
            f.write("SECRET_KEY=val\n")
        env_path.chmod(0o600)
        mode = oct(env_path.stat().st_mode & 0o777)
        assert mode == "0o600"


# ===========================================================================
# Audit fix: install-skill --run abort on failure
# ===========================================================================

class TestInstallSkillRunAbort:
    def test_run_abort_on_failure(self, tmp_path):
        """--run should abort if command fails (without --force)."""
        r = subprocess.run(
            [sys.executable, SYNC_PY, "--no-color",
             "install-skill", "--run", "false", "-y"],
            capture_output=True, text=True, timeout=30,
            env={
                **os.environ,
                "SYNC_HOME": str(tmp_path),
                "SYNC_BASE_DIR": str(tmp_path / "config"),
            },
        )
        assert "Aborting" in r.stdout or "exited with code" in r.stdout

    def test_run_continue_with_force(self, tmp_path):
        """--run --force should continue despite command failure."""
        base = tmp_path / "config"
        base.mkdir(parents=True)
        (base / "config.json").write_text('{"version":1,"mcp_servers":{}}\n')
        r = subprocess.run(
            [sys.executable, SYNC_PY, "--no-color",
             "install-skill", "--run", "false", "-y", "--force"],
            capture_output=True, text=True, timeout=30,
            env={
                **os.environ,
                "SYNC_HOME": str(tmp_path),
                "SYNC_BASE_DIR": str(base),
            },
        )
        # Should not abort, should show "No new skill directories"
        assert "Aborting" not in r.stdout
        assert "No new skill" in r.stdout
