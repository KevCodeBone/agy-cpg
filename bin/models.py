from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any


@dataclass(frozen=True)
class RepositoryIdentity:
    root_path: Path
    slug: str
    repo_id: str
    is_git_repo: bool
    git_dir: Path | None
    hooks_dir: Path | None
    branch: str
    head_commit: str
    tree_fingerprint: str


@dataclass(frozen=True)
class BrainPaths:
    brain_root: Path
    library_db_path: Path
    repo_dir: Path
    cpg_path: Path
    meta_path: Path
    topology_path: Path
    workspace_dir: Path
    lock_path: Path
    rebuild_log_path: Path


@dataclass(frozen=True)
class CpgMetadata:
    repo_root: str
    repo_id: str
    branch: str
    head_commit: str
    tree_fingerprint: str
    language: str
    rendered_at: str
    joern_version: str
    render_duration_ms: int


@dataclass(frozen=True)
class HookInput:
    hook_event_name: str
    conversation_id: str
    workspace_paths: tuple[str, ...]
    artifact_directory_path: str
    cwd: str
    tool_name: str
    tool_error: str


@dataclass(frozen=True)
class TopologyShard:
    name: str
    title: str
    weight: float
    lines: tuple[str, ...]


@dataclass(frozen=True)
class BudgetedShard:
    name: str
    title: str
    allocated_chars: int
    used_chars: int
    trimmed_lines: int
    content: str


@dataclass(frozen=True)
class QueryExecutionResult:
    success: bool
    stdout: str
    stderr: str
    duration_ms: int
    cpg_path: str
    language: str


@dataclass(frozen=True)
class QueryRecord:
    record_id: int
    name: str
    intent: str
    tags: str
    language: str
    repo_name: str
    script_source: str
    is_inline: bool
    script_path: str
    success: bool
    output_preview: str
    execution_ms: int
    use_count: int
    created_at: str
    last_used_at: str
    rank_score: float


@dataclass(frozen=True)
class RunScriptRequest:
    intent: str
    script_name: str
    script_source: str
    is_inline: bool
    script_path: str
    run_saved_by_name: bool
    repo_path: Path
    tags: str
    timeout_sec: int


@dataclass(frozen=True)
class SearchLibraryRequest:
    query: str
    language: str
    only_successful: bool
    limit: int


@dataclass(frozen=True)
class CpgStatusRequest:
    repo_path: Path
    rebuild: bool
    install_git_hooks: bool


@dataclass(frozen=True)
class McpRequest:
    request_id: int | str | None
    method: str
    protocol_version: str
    tool_name: str
    run_script_request: RunScriptRequest | None
    search_library_request: SearchLibraryRequest | None
    cpg_status_request: CpgStatusRequest | None


def require_non_empty_string(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Expected string for {field_name}")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"Expected non-empty string for {field_name}")
    return cleaned


def optional_string(raw_mapping: dict[str, Any], key: str, default: str = "") -> str:
    if key not in raw_mapping or raw_mapping[key] is None:
        return default
    value = raw_mapping[key]
    if not isinstance(value, str):
        raise ValueError(f"Expected string for {key}")
    return value


def optional_int(raw_mapping: dict[str, Any], key: str, default: int) -> int:
    if key not in raw_mapping or raw_mapping[key] is None:
        return default
    value = raw_mapping[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Expected integer for {key}")
    return value


def optional_bool(raw_mapping: dict[str, Any], key: str, default: bool) -> bool:
    if key not in raw_mapping or raw_mapping[key] is None:
        return default
    value = raw_mapping[key]
    if not isinstance(value, bool):
        raise ValueError(f"Expected boolean for {key}")
    return value


def parse_hook_input(raw_payload: Any) -> HookInput:
    if not isinstance(raw_payload, dict):
        raise ValueError("Hook input payload must be a JSON object")

    workspace_list: list[str] = []
    if "workspacePaths" in raw_payload and raw_payload["workspacePaths"] is not None:
        raw_workspaces = raw_payload["workspacePaths"]
        if not isinstance(raw_workspaces, list):
            raise ValueError("workspacePaths must be a list")
        for item in raw_workspaces:
            if not isinstance(item, str):
                raise ValueError("workspacePaths entries must be strings")
            if item.strip():
                workspace_list.append(item.strip())

    tool_name = ""
    if "toolCall" in raw_payload and raw_payload["toolCall"] is not None:
        raw_tool_call = raw_payload["toolCall"]
        if not isinstance(raw_tool_call, dict):
            raise ValueError("toolCall must be a JSON object")
        tool_name = optional_string(raw_tool_call, "name")

    return HookInput(
        hook_event_name=optional_string(raw_payload, "hookEventName"),
        conversation_id=optional_string(raw_payload, "conversationId"),
        workspace_paths=tuple(workspace_list),
        artifact_directory_path=optional_string(raw_payload, "artifactDirectoryPath"),
        cwd=optional_string(raw_payload, "cwd"),
        tool_name=tool_name,
        tool_error=optional_string(raw_payload, "error"),
    )


def parse_cpg_metadata(raw_payload: Any) -> CpgMetadata:
    if not isinstance(raw_payload, dict):
        raise ValueError("CPG metadata payload must be a JSON object")

    if "repo_root" not in raw_payload:
        raise ValueError("Missing repo_root in CPG metadata")
    if "repo_id" not in raw_payload:
        raise ValueError("Missing repo_id in CPG metadata")
    if "tree_fingerprint" not in raw_payload:
        raise ValueError("Missing tree_fingerprint in CPG metadata")

    return CpgMetadata(
        repo_root=require_non_empty_string(raw_payload["repo_root"], "repo_root"),
        repo_id=require_non_empty_string(raw_payload["repo_id"], "repo_id"),
        branch=optional_string(raw_payload, "branch", "detached"),
        head_commit=optional_string(raw_payload, "head_commit", "none"),
        tree_fingerprint=require_non_empty_string(
            raw_payload["tree_fingerprint"], "tree_fingerprint"
        ),
        language=optional_string(raw_payload, "language", "unknown"),
        rendered_at=optional_string(raw_payload, "rendered_at"),
        joern_version=optional_string(raw_payload, "joern_version"),
        render_duration_ms=optional_int(raw_payload, "render_duration_ms", 0),
    )


def wrap_inline_scala_snippet(snippet: str) -> str:
    if "@main" in snippet and "def " in snippet:
        return snippet
    indented = "\n".join(f"  {line}" for line in snippet.splitlines())
    return f"""@main def main(): Unit = {{
{indented}
}}
"""


def normalize_script_name(raw_name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw_name.strip().lower()).strip("-._")
    if not cleaned:
        raise ValueError(f"Invalid script_name: {raw_name!r}")
    return cleaned[:64].rstrip("-._")


def parse_run_script_request(raw_args: dict[str, Any]) -> RunScriptRequest:
    raw_script_name = optional_string(raw_args, "script_name").strip()
    script_name = normalize_script_name(raw_script_name) if raw_script_name else ""
    inline_script = optional_string(raw_args, "script").strip()
    raw_script_path = optional_string(raw_args, "script_path").strip()

    if inline_script and raw_script_path:
        raise ValueError("Provide either 'script' or 'script_path', not both")

    raw_repo = optional_string(raw_args, "repo_path").strip()
    repo_path = Path(raw_repo).expanduser().resolve() if raw_repo else Path.cwd().resolve()
    tags = optional_string(raw_args, "tags").strip()
    timeout_sec = max(10, min(optional_int(raw_args, "timeout_sec", 60), 300))

    if not inline_script and not raw_script_path:
        if not script_name:
            raise ValueError(
                "Provide 'script_name' to run a saved script, or provide 'intent' with 'script' or 'script_path'"
            )
        intent = optional_string(raw_args, "intent").strip()
        return RunScriptRequest(
            intent=intent,
            script_name=script_name,
            script_source="",
            is_inline=False,
            script_path="",
            run_saved_by_name=True,
            repo_path=repo_path,
            tags=tags,
            timeout_sec=timeout_sec,
        )

    if "intent" not in raw_args:
        raise ValueError("Missing required argument: intent")
    intent = require_non_empty_string(raw_args["intent"], "intent")

    if raw_script_path:
        resolved_script = Path(raw_script_path).expanduser().resolve()
        if not resolved_script.is_file():
            raise FileNotFoundError(f"Script file does not exist: {resolved_script}")
        script_source = resolved_script.read_text(encoding="utf-8")
        is_inline = False
        script_path_str = str(resolved_script)
    else:
        script_source = wrap_inline_scala_snippet(inline_script)
        is_inline = True
        script_path_str = ""

    return RunScriptRequest(
        intent=intent,
        script_name=script_name,
        script_source=script_source,
        is_inline=is_inline,
        script_path=script_path_str,
        run_saved_by_name=False,
        repo_path=repo_path,
        tags=tags,
        timeout_sec=timeout_sec,
    )


def parse_search_library_request(raw_args: dict[str, Any]) -> SearchLibraryRequest:
    if "query" not in raw_args:
        raise ValueError("Missing required argument: query")
    query = require_non_empty_string(raw_args["query"], "query")
    language = optional_string(raw_args, "language").strip().lower()
    only_successful = optional_bool(raw_args, "only_successful", True)
    limit = max(1, min(optional_int(raw_args, "limit", 5), 25))

    return SearchLibraryRequest(
        query=query,
        language=language,
        only_successful=only_successful,
        limit=limit,
    )


def parse_cpg_status_request(raw_args: dict[str, Any]) -> CpgStatusRequest:
    raw_repo = optional_string(raw_args, "repo_path").strip()
    repo_path = Path(raw_repo).expanduser().resolve() if raw_repo else Path.cwd().resolve()
    rebuild = optional_bool(raw_args, "rebuild", False)
    install_hooks = optional_bool(raw_args, "install_git_hooks", False)

    return CpgStatusRequest(
        repo_path=repo_path,
        rebuild=rebuild,
        install_git_hooks=install_hooks,
    )


def parse_mcp_request(raw_payload: Any, default_protocol_version: str) -> McpRequest:
    if not isinstance(raw_payload, dict):
        raise ValueError("MCP request must be a JSON object")
    if "method" not in raw_payload or not isinstance(raw_payload["method"], str):
        raise ValueError("MCP request requires a string method")

    method = raw_payload["method"]
    request_id = raw_payload["id"] if "id" in raw_payload else None
    if request_id is not None and not isinstance(request_id, (int, str)):
        raise ValueError("MCP request id must be string, int, or null")

    params: dict[str, Any] = {}
    if "params" in raw_payload and raw_payload["params"] is not None:
        if not isinstance(raw_payload["params"], dict):
            raise ValueError("MCP params must be a JSON object")
        params = raw_payload["params"]

    protocol_version = optional_string(params, "protocolVersion", default_protocol_version)
    tool_name = ""
    run_script_request: RunScriptRequest | None = None
    search_library_request: SearchLibraryRequest | None = None
    cpg_status_request: CpgStatusRequest | None = None

    if method == "tools/call":
        if "name" not in params:
            raise ValueError("tools/call requires params.name")
        tool_name = require_non_empty_string(params["name"], "params.name")
        raw_args: dict[str, Any] = {}
        if "arguments" in params and params["arguments"] is not None:
            if not isinstance(params["arguments"], dict):
                raise ValueError("tools/call params.arguments must be a JSON object")
            raw_args = params["arguments"]

        if tool_name == "joern_run_script":
            run_script_request = parse_run_script_request(raw_args)
        elif tool_name == "joern_search_library":
            search_library_request = parse_search_library_request(raw_args)
        elif tool_name == "joern_cpg_status":
            cpg_status_request = parse_cpg_status_request(raw_args)
        else:
            raise ValueError(f"Unknown tool: {tool_name}")

    return McpRequest(
        request_id=request_id,
        method=method,
        protocol_version=protocol_version,
        tool_name=tool_name,
        run_script_request=run_script_request,
        search_library_request=search_library_request,
        cpg_status_request=cpg_status_request,
    )
