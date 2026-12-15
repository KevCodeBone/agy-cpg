from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
from typing import Any

BIN_DIR = Path(__file__).resolve().parent.parent / "bin"
sys.path.insert(0, str(BIN_DIR))

from common import (  # noqa: E402
    build_brain_paths,
    ensure_fresh_cpg,
    GIT_HOOK_NAMES,
    inspect_repository,
    install_missing_git_hooks,
    is_cpg_fresh,
    resolve_brain_root,
    run_joern_script_file,
)
from models import (  # noqa: E402
    CpgStatusRequest,
    McpRequest,
    parse_mcp_request,
    QueryRecord,
    RunScriptRequest,
    SearchLibraryRequest,
)
from query_library import QueryLibrary  # noqa: E402

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "joern-cpg", "version": "1.0.0"}


def format_query_record_markdown(record: QueryRecord) -> str:
    preview = record.output_preview.strip() or "(no output captured)"
    return f"""### Script `{record.name}` (#{record.record_id}): {record.intent}
- **Call by name**: `joern_run_script(script_name="{record.name}")`
- **Language**: `{record.language}` | **Tags**: `{record.tags or 'none'}` | **Uses**: {record.use_count} | **Success**: {record.success}
```scala
{record.script_source.strip()}
```
**Sample Output**:
```text
{preview[:500]}
```"""


def handle_run_script(request: RunScriptRequest, library: QueryLibrary) -> dict[str, Any]:
    if request.run_saved_by_name:
        saved_record = library.get_by_name(request.script_name)
        if saved_record is None:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"No saved script named '{request.script_name}' found in query library.",
                    }
                ],
                "isError": True,
            }
        script_name = saved_record.name
        intent = request.intent or saved_record.intent
        tags = request.tags or saved_record.tags
        script_source = saved_record.script_source
        is_inline = saved_record.is_inline
        script_path = saved_record.script_path
    else:
        script_name = request.script_name
        intent = request.intent
        tags = request.tags
        script_source = request.script_source
        is_inline = request.is_inline
        script_path = request.script_path

    repo = inspect_repository(request.repo_path)
    brain_paths = build_brain_paths(repo)
    metadata, rebuilt = ensure_fresh_cpg(repo, brain_paths, force_rebuild=False)

    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".sc",
        prefix="mcp_query_",
        dir=str(brain_paths.workspace_dir),
        encoding="utf-8",
        delete=False,
    ) as temp_file:
        temp_file.write(script_source)
        temp_script_path = Path(temp_file.name)

    try:
        exec_result = run_joern_script_file(
            script_path=temp_script_path,
            brain_paths=brain_paths,
            language=metadata.language,
            timeout_sec=request.timeout_sec,
        )
    finally:
        if temp_script_path.exists():
            temp_script_path.unlink()

    combined_output = exec_result.stderr if not exec_result.success and exec_result.stderr else exec_result.stdout
    record = library.record_execution(
        name=script_name,
        intent=intent,
        tags=tags,
        language=metadata.language,
        repo_name=repo.slug,
        script_source=script_source,
        is_inline=is_inline,
        script_path=script_path,
        success=exec_result.success,
        output_preview=combined_output,
        execution_ms=exec_result.duration_ms,
    )

    if not exec_result.success:
        raw_error_text = exec_result.stderr if exec_result.stderr else exec_result.stdout
        return {
            "content": [{"type": "text", "text": raw_error_text}],
            "isError": True,
        }

    response_text = f"""status: success
script_name: {record.name}
library_record_id: {record.record_id}
use_count: {record.use_count}
cpg_path: {brain_paths.cpg_path}
cpg_rebuilt_before_run: {rebuilt}
language: {metadata.language}
duration_ms: {exec_result.duration_ms}
--- stdout ---
{exec_result.stdout or '(empty)'}"""
    if exec_result.stderr:
        response_text = f"{response_text}\n--- stderr ---\n{exec_result.stderr}"

    return {
        "content": [{"type": "text", "text": response_text}],
        "isError": False,
    }


def handle_search_library(request: SearchLibraryRequest, library: QueryLibrary) -> dict[str, Any]:
    records = library.search(
        query=request.query,
        language=request.language,
        only_successful=request.only_successful,
        limit=request.limit,
    )
    if not records:
        return {
            "content": [
                {
                    "type": "text",
                    "text": "No matching Scala scripts found in the query library.",
                }
            ],
            "isError": False,
        }

    rendered = "\n\n".join(format_query_record_markdown(record) for record in records)
    return {
        "content": [{"type": "text", "text": rendered}],
        "isError": False,
    }


def handle_cpg_status(request: CpgStatusRequest) -> dict[str, Any]:
    repo = inspect_repository(request.repo_path)
    brain_paths = build_brain_paths(repo)

    newly_installed_hooks: list[str] = []
    if request.install_git_hooks:
        newly_installed_hooks = install_missing_git_hooks(repo)

    rebuilt = False
    if request.rebuild:
        _, rebuilt = ensure_fresh_cpg(repo, brain_paths, force_rebuild=True)

    fresh = is_cpg_fresh(repo, brain_paths)
    installed_git_hooks: list[str] = []
    if repo.is_git_repo and repo.hooks_dir is not None:
        for hook_name in GIT_HOOK_NAMES:
            if (repo.hooks_dir / hook_name).exists():
                installed_git_hooks.append(hook_name)

    payload = {
        "repo_root": str(repo.root_path),
        "is_git_repo": repo.is_git_repo,
        "branch": repo.branch,
        "head_commit": repo.head_commit,
        "tree_fingerprint": repo.tree_fingerprint,
        "cpg_path": str(brain_paths.cpg_path),
        "cpg_exists": brain_paths.cpg_path.is_file(),
        "cpg_fresh": fresh,
        "rebuilt_now": rebuilt,
        "topology_path": str(brain_paths.topology_path),
        "library_db_path": str(brain_paths.library_db_path),
        "git_hooks_present": installed_git_hooks,
        "git_hooks_newly_installed": newly_installed_hooks,
    }
    return {
        "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
        "isError": False,
    }


TOOL_DEFINITIONS = [
        {
            "name": "joern_run_script",
            "description": (
                "Run a saved query by 'script_name', OR execute a new inline Joern Scala snippet "
                "or .sc script file against the repository's CPG in Antigravity brain storage. "
                "When running a new script, 'intent' is required so it is named and indexed in "
                "the SQLite RAG library for future sessions."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "script_name": {
                        "type": "string",
                        "description": (
                            "Name of a saved script from joern_search_library to run directly "
                            "(when 'script' and 'script_path' are omitted), OR optional custom "
                            "slug name to assign when saving a new script."
                        ),
                    },
                    "intent": {
                        "type": "string",
                        "description": (
                            "Clear natural-language description of what this query answers "
                            "(required for new scripts; optional when calling a saved 'script_name')."
                        ),
                    },
                    "script": {
                        "type": "string",
                        "description": "Inline Scala snippet or full @main script (mutually exclusive with script_path).",
                    },
                    "script_path": {
                        "type": "string",
                        "description": "Path to an existing .sc file (mutually exclusive with script).",
                    },
                    "repo_path": {
                        "type": "string",
                        "description": "Target repository directory (defaults to current working directory).",
                    },
                    "tags": {
                        "type": "string",
                        "description": "Comma-separated topic tags (e.g. 'http,handlers,sql').",
                    },
                    "timeout_sec": {
                        "type": "integer",
                        "description": "Execution timeout in seconds (10-300, default 60).",
                    },
                },
            },
        },
        {
            "name": "joern_search_library",
            "description": (
                "Search the SQLite FTS5 library of previously executed Joern Scala scripts and "
                "starter recipes by natural-language intent, keywords, or language."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Natural-language search query describing the code question or Joern API.",
                    },
                    "language": {
                        "type": "string",
                        "description": "Optional language filter (e.g. 'golang', 'pythonsrc', 'jssrc').",
                    },
                    "only_successful": {
                        "type": "boolean",
                        "description": "Only return scripts that succeeded (default true).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of examples to return (1-25, default 5).",
                    },
                },
                "required": ["query"],
            },
        },
        {
            "name": "joern_cpg_status",
            "description": (
                "Inspect the repository's Joern CPG status in brain storage, check freshness, "
                "and optionally force a rebuild or install missing git hooks."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "repo_path": {
                        "type": "string",
                        "description": "Target repository directory (defaults to current working directory).",
                    },
                    "rebuild": {
                        "type": "boolean",
                        "description": "Force CPG rebuild before returning status (default false).",
                    },
                    "install_git_hooks": {
                        "type": "boolean",
                        "description": "Install missing git hooks (never overwrites existing hooks).",
                    },
                },
            },
        },
    ]


def dispatch_mcp_request(request: McpRequest, library: QueryLibrary) -> dict[str, Any] | None:
    if request.method == "notifications/initialized" or request.request_id is None:
        return None

    if request.method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": request.request_id,
            "result": {
                "protocolVersion": request.protocol_version or MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }

    if request.method == "ping":
        return {"jsonrpc": "2.0", "id": request.request_id, "result": {}}

    if request.method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": request.request_id,
            "result": {"tools": TOOL_DEFINITIONS},
        }

    if request.method == "tools/call":
        if request.run_script_request is not None:
            tool_result = handle_run_script(request.run_script_request, library)
        elif request.search_library_request is not None:
            tool_result = handle_search_library(request.search_library_request, library)
        elif request.cpg_status_request is not None:
            tool_result = handle_cpg_status(request.cpg_status_request)
        else:
            raise ValueError(f"Invalid tool dispatch state for {request.tool_name}")

        return {"jsonrpc": "2.0", "id": request.request_id, "result": tool_result}

    return {
        "jsonrpc": "2.0",
        "id": request.request_id,
        "error": {"code": -32601, "message": f"Method not found: {request.method}"},
    }


def read_next_message() -> tuple[McpRequest | None, bool]:
    first_line = sys.stdin.buffer.readline()
    if not first_line:
        return None, False

    decoded_first = first_line.decode("utf-8").strip()
    while decoded_first == "":
        next_line = sys.stdin.buffer.readline()
        if not next_line:
            return None, False
        decoded_first = next_line.decode("utf-8").strip()

    if decoded_first.lower().startswith("content-length:"):
        length = int(decoded_first.split(":", 1)[1].strip())
        while True:
            header_line = sys.stdin.buffer.readline()
            if not header_line or header_line.decode("utf-8").strip() == "":
                break
        body_bytes = sys.stdin.buffer.read(length)
        raw_payload = json.loads(body_bytes.decode("utf-8"))
        return parse_mcp_request(raw_payload, MCP_PROTOCOL_VERSION), True

    raw_payload = json.loads(decoded_first)
    return parse_mcp_request(raw_payload, MCP_PROTOCOL_VERSION), False


def write_mcp_response(payload: dict[str, Any], use_content_length: bool) -> None:
    serialized = json.dumps(payload)
    if use_content_length:
        body = serialized.encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("utf-8")
        sys.stdout.buffer.write(header + body)
        sys.stdout.buffer.flush()
    else:
        sys.stdout.write(serialized + "\n")
        sys.stdout.flush()


def main() -> int:
    library = QueryLibrary(resolve_brain_root() / "library.db")
    while True:
        request, framed = read_next_message()
        if request is None:
            break

        response = dispatch_mcp_request(request, library)
        if response is not None:
            write_mcp_response(response, framed)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
