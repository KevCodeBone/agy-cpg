# Joern CPG Workspace Rules

- Every session receives a sharded codebase topology preamble generated from the repository's Joern CPG stored under `~/.gemini/antigravity-cli/brain/joern/`.
- Use the topology shards (`api_and_entrypoints`, `hot_paths`, `stores_and_types`, `integration_map`) to integrate with existing pipelines and components before introducing parallel implementations.
- Before writing a new Joern Scala (`.sc`) query, call `joern_search_library` on the `joern-cpg` MCP server to inspect past queries and starter recipes matching your task.
- When running queries via `joern_run_script`, always provide a concise, descriptive `intent` (and optional `tags`) so the SQLite FTS5 query library grows into a high-signal RAG reference for future sessions.
