---
name: joern-cpg
description: >-
  Use this skill when exploring codebase call graphs, hot paths, dataflows,
  entry points, or running custom Joern Scala (.sc) queries against the
  repository CPG stored in Antigravity brain storage.
---

# Joern CPG Querying & RAG Workflow

## 1. Check the Startup Topology Map
Each session starts with a budgeted (<=16k tokens) 6-shard topology preamble:
- `repo_overview`: file/method/type/call counts
- `packages_modules`: package/directory symbol distribution
- `api_and_entrypoints`: routes, handlers, and entry symbols
- `hot_paths`: highest-centrality methods and call chains
- `stores_and_types`: core structs/models and persistence/IO sinks
- `integration_map`: reusable components to integrate with before writing new paths

## 2. Search the Query Library First (RAG)
Before authoring a new Scala traversal, call `joern_search_library`:
- Pass a natural-language `query` describing the question (for example: `"find http handlers"`, `"trace callers of Validate"`, `"database inserts"`).
- Optionally filter by `language` (such as `golang`, `pythonsrc`, `jssrc`).

## 3. Execute Inline Snippets or `.sc` Files
Call `joern_run_script` with:
- `intent` (required): clear sentence explaining what the script investigates.
- `script` (inline Scala, auto-wrapped in `@main def main(): Unit` if needed) OR `script_path`.
- `tags` (optional): comma-separated keywords for future retrieval.

All CPGs and `library.db` live under `~/.gemini/antigravity-cli/brain/joern/` and require no extra sandbox permissions to inspect.
