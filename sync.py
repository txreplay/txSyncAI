#!/usr/bin/env python3
"""Centralized MCP & Skills sync tool.

Reads server definitions from ~/.config/txSyncAI/config.json and syncs them
to Cursor, Codex, Claude Code, Gemini CLI, and Windsurf configuration files.
Also manages skill symlinks from ~/.config/txSyncAI/skills/ to each tool's skills directory.

Subcommands:
    sync             Sync MCP servers and/or skills (default)
    list             List configured MCP servers and skills
    add              Add a new MCP server to config.json
    remove           Remove an MCP server from config.json
    status           Show sync status across all targets
    install-skill    Install a skill into the central skills directory
"""

import argparse
import difflib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Allow overriding the home directory via environment variable for testing
_HOME = Path(os.environ.get("SYNC_HOME", str(Path.home())))

BASE_DIR = Path(os.environ.get("SYNC_BASE_DIR", str(_HOME / ".config" / "txSyncAI")))
CONFIG_PATH = BASE_DIR / "config.json"
ENV_PATH = BASE_DIR / ".env"
SKILLS_DIR = BASE_DIR / "skills"

ALL_TARGET_NAMES = ["cursor", "codex", "claude", "gemini", "windsurf"]

TARGETS_INFO = {
    "cursor": {
        "mcp_path": _HOME / ".cursor" / "mcp.json",
        "skills_dir": _HOME / ".cursor" / "skills",
    },
    "codex": {
        "mcp_path": _HOME / ".codex" / "config.toml",
        "skills_dir": _HOME / ".codex" / "skills",
    },
    "claude": {
        "mcp_path": _HOME / ".claude.json",
        "skills_dir": _HOME / ".claude" / "skills",
    },
    "gemini": {
        "mcp_path": _HOME / ".gemini" / "settings.json",
        "skills_dir": _HOME / ".gemini" / "skills",
    },
    "windsurf": {
        "mcp_path": _HOME / ".codeium" / "windsurf" / "mcp_config.json",
        "skills_dir": _HOME / ".windsurf" / "skills",
    },
}

# Directories to never touch inside skills target dirs
PROTECTED_DIRS = {".system", "skills-cursor"}

# ---------------------------------------------------------------------------
# Colors
# ---------------------------------------------------------------------------

class C:
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    CYAN = "\033[36m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RESET = "\033[0m"

    @classmethod
    def disable(cls):
        for attr in ("RED", "GREEN", "YELLOW", "CYAN", "BOLD", "DIM", "RESET"):
            setattr(cls, attr, "")


# ---------------------------------------------------------------------------
# EnvLoader
# ---------------------------------------------------------------------------

class EnvLoader:
    """Parse .env file and resolve ${VAR} placeholders."""

    _VAR_RE = re.compile(r"\$\{([^}]+)\}")

    def __init__(self, env_path: Path = ENV_PATH):
        self.vars: dict[str, str] = {}
        if env_path.exists():
            for line in env_path.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, _, value = line.partition("=")
                    self.vars[key.strip()] = value.strip()

    def resolve(self, value: Any) -> Any:
        """Recursively resolve ${VAR} in strings, dicts, and lists."""
        if isinstance(value, str):
            return self._VAR_RE.sub(self._replace, value)
        if isinstance(value, dict):
            return {k: self.resolve(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.resolve(v) for v in value]
        return value

    def _replace(self, match: re.Match) -> str:
        var = match.group(1)
        if var not in self.vars:
            raise ValueError(
                f"Variable ${{{var}}} not found in {ENV_PATH}. "
                f"Available: {', '.join(sorted(self.vars.keys())) or '(none)'}"
            )
        return self.vars[var]


# ---------------------------------------------------------------------------
# ServerDefinition
# ---------------------------------------------------------------------------

@dataclass
class ServerDefinition:
    name: str
    type: str  # "http" or "stdio"
    targets: list[str] = field(default_factory=lambda: list(ALL_TARGET_NAMES))
    # HTTP fields
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    # stdio fields
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# ConfigLoader
# ---------------------------------------------------------------------------

class ConfigLoader:
    """Load and validate config.json, producing ServerDefinition objects."""

    def __init__(self, config_path: Path = CONFIG_PATH):
        self.config_path = config_path

    def load(self, env: EnvLoader) -> list[ServerDefinition]:
        if not self.config_path.exists():
            raise FileNotFoundError(f"Config not found: {self.config_path}")

        raw = json.loads(self.config_path.read_text())
        servers: list[ServerDefinition] = []

        for name, cfg in raw.get("mcp_servers", {}).items():
            stype = cfg.get("type")
            if stype not in ("http", "stdio"):
                raise ValueError(f"Server '{name}': invalid type '{stype}'")

            # Validate required fields per type
            if stype == "http" and not cfg.get("url"):
                raise ValueError(f"Server '{name}': type 'http' requires 'url'")
            if stype == "stdio" and not cfg.get("command"):
                raise ValueError(f"Server '{name}': type 'stdio' requires 'command'")

            targets = cfg.get("targets", list(ALL_TARGET_NAMES))
            resolved = env.resolve(cfg)

            srv = ServerDefinition(
                name=name,
                type=stype,
                targets=targets,
                url=resolved.get("url"),
                headers=resolved.get("headers", {}),
                command=resolved.get("command"),
                args=resolved.get("args", []),
                env=resolved.get("env", {}),
            )
            servers.append(srv)

        return servers

    def load_raw(self) -> dict[str, Any]:
        """Load raw config.json as a dict."""
        if not self.config_path.exists():
            return {"version": 1, "mcp_servers": {}}
        return json.loads(self.config_path.read_text())

    def save_raw(self, data: dict[str, Any]) -> None:
        """Save dict back to config.json."""
        self.config_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        )


# ---------------------------------------------------------------------------
# Target base class
# ---------------------------------------------------------------------------

class Target:
    """Base class for sync targets."""

    name: str

    def build_content(self, servers: list[ServerDefinition]) -> str:
        raise NotImplementedError

    def current_content(self) -> str:
        raise NotImplementedError

    def write(self, content: str) -> None:
        raise NotImplementedError

    def applicable(self, server: ServerDefinition) -> bool:
        return self.name in server.targets


# ---------------------------------------------------------------------------
# CursorTarget
# ---------------------------------------------------------------------------

class CursorTarget(Target):
    name = "cursor"

    def __init__(self):
        self.path = TARGETS_INFO["cursor"]["mcp_path"]

    def build_content(self, servers: list[ServerDefinition]) -> str:
        mcp: dict[str, Any] = {}
        for srv in servers:
            if not self.applicable(srv):
                continue
            if srv.type == "http":
                entry: dict[str, Any] = {"url": srv.url}
                if srv.headers:
                    entry["headers"] = srv.headers
                mcp[srv.name] = entry
            else:  # stdio
                entry = {"command": srv.command, "args": srv.args}
                if srv.env:
                    entry["env"] = srv.env
                mcp[srv.name] = entry
        return json.dumps({"mcpServers": mcp}, indent=4, ensure_ascii=False) + "\n"

    def current_content(self) -> str:
        if self.path.exists():
            return self.path.read_text()
        return ""

    def write(self, content: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            backup = self.path.with_suffix(self.path.suffix + ".bak")
            shutil.copy2(self.path, backup)
        self.path.write_text(content)


# ---------------------------------------------------------------------------
# ClaudeTarget
# ---------------------------------------------------------------------------

class ClaudeTarget(Target):
    name = "claude"

    def __init__(self):
        self.path = TARGETS_INFO["claude"]["mcp_path"]

    def build_content(self, servers: list[ServerDefinition]) -> str:
        # Load existing file to preserve other keys
        data: dict[str, Any] = {}
        if self.path.exists():
            data = json.loads(self.path.read_text())

        mcp: dict[str, Any] = {}
        for srv in servers:
            if not self.applicable(srv):
                continue
            if srv.type == "http":
                entry: dict[str, Any] = {"type": "http", "url": srv.url}
                if srv.headers:
                    entry["headers"] = srv.headers
                mcp[srv.name] = entry
            else:  # stdio
                entry = {"command": srv.command, "args": srv.args}
                if srv.env:
                    entry["env"] = srv.env
                mcp[srv.name] = entry
        data["mcpServers"] = mcp
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    def current_content(self) -> str:
        if self.path.exists():
            return self.path.read_text()
        return ""

    def write(self, content: str) -> None:
        if self.path.exists():
            backup = self.path.with_suffix(self.path.suffix + ".bak")
            shutil.copy2(self.path, backup)
        self.path.write_text(content)


# ---------------------------------------------------------------------------
# CodexTarget
# ---------------------------------------------------------------------------

class CodexTarget(Target):
    name = "codex"

    def __init__(self):
        self.path = TARGETS_INFO["codex"]["mcp_path"]

    def build_content(self, servers: list[ServerDefinition]) -> str:
        import tomlkit

        # Load existing to preserve non-mcp settings
        doc = tomlkit.document()
        if self.path.exists():
            doc = tomlkit.parse(self.path.read_text())

        # Remove all existing mcp_servers sections
        if "mcp_servers" in doc:
            del doc["mcp_servers"]

        # Build new mcp_servers table
        mcp_table = tomlkit.table(is_super_table=True)
        for srv in servers:
            if not self.applicable(srv):
                continue
            entry = tomlkit.table()
            if srv.type == "http":
                entry.add("url", srv.url)
                if srv.headers:
                    ht = tomlkit.inline_table()
                    ht.update(srv.headers)
                    entry.add("headers", ht)
            else:  # stdio
                entry.add("command", srv.command)
                entry.add("args", srv.args)
                if srv.env:
                    et = tomlkit.inline_table()
                    et.update(srv.env)
                    entry.add("env", et)
            mcp_table.add(srv.name, entry)

        doc.add("mcp_servers", mcp_table)
        # Normalize multiple blank lines to avoid drift
        import re as _re
        return _re.sub(r"\n{3,}", "\n\n", tomlkit.dumps(doc))

    def current_content(self) -> str:
        if self.path.exists():
            return self.path.read_text()
        return ""

    def write(self, content: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            backup = self.path.with_suffix(self.path.suffix + ".bak")
            shutil.copy2(self.path, backup)
        self.path.write_text(content)


# ---------------------------------------------------------------------------
# GeminiTarget
# ---------------------------------------------------------------------------

class GeminiTarget(Target):
    """Gemini CLI — merge into settings.json, use httpUrl for HTTP servers."""
    name = "gemini"

    def __init__(self):
        self.path = TARGETS_INFO["gemini"]["mcp_path"]

    def build_content(self, servers: list[ServerDefinition]) -> str:
        # Load existing file to preserve other keys (like Claude)
        data: dict[str, Any] = {}
        if self.path.exists():
            data = json.loads(self.path.read_text())

        mcp: dict[str, Any] = {}
        for srv in servers:
            if not self.applicable(srv):
                continue
            if srv.type == "http":
                entry: dict[str, Any] = {"httpUrl": srv.url}
                if srv.headers:
                    entry["headers"] = srv.headers
                mcp[srv.name] = entry
            else:  # stdio
                entry = {"command": srv.command, "args": srv.args}
                if srv.env:
                    entry["env"] = srv.env
                mcp[srv.name] = entry
        data["mcpServers"] = mcp
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    def current_content(self) -> str:
        if self.path.exists():
            return self.path.read_text()
        return ""

    def write(self, content: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            backup = self.path.with_suffix(self.path.suffix + ".bak")
            shutil.copy2(self.path, backup)
        self.path.write_text(content)


# ---------------------------------------------------------------------------
# WindsurfTarget
# ---------------------------------------------------------------------------

class WindsurfTarget(Target):
    """Windsurf — full replacement (like Cursor), use serverUrl for HTTP."""
    name = "windsurf"

    def __init__(self):
        self.path = TARGETS_INFO["windsurf"]["mcp_path"]

    def build_content(self, servers: list[ServerDefinition]) -> str:
        mcp: dict[str, Any] = {}
        for srv in servers:
            if not self.applicable(srv):
                continue
            if srv.type == "http":
                entry: dict[str, Any] = {"serverUrl": srv.url}
                if srv.headers:
                    entry["headers"] = srv.headers
                mcp[srv.name] = entry
            else:  # stdio
                entry = {"command": srv.command, "args": srv.args}
                if srv.env:
                    entry["env"] = srv.env
                mcp[srv.name] = entry
        return json.dumps({"mcpServers": mcp}, indent=4, ensure_ascii=False) + "\n"

    def current_content(self) -> str:
        if self.path.exists():
            return self.path.read_text()
        return ""

    def write(self, content: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            backup = self.path.with_suffix(self.path.suffix + ".bak")
            shutil.copy2(self.path, backup)
        self.path.write_text(content)


# ---------------------------------------------------------------------------
# ALL_TARGETS helper
# ---------------------------------------------------------------------------

def _all_targets() -> list[Target]:
    return [CursorTarget(), ClaudeTarget(), CodexTarget(), GeminiTarget(), WindsurfTarget()]


# ---------------------------------------------------------------------------
# SkillsSyncer
# ---------------------------------------------------------------------------

class SkillsSyncer:
    """Manage symlinks from central skills dir to each tool's skills dir."""

    def __init__(self, targets: list[str] | None = None):
        self.targets = targets or list(TARGETS_INFO.keys())

    def _skill_targets(self, skill_name: str) -> list[str]:
        """Return the targets for a given skill based on skill.json."""
        skill_json = SKILLS_DIR / skill_name / "skill.json"
        if skill_json.exists():
            try:
                data = json.loads(skill_json.read_text())
                return data.get("targets", list(ALL_TARGET_NAMES))
            except (json.JSONDecodeError, OSError):
                pass
        return list(ALL_TARGET_NAMES)

    def sync(self, dry_run: bool = False, verbose: bool = False) -> list[str]:
        """Sync skills. Returns list of action messages."""
        messages: list[str] = []

        if not SKILLS_DIR.exists():
            messages.append(f"{C.DIM}No skills directory at {SKILLS_DIR}{C.RESET}")
            return messages

        # Enumerate source skills
        source_skills = {
            d.name
            for d in SKILLS_DIR.iterdir()
            if d.is_dir() and not d.name.startswith(".")
        }

        for target_name in self.targets:
            info = TARGETS_INFO.get(target_name)
            if not info:
                continue
            skills_dir = info["skills_dir"]

            if not dry_run:
                skills_dir.mkdir(parents=True, exist_ok=True)

            # Create/update symlinks
            for skill in sorted(source_skills):
                # Check if this skill targets this tool
                skill_targets = self._skill_targets(skill)
                if target_name not in skill_targets:
                    # Remove existing symlink if skill no longer targets this tool
                    link = skills_dir / skill
                    if link.is_symlink():
                        if dry_run:
                            messages.append(
                                f"  {C.RED}- {target_name}: remove {skill} (not in skill targets){C.RESET}"
                            )
                        else:
                            link.unlink()
                            messages.append(
                                f"  {C.RED}✓ {target_name}: removed {skill} (not in skill targets){C.RESET}"
                            )
                    continue

                link = skills_dir / skill
                source = SKILLS_DIR / skill

                if link.exists() and not link.is_symlink():
                    messages.append(
                        f"  {C.YELLOW}⚠ {target_name}: {link} exists as directory, skipping{C.RESET}"
                    )
                    continue

                if link.is_symlink():
                    current = link.resolve()
                    if current == source.resolve():
                        if verbose:
                            messages.append(
                                f"  {C.DIM}{target_name}: {skill} ✓ (up to date){C.RESET}"
                            )
                        continue
                    # Wrong target — remove and recreate
                    if not dry_run:
                        link.unlink()

                if dry_run:
                    messages.append(
                        f"  {C.GREEN}+ {target_name}: {skill} → {source}{C.RESET}"
                    )
                else:
                    link.symlink_to(source)
                    messages.append(
                        f"  {C.GREEN}✓ {target_name}: {skill} → {source}{C.RESET}"
                    )

            # Clean orphan symlinks
            if skills_dir.exists():
                for item in skills_dir.iterdir():
                    if item.name in PROTECTED_DIRS:
                        continue
                    if item.is_symlink():
                        target_path = Path(os.readlink(item))
                        # Check if it points into our skills dir
                        try:
                            if SKILLS_DIR in target_path.parents or target_path.parent == SKILLS_DIR:
                                if item.name not in source_skills:
                                    if dry_run:
                                        messages.append(
                                            f"  {C.RED}- {target_name}: remove orphan {item.name}{C.RESET}"
                                        )
                                    else:
                                        item.unlink()
                                        messages.append(
                                            f"  {C.RED}✓ {target_name}: removed orphan {item.name}{C.RESET}"
                                        )
                        except (ValueError, OSError):
                            pass

        return messages


# ---------------------------------------------------------------------------
# SyncOrchestrator
# ---------------------------------------------------------------------------

class SyncOrchestrator:
    """Coordinate MCP and skills sync across all targets."""

    def __init__(
        self,
        targets: list[str] | None = None,
        dry_run: bool = False,
        verbose: bool = False,
    ):
        self.target_names = targets or list(TARGETS_INFO.keys())
        self.dry_run = dry_run
        self.verbose = verbose

    def sync_mcp(self) -> bool:
        """Sync MCP servers. Returns True if all targets succeed."""
        print(f"\n{C.BOLD}═══ MCP Servers Sync ═══{C.RESET}\n")

        env = EnvLoader()
        loader = ConfigLoader()
        servers = loader.load(env)

        all_targets = _all_targets()
        success = True

        for target in all_targets:
            if target.name not in self.target_names:
                continue

            try:
                new_content = target.build_content(servers)
                old_content = target.current_content()

                if old_content == new_content:
                    print(f"  {C.DIM}{target.name}: no changes{C.RESET}")
                    continue

                if self.dry_run:
                    self._show_diff(target.name, old_content, new_content)
                else:
                    target.write(new_content)
                    path = TARGETS_INFO[target.name]["mcp_path"]
                    print(f"  {C.GREEN}✓ {target.name}: {path}{C.RESET}")

            except Exception as e:
                print(f"  {C.RED}✗ {target.name}: {e}{C.RESET}")
                success = False

        return success

    def sync_skills(self) -> bool:
        """Sync skills symlinks. Returns True if successful."""
        print(f"\n{C.BOLD}═══ Skills Sync ═══{C.RESET}\n")

        syncer = SkillsSyncer(self.target_names)
        messages = syncer.sync(dry_run=self.dry_run, verbose=self.verbose)

        if not messages:
            print(f"  {C.DIM}No skills to sync{C.RESET}")

        for msg in messages:
            print(msg)

        return True

    def _show_diff(self, name: str, old: str, new: str) -> None:
        path = TARGETS_INFO[name]["mcp_path"]
        print(f"  {C.CYAN}--- {name}: {path}{C.RESET}")

        if self.verbose:
            old_lines = old.splitlines(keepends=True)
            new_lines = new.splitlines(keepends=True)
            diff = difflib.unified_diff(
                old_lines, new_lines, fromfile=f"{path} (current)", tofile=f"{path} (new)"
            )
            for line in diff:
                if line.startswith("+") and not line.startswith("+++"):
                    sys.stdout.write(f"    {C.GREEN}{line}{C.RESET}")
                elif line.startswith("-") and not line.startswith("---"):
                    sys.stdout.write(f"    {C.RED}{line}{C.RESET}")
                else:
                    sys.stdout.write(f"    {line}")
            if not old_lines and new_lines:
                print(f"    {C.GREEN}(new file, {len(new_lines)} lines){C.RESET}")
        else:
            old_count = len(old.splitlines())
            new_count = len(new.splitlines())
            print(f"    {old_count} → {new_count} lines (use --verbose for full diff)")


# ---------------------------------------------------------------------------
# CLI: sync
# ---------------------------------------------------------------------------

def cmd_sync(args: argparse.Namespace) -> None:
    """Sync MCP servers and/or skills to targets."""

    targets = _parse_targets(args.target)

    do_mcp = True
    do_skills = True
    if args.mcp or args.skills:
        do_mcp = args.mcp
        do_skills = args.skills

    if args.dry_run:
        print(f"{C.YELLOW}[DRY RUN] No files will be modified{C.RESET}")

    orchestrator = SyncOrchestrator(
        targets=targets, dry_run=args.dry_run, verbose=args.verbose
    )

    success = True
    if do_mcp:
        success = orchestrator.sync_mcp() and success
    if do_skills:
        success = orchestrator.sync_skills() and success

    print()
    if args.dry_run:
        print(f"{C.YELLOW}Dry run complete. No files were modified.{C.RESET}")
    elif success:
        print(f"{C.GREEN}Sync complete.{C.RESET}")
    else:
        print(f"{C.RED}Sync completed with errors.{C.RESET}")
        sys.exit(1)


# ---------------------------------------------------------------------------
# CLI: list
# ---------------------------------------------------------------------------

def cmd_list(args: argparse.Namespace) -> None:
    """List configured MCP servers and skills."""

    show_mcp = True
    show_skills = True
    if args.mcp or args.skills:
        show_mcp = args.mcp
        show_skills = args.skills

    loader = ConfigLoader()
    raw = loader.load_raw()

    if show_mcp:
        servers = raw.get("mcp_servers", {})
        print(f"\n{C.BOLD}MCP Servers:{C.RESET}")
        if not servers:
            print(f"  {C.DIM}(none){C.RESET}")
        else:
            # Find max name length for alignment
            max_name = max(len(n) for n in servers) if servers else 0
            for name, cfg in servers.items():
                stype = cfg.get("type", "?")
                targets = cfg.get("targets", ALL_TARGET_NAMES)
                targets_str = ", ".join(targets)
                print(f"  {C.CYAN}{name:<{max_name}}{C.RESET}  {stype:<6} → {targets_str}")

    if show_skills:
        print(f"\n{C.BOLD}Skills:{C.RESET}")
        if not SKILLS_DIR.exists():
            print(f"  {C.DIM}(none){C.RESET}")
        else:
            skills = sorted(
                d.name for d in SKILLS_DIR.iterdir()
                if d.is_dir() and not d.name.startswith(".")
            )
            if not skills:
                print(f"  {C.DIM}(none){C.RESET}")
            else:
                max_skill = max(len(s) for s in skills) if skills else 0
                for skill in skills:
                    skill_json = SKILLS_DIR / skill / "skill.json"
                    if skill_json.exists():
                        try:
                            data = json.loads(skill_json.read_text())
                            targets = data.get("targets", ALL_TARGET_NAMES)
                        except (json.JSONDecodeError, OSError):
                            targets = list(ALL_TARGET_NAMES)
                    else:
                        targets = list(ALL_TARGET_NAMES)
                    targets_str = ", ".join(targets)
                    print(f"  {C.CYAN}{skill:<{max_skill}}{C.RESET} → {targets_str}")

    print()


# ---------------------------------------------------------------------------
# CLI: add
# ---------------------------------------------------------------------------

def cmd_add(args: argparse.Namespace) -> None:
    """Add a new MCP server to config.json."""

    loader = ConfigLoader()
    raw = loader.load_raw()
    servers = raw.setdefault("mcp_servers", {})

    if args.name in servers:
        print(f"{C.YELLOW}Server '{args.name}' already exists. Overwriting.{C.RESET}")

    entry: dict[str, Any] = {"type": args.type}

    if args.type == "http":
        if not args.url:
            print(f"{C.RED}Error: --url is required for type 'http'{C.RESET}")
            sys.exit(1)
        entry["url"] = args.url
        if args.header:
            headers = {}
            for h in args.header:
                if "=" not in h:
                    print(f"{C.RED}Error: header must be KEY=VALUE, got '{h}'{C.RESET}")
                    sys.exit(1)
                k, _, v = h.partition("=")
                # Check if value looks like a secret
                v = _maybe_env_placeholder(k.strip(), v.strip())
                headers[k.strip()] = v
            entry["headers"] = headers
    else:  # stdio
        if not args.srv_command:
            print(f"{C.RED}Error: --command is required for type 'stdio'{C.RESET}")
            sys.exit(1)
        entry["command"] = args.srv_command
        if args.arg:
            entry["args"] = args.arg
        else:
            entry["args"] = []
        if args.env:
            env_dict = {}
            for e in args.env:
                if "=" not in e:
                    print(f"{C.RED}Error: env must be KEY=VALUE, got '{e}'{C.RESET}")
                    sys.exit(1)
                k, _, v = e.partition("=")
                v = _maybe_env_placeholder(k.strip(), v.strip())
                env_dict[k.strip()] = v
            entry["env"] = env_dict

    # Targets
    if args.target:
        targets = _parse_targets(args.target)
        entry["targets"] = targets
    else:
        entry["targets"] = list(ALL_TARGET_NAMES)

    servers[args.name] = entry
    loader.save_raw(raw)
    print(f"{C.GREEN}✓ Added '{args.name}' to config.json{C.RESET}")

    # Auto-sync
    print(f"\n{C.DIM}Running sync...{C.RESET}")
    orchestrator = SyncOrchestrator()
    orchestrator.sync_mcp()
    orchestrator.sync_skills()
    print(f"\n{C.GREEN}Done.{C.RESET}")


def _maybe_env_placeholder(key: str, value: str) -> str:
    """If value looks like a secret, propose storing it in .env."""
    secret_indicators = ("token", "key", "secret", "password", "api")
    if any(ind in key.lower() for ind in secret_indicators) and not value.startswith("${"):
        if sys.stdin.isatty():
            answer = input(
                f"  '{key}' looks like a secret. Store in .env as ${{{key}}}? [Y/n] "
            ).strip().lower()
            if answer in ("", "y", "yes"):
                # Write to .env
                env_path = ENV_PATH
                env_path.parent.mkdir(parents=True, exist_ok=True)
                existing = env_path.read_text() if env_path.exists() else ""
                # Check if key already exists
                if not re.search(rf"^{re.escape(key)}\s*=", existing, re.MULTILINE):
                    with open(env_path, "a") as f:
                        if existing and not existing.endswith("\n"):
                            f.write("\n")
                        f.write(f"{key}={value}\n")
                    env_path.chmod(0o600)
                    print(f"  {C.GREEN}✓ Added {key} to .env{C.RESET}")
                else:
                    print(f"  {C.DIM}{key} already in .env{C.RESET}")
                return f"${{{key}}}"
    return value


# ---------------------------------------------------------------------------
# CLI: remove
# ---------------------------------------------------------------------------

def cmd_remove(args: argparse.Namespace) -> None:
    """Remove an MCP server from config.json."""

    loader = ConfigLoader()
    raw = loader.load_raw()
    servers = raw.get("mcp_servers", {})

    if args.name not in servers:
        print(f"{C.RED}Error: server '{args.name}' not found in config.json{C.RESET}")
        sys.exit(1)

    del servers[args.name]
    loader.save_raw(raw)
    print(f"{C.GREEN}✓ Removed '{args.name}' from config.json{C.RESET}")

    # Auto-sync
    print(f"\n{C.DIM}Running sync...{C.RESET}")
    orchestrator = SyncOrchestrator()
    orchestrator.sync_mcp()
    orchestrator.sync_skills()
    print(f"\n{C.GREEN}Done.{C.RESET}")


# ---------------------------------------------------------------------------
# CLI: status
# ---------------------------------------------------------------------------

def cmd_status(args: argparse.Namespace) -> None:
    """Show sync status across all targets."""

    env = EnvLoader()
    loader = ConfigLoader()
    servers = loader.load(env)

    all_targets = _all_targets()

    print(f"\n{C.BOLD}═══ MCP Sync Status ═══{C.RESET}\n")

    for target in all_targets:
        path = TARGETS_INFO[target.name]["mcp_path"]
        try:
            expected = target.build_content(servers)
            current = target.current_content()

            if not current:
                print(f"  {C.YELLOW}? {target.name:<10}{C.RESET} {C.DIM}{path} (absent){C.RESET}")
            elif current == expected:
                print(f"  {C.GREEN}✓ {target.name:<10}{C.RESET} {C.DIM}{path}{C.RESET}")
            else:
                print(f"  {C.RED}✗ {target.name:<10}{C.RESET} {C.DIM}{path} (out of sync){C.RESET}")
        except Exception as e:
            print(f"  {C.RED}✗ {target.name:<10}{C.RESET} {C.DIM}{e}{C.RESET}")

    # Skills status
    print(f"\n{C.BOLD}═══ Skills Sync Status ═══{C.RESET}\n")

    if not SKILLS_DIR.exists():
        print(f"  {C.DIM}No skills directory{C.RESET}")
    else:
        source_skills = sorted(
            d.name for d in SKILLS_DIR.iterdir()
            if d.is_dir() and not d.name.startswith(".")
        )

        for target_name, info in TARGETS_INFO.items():
            skills_dir = info["skills_dir"]
            missing = []
            orphans = []
            ok = []

            for skill in source_skills:
                # Check skill.json targets
                skill_json = SKILLS_DIR / skill / "skill.json"
                if skill_json.exists():
                    try:
                        data = json.loads(skill_json.read_text())
                        skill_tgts = data.get("targets", ALL_TARGET_NAMES)
                    except (json.JSONDecodeError, OSError):
                        skill_tgts = list(ALL_TARGET_NAMES)
                else:
                    skill_tgts = list(ALL_TARGET_NAMES)

                if target_name not in skill_tgts:
                    continue

                link = skills_dir / skill
                if link.is_symlink() and link.resolve() == (SKILLS_DIR / skill).resolve():
                    ok.append(skill)
                else:
                    missing.append(skill)

            # Check for orphans
            if skills_dir.exists():
                for item in skills_dir.iterdir():
                    if item.name in PROTECTED_DIRS:
                        continue
                    if item.is_symlink():
                        target_path = Path(os.readlink(item))
                        try:
                            if SKILLS_DIR in target_path.parents or target_path.parent == SKILLS_DIR:
                                if item.name not in source_skills:
                                    orphans.append(item.name)
                        except (ValueError, OSError):
                            pass

            if not missing and not orphans:
                print(f"  {C.GREEN}✓ {target_name:<10}{C.RESET} {C.DIM}{len(ok)} skill(s) synced{C.RESET}")
            else:
                parts = []
                if missing:
                    parts.append(f"{len(missing)} missing")
                if orphans:
                    parts.append(f"{len(orphans)} orphan(s)")
                print(f"  {C.RED}✗ {target_name:<10}{C.RESET} {C.DIM}{', '.join(parts)}{C.RESET}")

    print()


# ---------------------------------------------------------------------------
# CLI: install-skill
# ---------------------------------------------------------------------------

def cmd_install_skill(args: argparse.Namespace) -> None:
    """Install a skill into the central skills directory."""

    yes = getattr(args, "yes", False)
    force = getattr(args, "force", False)

    if args.from_path:
        _install_skill_from(args.from_path, move=args.move)
    elif args.run:
        _install_skill_run(args.run, yes=yes, force=force)
    else:
        # Interactive mode
        if not sys.stdin.isatty():
            print(f"{C.RED}Error: use --from or --run in non-interactive mode{C.RESET}")
            sys.exit(1)
        answer = input("Command to execute (or path of an existing skill): ").strip()
        if not answer:
            print(f"{C.RED}Aborted.{C.RESET}")
            sys.exit(1)
        path = Path(answer).expanduser()
        if path.is_dir():
            _install_skill_from(str(path), move=False)
        else:
            _install_skill_run(answer, yes=yes, force=force)


def _install_skill_from(source: str, move: bool = False) -> None:
    """Import a skill from a local path."""
    src = Path(source).expanduser().resolve()
    if not src.is_dir():
        print(f"{C.RED}Error: '{source}' is not a directory{C.RESET}")
        sys.exit(1)

    dest = SKILLS_DIR / src.name
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)

    if dest.exists():
        print(f"{C.YELLOW}Skill '{src.name}' already exists in {SKILLS_DIR}. Overwriting.{C.RESET}")
        shutil.rmtree(dest)

    if move:
        shutil.move(str(src), str(dest))
        print(f"{C.GREEN}✓ Moved '{src.name}' to {SKILLS_DIR}{C.RESET}")
    else:
        shutil.copytree(str(src), str(dest))
        print(f"{C.GREEN}✓ Copied '{src.name}' to {SKILLS_DIR}{C.RESET}")

    # Auto-sync skills
    print(f"\n{C.DIM}Running skills sync...{C.RESET}")
    syncer = SkillsSyncer()
    messages = syncer.sync()
    for msg in messages:
        print(msg)
    print(f"\n{C.GREEN}Done.{C.RESET}")


def _install_skill_run(command: str, yes: bool = False, force: bool = False) -> None:
    """Execute a command, detect new skill directories, and move them to central dir."""
    # Confirm before executing unless --yes
    if not yes and sys.stdin.isatty():
        print(f"{C.YELLOW}Will execute:{C.RESET} {command}")
        answer = input("Continue? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print(f"{C.RED}Aborted.{C.RESET}")
            sys.exit(1)

    # Known skill directories to watch
    watch_dirs = [
        Path.home() / ".cursor" / "skills",
        Path.home() / ".codex" / "skills",
        Path.home() / ".claude" / "skills",
        Path.home() / ".gemini" / "skills",
        Path.home() / ".windsurf" / "skills",
    ]

    # Snapshot existing skills in all watched dirs
    def snapshot() -> dict[Path, set[str]]:
        result: dict[Path, set[str]] = {}
        for d in watch_dirs:
            if d.exists():
                result[d] = {
                    item.name for item in d.iterdir()
                    if item.is_dir() and not item.name.startswith(".")
                }
            else:
                result[d] = set()
        return result

    before = snapshot()

    # Use shlex.split to avoid shell=True when possible
    print(f"{C.DIM}Running: {command}{C.RESET}\n")
    try:
        cmd_parts = shlex.split(command)
        result = subprocess.run(cmd_parts)
    except ValueError:
        # shlex.split can fail on complex shell syntax — fall back to shell=True
        result = subprocess.run(command, shell=True)

    if result.returncode != 0:
        print(f"\n{C.YELLOW}Command exited with code {result.returncode}{C.RESET}")
        if not force:
            print(f"{C.RED}Aborting. Use --force to continue despite errors.{C.RESET}")
            return

    after = snapshot()

    # Find new directories
    new_skills: list[Path] = []
    for d in watch_dirs:
        new_names = after.get(d, set()) - before.get(d, set())
        for name in new_names:
            new_skills.append(d / name)

    if not new_skills:
        print(f"\n{C.YELLOW}No new skill directories detected.{C.RESET}")
        print(f"{C.DIM}Use --from <path> to import a skill from a known location.{C.RESET}")
        return

    SKILLS_DIR.mkdir(parents=True, exist_ok=True)

    for skill_path in new_skills:
        dest = SKILLS_DIR / skill_path.name
        if dest.exists():
            print(f"{C.YELLOW}Skill '{skill_path.name}' already exists. Overwriting.{C.RESET}")
            shutil.rmtree(dest)
        shutil.move(str(skill_path), str(dest))
        print(f"{C.GREEN}✓ Captured '{skill_path.name}' → {SKILLS_DIR}{C.RESET}")

    # Auto-sync skills
    print(f"\n{C.DIM}Running skills sync...{C.RESET}")
    syncer = SkillsSyncer()
    messages = syncer.sync()
    for msg in messages:
        print(msg)
    print(f"\n{C.GREEN}Done.{C.RESET}")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_targets(target_str: str | None) -> list[str] | None:
    """Parse comma-separated target string, validate, and return list or None."""
    if not target_str:
        return None
    targets = [t.strip() for t in target_str.split(",")]
    invalid = [t for t in targets if t not in TARGETS_INFO]
    if invalid:
        print(f"{C.RED}Error: unknown target(s): {', '.join(invalid)}{C.RESET}")
        print(f"Valid targets: {', '.join(TARGETS_INFO.keys())}")
        sys.exit(1)
    return targets


# ---------------------------------------------------------------------------
# CLI: main
# ---------------------------------------------------------------------------

def main():
    # Handle --no-color early so it works regardless of position
    if "--no-color" in sys.argv:
        C.disable()
        sys.argv.remove("--no-color")
    if not sys.stdout.isatty():
        C.disable()

    parser = argparse.ArgumentParser(
        description="Sync MCP servers and skills to Cursor, Codex, Claude Code, Gemini CLI, and Windsurf."
    )

    subparsers = parser.add_subparsers(dest="command")

    # --- sync (default) ---
    sp_sync = subparsers.add_parser("sync", help="Sync MCP servers and/or skills")
    sp_sync.set_defaults(command="sync")
    sp_sync.add_argument("--mcp", action="store_true", help="Sync MCP servers only")
    sp_sync.add_argument("--skills", action="store_true", help="Sync skills only")
    sp_sync.add_argument("--dry-run", action="store_true", help="Preview changes without writing")
    sp_sync.add_argument("--verbose", action="store_true", help="Show detailed diffs")
    sp_sync.add_argument("--target", type=str, default=None, help="Comma-separated targets")

    # --- list ---
    sp_list = subparsers.add_parser("list", help="List configured MCP servers and skills")
    sp_list.set_defaults(command="list")
    sp_list.add_argument("--mcp", action="store_true", help="MCP servers only")
    sp_list.add_argument("--skills", action="store_true", help="Skills only")

    # --- add ---
    sp_add = subparsers.add_parser("add", help="Add a new MCP server to config.json")
    sp_add.set_defaults(command="add")
    sp_add.add_argument("name", help="Server name")
    sp_add.add_argument("--type", required=True, choices=["http", "stdio"], help="Server type")
    sp_add.add_argument("--url", help="Server URL (required for http)")
    sp_add.add_argument("--command", dest="srv_command", help="Command (required for stdio)")
    sp_add.add_argument("--arg", action="append", help="Argument (repeatable)")
    sp_add.add_argument("--env", action="append", help="ENV=VALUE (repeatable)")
    sp_add.add_argument("--header", action="append", help="HEADER=VALUE (repeatable)")
    sp_add.add_argument("--target", type=str, default=None, help="Comma-separated targets")

    # --- remove ---
    sp_remove = subparsers.add_parser("remove", help="Remove an MCP server from config.json")
    sp_remove.set_defaults(command="remove")
    sp_remove.add_argument("name", help="Server name to remove")

    # --- status ---
    sp_status = subparsers.add_parser("status", help="Show sync status across all targets")
    sp_status.set_defaults(command="status")

    # --- install-skill ---
    sp_install = subparsers.add_parser("install-skill", help="Install a skill into central directory")
    sp_install.set_defaults(command="install-skill")
    sp_install.add_argument("--from", dest="from_path", help="Import skill from this path")
    sp_install.add_argument("--run", help="Execute a command and capture installed skills")
    sp_install.add_argument("--move", action="store_true", help="Move instead of copy (with --from)")
    sp_install.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt (with --run)")
    sp_install.add_argument("--force", action="store_true", help="Continue even if the command fails (with --run)")

    args = parser.parse_args()

    # Default to sync if no subcommand
    if args.command is None:
        # Re-parse with sync defaults for backward compatibility
        args.command = "sync"
        args.mcp = False
        args.skills = False
        args.dry_run = False
        args.verbose = False
        args.target = None

    # Dispatch
    if args.command == "sync":
        cmd_sync(args)
    elif args.command == "list":
        cmd_list(args)
    elif args.command == "add":
        cmd_add(args)
    elif args.command == "remove":
        cmd_remove(args)
    elif args.command == "status":
        cmd_status(args)
    elif args.command == "install-skill":
        cmd_install_skill(args)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
