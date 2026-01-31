# txSyncAI

Outil centralisé pour synchroniser les serveurs MCP et les skills vers **Cursor**, **Codex**, **Claude Code**, **Gemini CLI** et **Windsurf** depuis un seul fichier de configuration.

```
~/.config/txSyncAI/
  config.json         # Définitions des serveurs MCP (source de vérité)
  .env                # Secrets (clés API, tokens)
  skills/             # Skills partagés (source de vérité)
  sync.py             # Script de synchronisation
```

## Principe

```
config.json ──sync.py──► ~/.cursor/mcp.json                       (JSON, remplacement complet)
    +                    ~/.claude.json                            (JSON, merge mcpServers)
  .env                   ~/.codex/config.toml                      (TOML, merge mcp_servers)
                         ~/.gemini/settings.json                   (JSON, merge mcpServers)
                         ~/.codeium/windsurf/mcp_config.json       (JSON, remplacement complet)

skills/     ──symlinks──► ~/.cursor/skills/
                          ~/.codex/skills/
                          ~/.claude/skills/
                          ~/.gemini/skills/
                          ~/.windsurf/skills/
```

- **Cursor** : remplacement complet de `mcp.json`, champ `url` pour HTTP
- **Claude Code** : merge dans `~/.claude.json` (préserve le reste), champ `url` + `type: "http"`
- **Codex** : merge dans `config.toml` (préserve model/projects), champ `url`
- **Gemini CLI** : merge dans `settings.json` (préserve le reste), champ `httpUrl` pour HTTP
- **Windsurf** : remplacement complet de `mcp_config.json`, champ `serverUrl` pour HTTP
- **Skills** : symlinks du répertoire central vers chaque outil
- **Backup** : un `.bak` est créé avant chaque écriture

## Installation

```bash
git clone https://github.com/<user>/txSyncAI.git ~/.config/txSyncAI
cd ~/.config/txSyncAI
pip3 install -r requirements.txt  # ou via venv
cp config.example.json config.json
cp .env.example .env
chmod +x sync.py
```

Éditez `config.json` pour ajouter vos serveurs MCP et `.env` pour vos secrets.

## Options globales

| Option       | Description                                                                            |
| ------------ | -------------------------------------------------------------------------------------- |
| `--no-color` | Désactive les couleurs dans la sortie (auto-désactivé si stdout n'est pas un terminal) |

## Commandes

### sync (défaut)

```bash
./sync.py                           # Sync tout (MCP + skills) vers les 5 cibles
./sync.py sync                      # Identique
./sync.py sync --dry-run            # Aperçu des changements sans modifier de fichier
./sync.py sync --dry-run --verbose  # Diff détaillé avec couleurs
./sync.py sync --mcp                # Serveurs MCP uniquement
./sync.py sync --skills             # Skills uniquement
./sync.py sync --target cursor,claude  # Cibles spécifiques
```

Rétro-compatible : `./sync.py` sans sous-commande équivaut à `./sync.py sync`.

### list

```bash
./sync.py list             # Liste les MCP et skills configurés
./sync.py list --mcp       # MCP uniquement
./sync.py list --skills    # Skills uniquement
```

Exemple de sortie :

```
MCP Servers:
  my-http-server   http   → cursor, codex, claude, gemini, windsurf
  my-stdio-server  stdio  → cursor, claude

Skills:
  my-skill → cursor, codex, claude, gemini, windsurf
```

### add

```bash
# Serveur HTTP
./sync.py add mon-serveur --type http --url https://example.com/mcp
./sync.py add mon-serveur --type http --url https://example.com --header API_KEY=sk-xxx

# Serveur stdio
./sync.py add mon-serveur --type stdio --command "npx mon-mcp" --arg "--flag" --env TOKEN=xxx

# Limiter les cibles
./sync.py add mon-serveur --type http --url https://example.com --target cursor,claude
```

- Écrit dans `config.json` et lance `sync` automatiquement
- Si une valeur `--env` ou `--header` contient un secret (détecté par le nom de la clé), propose de l'ajouter dans `.env` avec un placeholder `${VAR}`
- Le fichier `.env` est automatiquement protégé en `chmod 600`

### remove

```bash
./sync.py remove mon-serveur
```

Supprime l'entrée de `config.json` et lance `sync` automatiquement.

### status

```bash
./sync.py status
```

Compare le contenu attendu vs le contenu actuel de chaque cible :

```
═══ MCP Sync Status ═══

  ✓ cursor     ~/.cursor/mcp.json
  ✓ claude     ~/.claude.json
  ✓ codex      ~/.codex/config.toml
  ? gemini     ~/.gemini/settings.json (absent)
  ✗ windsurf   ~/.codeium/windsurf/mcp_config.json (out of sync)

═══ Skills Sync Status ═══

  ✓ cursor     1 skill(s) synced
  ✗ gemini     1 missing
```

### install-skill

Trois modes d'utilisation :

#### Mode `--from` : importer un skill existant

```bash
./sync.py install-skill --from ~/.cursor/skills/mon-skill       # copie
./sync.py install-skill --from ~/.cursor/skills/mon-skill --move  # déplace
```

Copie (ou déplace) le dossier dans `~/.config/txSyncAI/skills/` et lance `sync --skills`.

#### Mode `--run` : exécuter un installateur et capturer le résultat

```bash
./sync.py install-skill --run "npx skills add https://github.com/org/repo --skill nom -y"
./sync.py install-skill --run "git clone https://github.com/org/skill-repo /tmp/skill"

# Passer la confirmation
./sync.py install-skill --run "npx skills add ..." --yes

# Continuer malgré un code de retour non-zéro
./sync.py install-skill --run "npx skills add ..." --force
```

Mécanisme :

1. Demande confirmation avant d'exécuter la commande (sauf `--yes` / `-y`)
2. Snapshot des dossiers skills existants dans tous les répertoires connus
3. Exécute la commande (via `shlex.split`, sans shell ; fallback `shell=True` si syntaxe complexe)
4. Abandonne si le code de retour est non-zéro (sauf `--force`)
5. Détecte les nouveaux dossiers
6. Déplace chaque nouveau skill dans `~/.config/txSyncAI/skills/`
7. Lance `sync --skills`

| Option         | Description                                            |
| -------------- | ------------------------------------------------------ |
| `--yes` / `-y` | Passe la confirmation avant exécution                  |
| `--force`      | Continue même si la commande échoue (code retour != 0) |
| `--move`       | Avec `--from`, déplace au lieu de copier               |

#### Mode interactif (sans flag)

```bash
./sync.py install-skill
# → Prompt : "Command to execute (or path of an existing skill) :"
```

## Configuration

### Serveur HTTP

```json
"mon-serveur": {
  "type": "http",
  "url": "https://example.com/mcp",
  "headers": { "API_KEY": "${MA_CLE_API}" },
  "targets": ["cursor", "codex", "claude", "gemini", "windsurf"]
}
```

### Serveur stdio

```json
"mon-serveur": {
  "type": "stdio",
  "command": "npx mon-mcp-server",
  "args": ["--flag", "value"],
  "env": { "TOKEN": "${MON_TOKEN}" },
  "targets": ["cursor", "claude"]
}
```

### Champs

| Champ     | Requis | Description                                                                    |
| --------- | ------ | ------------------------------------------------------------------------------ |
| `type`    | oui    | `"http"` ou `"stdio"`                                                          |
| `url`     | http   | URL du serveur (obligatoire pour `http`)                                       |
| `headers` | non    | Headers HTTP (supporte `${VAR}`)                                               |
| `command` | stdio  | Commande à exécuter (obligatoire pour `stdio`)                                 |
| `args`    | non    | Arguments de la commande                                                       |
| `env`     | non    | Variables d'environnement (supporte `${VAR}`)                                  |
| `targets` | non    | Liste parmi `cursor`, `codex`, `claude`, `gemini`, `windsurf` (défaut : les 5) |

La validation empêche de créer un serveur `http` sans `url` ou un serveur `stdio` sans `command`.

### Secrets

Les valeurs `${VAR}` sont résolues depuis `.env` :

```
MA_CLE_API=sk-xxx
MON_TOKEN=tok-yyy
```

Le fichier `.env` est automatiquement protégé en `chmod 600` lors des écritures.

## Skills

### Ajouter un skill manuellement

```bash
mkdir ~/.config/txSyncAI/skills/mon-skill
# créer SKILL.md et autres fichiers
./sync.py sync --skills
```

### Filtrer les cibles d'un skill

Ajouter un fichier `skill.json` dans le dossier du skill :

```
~/.config/txSyncAI/skills/mon-skill/
  SKILL.md
  skill.json    # optionnel
```

```json
{
    "targets": ["cursor", "claude"]
}
```

Si `skill.json` est absent, le skill est synchronisé vers toutes les cibles.

### Supprimer un skill

```bash
rm -rf ~/.config/txSyncAI/skills/nom-du-skill
./sync.py sync --skills  # nettoie les symlinks orphelins
```

## Formats de sortie par cible

### Cursor (`~/.cursor/mcp.json`)

```json
{
    "mcpServers": {
        "Figma": { "url": "https://mcp.figma.com/mcp" },
        "GitHub": { "command": "docker run ...", "args": [], "env": { ... } }
    }
}
```

Remplacement complet du fichier. Pas de champ `type`.

### Claude Code (`~/.claude.json`)

```json
{
    "mcpServers": {
        "Figma": { "type": "http", "url": "https://mcp.figma.com/mcp" },
        "GitHub": { "command": "docker run ...", "args": [], "env": { ... } }
    }
}
```

Merge — seule la clé `mcpServers` est remplacée. Champ `type` requis pour HTTP.

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.Figma]
url = "https://mcp.figma.com/mcp"

[mcp_servers.GitHub]
command = "docker run ..."
args = []
env = {GITHUB_PERSONAL_ACCESS_TOKEN = "..."}
```

Merge — seules les sections `mcp_servers` sont remplacées.

### Gemini CLI (`~/.gemini/settings.json`)

```json
{
  "mcpServers": {
    "Figma": { "httpUrl": "https://mcp.figma.com/mcp" },
    "GitHub": { "command": "docker run ...", "args": [], "env": { ... } }
  }
}
```

Merge — seule la clé `mcpServers` est remplacée. Utilise `httpUrl` (pas `url`) pour les serveurs HTTP.

### Windsurf (`~/.codeium/windsurf/mcp_config.json`)

```json
{
    "mcpServers": {
        "Figma": { "serverUrl": "https://mcp.figma.com/mcp" },
        "GitHub": { "command": "docker run ...", "args": [], "env": { ... } }
    }
}
```

Remplacement complet du fichier. Utilise `serverUrl` (pas `url`) pour les serveurs HTTP.

## Développement

### Tests

```bash
pip3 install --break-system-packages pytest
python3 -m pytest test_sync.py -v
```

Les tests sont entièrement isolés via des variables d'environnement :

| Variable        | Description                                                                   |
| --------------- | ----------------------------------------------------------------------------- |
| `SYNC_HOME`     | Remplace `Path.home()` (utilisé pour les chemins des cibles)                  |
| `SYNC_BASE_DIR` | Remplace `~/.config/txSyncAI` (utilisé pour `config.json`, `.env`, `skills/`) |
