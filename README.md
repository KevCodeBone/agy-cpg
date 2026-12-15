# joern-cpg

An [Antigravity](https://antigravity.google) plugin that maintains a live [Joern](https://joern.io) Code Property Graph (CPG) for your workspace, injects a budgeted codebase topology map at the start of every agent session, and exposes an MCP server backed by a self-growing SQLite FTS5 library of Joern Scala queries.

---

## Premise

Coding agents usually start every session blind. Before writing a single line of code, they burn turns running `find`, `grep`, and reading scattered files to piece together where routes are registered, which functions sit on hot paths, what data models exist, and where persistence or external I/O happens. Worse, when an agent misses an existing pipeline or abstraction, it invents a parallel one.

`joern-cpg` replaces ad-hoc guesswork with static program structure derived directly from a Joern Code Property Graph:

1. **Immediate architectural orientation (zero wasted turns):** On `SessionStart`, the plugin ensures the repository's CPG is fresh, runs a topology traversal (`scripts/topology.sc`), and injects a 6-shard structural overview directly into the agent's context—strictly capped at **16,000 tokens** via proportional water-filling budgeting so large repos never blow out the context window.
2. **Integrate before inventing:** By surfacing entry points, call-graph centrality, data models, I/O sinks, and reusable components upfront (reinforced by `rules/AGENTS.md`), the agent sees existing pipelines before proposing changes.
3. **Hands-off freshness:** CPGs go stale quickly if humans have to remember to rebuild them. `joern-cpg` fingerprints the workspace (git HEAD + dirty working tree, or file size/mtime in non-git directories), triggers non-blocking background rebuilds on `PostToolUse` (`write_file`, `edit_file`, `run_command`), and automatically installs missing Git hooks (`post-checkout`, `post-merge`, `post-commit`, `post-rewrite`) without overwriting existing hooks.
4. **Compounding query memory (RAG over `.sc` scripts):** Writing Joern Scala traversals from scratch every time is slow and error-prone. The bundled MCP server records every query executed via `joern_run_script`—alongside its natural-language `intent`, `tags`, language, and output preview—into a local SQLite FTS5 database (`library.db`) seeded with starter recipes. Before writing a new traversal, the agent queries `joern_search_library` to reuse proven scripts from prior sessions.
5. **Sandbox-friendly brain storage:** All generated CPGs, caches, logs, and `library.db` live under Antigravity's brain directory (`~/.gemini/antigravity-cli/brain/joern/`), keeping your repository clean and allowing the agent to inspect artifacts without extra permission prompts.

---

## Install

### Prerequisites

- **Antigravity CLI (`agy`)**
- **Python 3.10+** (standard library only — no `pip` dependencies required)
- **Java (JDK)** required by Joern (see [Joern installation docs](https://docs.joern.io/installation/))
- **Joern CLI** (`joern` and `joern-parse`)
- **POSIX environment** (Linux/macOS; uses `fcntl.flock` and `bash`)
- **Git** (optional; enables automatic Git hook syncing, though non-git workspaces are also supported)

### 1. Install Joern CLI

Install Joern using the upstream installer:

```bash
mkdir -p ~/.local/joern ~/.local/bin
curl -L https://github.com/joernio/joern/releases/latest/download/joern-install.sh -o /tmp/joern-install.sh
chmod +x /tmp/joern-install.sh
/tmp/joern-install.sh --install-dir="$HOME/.local/joern" --reinstall --without-plugins
```

Ensure `joern` and `joern-parse` are executable in one of the locations `joern-cpg` automatically searches:

- Anywhere on `PATH`
- `~/.local/bin/`
- `~/.local/joern/joern-cli/`
- `/usr/local/bin/`

Verify Joern is available:

```bash
joern --version
which joern-parse || ls ~/.local/joern/joern-cli/joern-parse
```

### 2. Install the `joern-cpg` Plugin

Clone this repository:

```bash
git clone https://github.com/KevCodeBone/agy-cpg.git ~/agy-cpg
```

Then choose one of the installation scopes below:

#### Option A — Global install via Antigravity CLI (recommended)

```bash
agy plugin install ~/agy-cpg
```

#### Option B — Global install via symlink (ideal for plugin development)

Antigravity automatically discovers global plugins under `~/.gemini/config/plugins/`:

```bash
mkdir -p ~/.gemini/config/plugins
ln -s ~/agy-cpg ~/.gemini/config/plugins/joern-cpg
```

#### Option C — Project-scoped install

To enable `joern-cpg` for a single repository (and optionally share it with your team):

```bash
mkdir -p .agents/plugins
cp -r ~/agy-cpg .agents/plugins/joern-cpg
```

### 3. Verify Installation

Validate the plugin manifest and confirm Antigravity sees it:

```bash
agy plugin validate ~/.gemini/config/plugins/joern-cpg
agy plugin list
```

(Optional) Pre-warm the CPG and topology cache for a repository before starting your first session:

```bash
python3 ~/.gemini/config/plugins/joern-cpg/bin/cpg_sync.py \
  --repo /path/to/your/repo \
  --install-hooks
```

Start a new `agy` session in any supported repository—the sharded topology preamble will be injected automatically at session start, and the `joern-cpg` MCP tools will be available.

---

## How It Works

### Sharded Topology Preamble (<= 16k Tokens)

On `SessionStart`, `bin/session_start.py` ensures the CPG matches the current workspace fingerprint, runs `scripts/topology.sc`, and allocates the 16,000-token budget across six weighted shards (`bin/topology_budget.py`):

| Shard | Weight | Contents |
|---|---|---|
| `repo_overview` | `0.10` | File counts, internal methods (all & non-test), external symbols, type declarations, call sites |
| `packages_modules` | `0.15` | Package/directory distribution, file/method counts, and sample symbols |
| `api_and_entrypoints` | `0.25` | HTTP routes/server registrations, env/header accessors, and handler/entry symbols with callees |
| `hot_paths` | `0.25` | Methods ranked by call-graph centrality (`fan_in`, `fan_out`, external calls) and primary call chains |
| `stores_and_types` | `0.15` | Core structs/classes/types and persistence or external I/O sinks (`sql`, `pgx`, `http`, `grpc`, `redis`, etc.) |
| `integration_map` | `0.10` | Existing reusable components and extension points to integrate with before adding parallel paths |

Small shards donate unused budget to larger shards via water-filling allocation; if a shard still exceeds its cap, it trims cleanly with a reminder to query the full CPG via MCP.

### Automatic Lifecycle Synchronization

- **SessionStart (`hooks.json` -> `bin/session_start.py`)**: Installs any missing Git hooks, rebuilds the CPG only if the tree fingerprint changed, renders the budgeted topology, and injects it as a system message.
- **PostToolUse (`hooks.json` -> `bin/post_tool_use.py`)**: After `write_file`, `edit_file`, or `run_command`, checks CPG freshness; if stale, spawns a detached background `bin/cpg_sync.py` job serialized by an exclusive file lock (`rebuild.lock`).
- **Git Hooks (`bin/git_hook.sh`)**: Automatically installs `post-checkout`, `post-merge`, `post-commit`, and `post-rewrite` hooks pointing to `bin/cpg_sync.py` (never overwrites hooks that already exist; respects `core.hooksPath`).

### MCP Server & SQLite FTS5 Query Library

`mcp/joern_mcp.py` exposes three tools:

- **`joern_search_library`**: Searches `library.db` using SQLite FTS5 (`porter unicode61` tokenizer + BM25 ranking over `name`, `intent`, `tags`, `language`, `script_source`, and `output_preview`). Pre-seeded with 4 named starter recipes (`list-internal-methods`, `trace-callers-callees`, `find-http-handlers`, `locate-database-sinks`). Each match includes its `script_name`, `use_count`, source, and sample output.
- **`joern_run_script`**: Runs a saved script directly by `script_name` (e.g. `{"script_name": "find-http-handlers"}`), OR executes a new inline Scala snippet (auto-wrapped in `@main def main(): Unit` if omitted) or `.sc` file against the repo's CPG. Every run increments `use_count`; new scripts require a descriptive `intent` (and optional `script_name` / `tags`) and are automatically named and indexed in `library.db`.
- **`joern_cpg_status`**: Reports repository identity, branch/commit/fingerprint, CPG freshness, brain paths, and Git hook status, with optional `rebuild` and `install_git_hooks` flags.

---

## Supported Languages

`bin/common.py` auto-detects the primary Joern frontend from file extensions (falling back to Joern's `auto` mode):

| Extensions | Joern Frontend |
|---|---|
| `.go` | `golang` |
| `.py` | `pythonsrc` |
| `.js`, `.jsx`, `.ts`, `.tsx` | `jssrc` |
| `.java` | `javasrc` |
| `.kt`, `.kts` | `kotlin` |
| `.rs` | `rust` |
| `.c`, `.h`, `.cpp`, `.cc`, `.hpp` | `c` |
| `.php` | `php` |
| `.rb` | `rubysrc` |
| `.cs` | `csharpsrc` |
| `.swift` | `swiftsrc` |

---

## Storage & Configuration

By default, state is stored in Antigravity's brain directory (`~/.gemini/antigravity-cli/brain/joern/`):

```text
~/.gemini/antigravity-cli/brain/joern/
├── library.db                    # Shared SQLite FTS5 Scala query RAG database
└── repos/
    └── <slug>_<hash>/
        ├── cpg.bin               # Rendered Joern Code Property Graph
        ├── meta.json             # Repo root, branch, HEAD, fingerprint, language, Joern version
        ├── topology.md           # Latest budgeted 6-shard topology output
        ├── rebuild.lock          # flock mutex for concurrent rebuild safety
        ├── rebuild.log           # Background PostToolUse sync logs
        └── workspace/            # Joern scratch workspace
```

- Override the storage location by setting the `JOERN_BRAIN_DIR` environment variable.
- Force a manual rebuild at any time:
  ```bash
  python3 bin/cpg_sync.py --repo /path/to/repo --force
  ```

---

## Plugin Layout

```text
joern-cpg/
├── plugin.json                   # Antigravity plugin manifest
├── hooks.json                    # SessionStart & PostToolUse hook definitions
├── mcp_config.json               # MCP server entrypoint (python3 ./mcp/joern_mcp.py)
├── rules/
│   └── AGENTS.md                 # Workspace rules guiding topology & RAG usage
├── skills/
│   └── joern-cpg/SKILL.md        # Skill instructions for CPG querying workflow
├── scripts/
│   └── topology.sc               # Joern Scala script emitting the 6 topology shards
├── bin/
│   ├── common.py                 # Repo fingerprinting, Joern discovery, CPG render, Git hooks
│   ├── cpg_sync.py               # Standalone CLI for CPG & topology synchronization
│   ├── git_hook.sh               # Wrapper invoked by installed Git hooks
│   ├── models.py                 # Frozen dataclasses and boundary parsers
│   ├── post_tool_use.py          # Non-blocking PostToolUse freshness watcher
│   ├── session_start.py          # SessionStart hook emitting the topology preamble
│   └── topology_budget.py        # 16k-token water-filling shard budgeter
└── mcp/
    ├── joern_mcp.py              # Stdio JSON-RPC MCP server
    └── query_library.py          # SQLite FTS5 query storage and BM25 search
```
