from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Iterator

from models import (
    BrainPaths,
    CpgMetadata,
    HookInput,
    parse_cpg_metadata,
    QueryExecutionResult,
    RepositoryIdentity,
)

PLUGIN_ROOT = Path(__file__).resolve().parent.parent

IGNORED_DIR_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "vendor",
        "target",
        "build",
        "dist",
        "__pycache__",
        ".venv",
        "venv",
        "workspace",
        ".agents",
    }
)

GIT_HOOK_NAMES = ("post-checkout", "post-merge", "post-commit", "post-rewrite")

LANGUAGE_EXTENSION_COUNTS = {
    ".go": "golang",
    ".py": "pythonsrc",
    ".js": "jssrc",
    ".jsx": "jssrc",
    ".ts": "jssrc",
    ".tsx": "jssrc",
    ".java": "javasrc",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".cpp": "c",
    ".cc": "c",
    ".hpp": "c",
    ".php": "php",
    ".rb": "rubysrc",
    ".cs": "csharpsrc",
    ".swift": "swiftsrc",
}


def resolve_brain_root(artifact_directory_path: str = "") -> Path:
    if "JOERN_BRAIN_DIR" in os.environ:
        override = os.environ["JOERN_BRAIN_DIR"].strip()
        if override:
            return Path(override).expanduser().resolve()

    if artifact_directory_path:
        artifact_path = Path(artifact_directory_path).expanduser().resolve()
        for candidate in (artifact_path,) + tuple(artifact_path.parents):
            if candidate.name == "brain":
                return candidate / "joern"

    return Path.home() / ".gemini" / "antigravity-cli" / "brain" / "joern"


def find_joern_binary(binary_name: str) -> str:
    discovered = shutil.which(binary_name)
    if discovered:
        return discovered

    fallback_candidates = (
        Path.home() / ".local" / "bin" / binary_name,
        Path.home() / ".local" / "joern" / "joern-cli" / binary_name,
        Path("/usr/local/bin") / binary_name,
    )
    for candidate in fallback_candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)

    raise FileNotFoundError(
        f"Joern binary '{binary_name}' was not found on PATH or in ~/.local/joern/joern-cli"
    )


def run_subprocess(
    args: list[str],
    cwd: Path,
    timeout_sec: int = 120,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    local_bin = str(Path.home() / ".local" / "bin")
    current_path = env["PATH"] if "PATH" in env else ""
    if local_bin not in current_path.split(":"):
        env["PATH"] = f"{local_bin}:{current_path}" if current_path else local_bin

    return subprocess.run(
        args,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
    )


def choose_target_directory(hook_input: HookInput) -> Path:
    if hook_input.workspace_paths:
        return Path(hook_input.workspace_paths[0]).expanduser().resolve()
    if hook_input.cwd:
        return Path(hook_input.cwd).expanduser().resolve()
    return Path.cwd().resolve()


def sanitize_slug(raw_name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw_name.strip()).strip("-").lower()
    return cleaned or "workspace"


def run_git(repo_dir: Path, git_args: list[str]) -> str | None:
    result = run_subprocess(["git", "-C", str(repo_dir)] + git_args, cwd=repo_dir, timeout_sec=10)
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def resolve_git_path(repo_root: Path, git_relative_or_abs: str) -> Path:
    candidate = Path(git_relative_or_abs)
    if candidate.is_absolute():
        return candidate.resolve()
    return (repo_root / candidate).resolve()


def collect_source_tree_entries(root_path: Path) -> list[str]:
    entries: list[str] = []
    for current_dir, dir_names, file_names in os.walk(root_path):
        dir_names[:] = sorted(name for name in dir_names if name not in IGNORED_DIR_NAMES)
        current_path = Path(current_dir)
        for file_name in sorted(file_names):
            full_path = current_path / file_name
            if not full_path.is_file():
                continue
            stat_result = full_path.stat()
            rel_path = full_path.relative_to(root_path).as_posix()
            entries.append(f"{rel_path}:{stat_result.st_size}:{stat_result.st_mtime_ns}")
    return entries


def compute_tree_fingerprint(root_path: Path, is_git_repo: bool, head_commit: str) -> str:
    hasher = hashlib.sha256()
    hasher.update(str(root_path).encode("utf-8"))

    if is_git_repo:
        hasher.update(head_commit.encode("utf-8"))
        status_output = run_git(root_path, ["status", "--porcelain=v1", "--untracked-files=all"])
        status_text = status_output or ""
        hasher.update(status_text.encode("utf-8"))
        for line in status_text.splitlines():
            if len(line) < 4:
                continue
            raw_rel = line[3:]
            if " -> " in raw_rel:
                raw_rel = raw_rel.split(" -> ", 1)[1]
            candidate = root_path / raw_rel.strip().strip('"')
            if candidate.is_file():
                stat_result = candidate.stat()
                hasher.update(
                    f"{raw_rel}:{stat_result.st_size}:{stat_result.st_mtime_ns}".encode("utf-8")
                )
        return hasher.hexdigest()[:24]

    for entry in collect_source_tree_entries(root_path):
        hasher.update(entry.encode("utf-8"))
    return hasher.hexdigest()[:24]


def inspect_repository(target_path: Path) -> RepositoryIdentity:
    resolved_target = target_path.expanduser().resolve()
    if resolved_target.is_file():
        resolved_target = resolved_target.parent

    top_level = run_git(resolved_target, ["rev-parse", "--show-toplevel"])
    if top_level:
        root_path = Path(top_level).resolve()
        is_git_repo = True
        raw_git_dir = run_git(root_path, ["rev-parse", "--git-dir"])
        git_dir = resolve_git_path(root_path, raw_git_dir) if raw_git_dir else root_path / ".git"
        raw_hooks_path = run_git(root_path, ["config", "--path", "core.hooksPath"])
        if raw_hooks_path:
            hooks_dir = resolve_git_path(root_path, raw_hooks_path)
        else:
            hooks_dir = git_dir / "hooks"
        branch = run_git(root_path, ["rev-parse", "--abbrev-ref", "HEAD"]) or "detached"
        head_commit = run_git(root_path, ["rev-parse", "HEAD"]) or "unborn"
    else:
        root_path = resolved_target
        is_git_repo = False
        git_dir = None
        hooks_dir = None
        branch = "nogit"
        head_commit = "none"

    slug = sanitize_slug(root_path.name)
    short_hash = hashlib.sha1(str(root_path).encode("utf-8")).hexdigest()[:8]
    repo_id = f"{slug}_{short_hash}"
    fingerprint = compute_tree_fingerprint(root_path, is_git_repo, head_commit)

    return RepositoryIdentity(
        root_path=root_path,
        slug=slug,
        repo_id=repo_id,
        is_git_repo=is_git_repo,
        git_dir=git_dir,
        hooks_dir=hooks_dir,
        branch=branch,
        head_commit=head_commit,
        tree_fingerprint=fingerprint,
    )


def build_brain_paths(repo: RepositoryIdentity, artifact_directory_path: str = "") -> BrainPaths:
    brain_root = resolve_brain_root(artifact_directory_path)
    repo_dir = brain_root / "repos" / repo.repo_id
    workspace_dir = repo_dir / "workspace"
    brain_root.mkdir(parents=True, exist_ok=True)
    repo_dir.mkdir(parents=True, exist_ok=True)
    workspace_dir.mkdir(parents=True, exist_ok=True)

    return BrainPaths(
        brain_root=brain_root,
        library_db_path=brain_root / "library.db",
        repo_dir=repo_dir,
        cpg_path=repo_dir / "cpg.bin",
        meta_path=repo_dir / "meta.json",
        topology_path=repo_dir / "topology.md",
        workspace_dir=workspace_dir,
        lock_path=repo_dir / "rebuild.lock",
        rebuild_log_path=repo_dir / "rebuild.log",
    )


@contextmanager
def repo_lock(brain_paths: BrainPaths) -> Iterator[None]:
    brain_paths.repo_dir.mkdir(parents=True, exist_ok=True)
    lock_file = brain_paths.lock_path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        lock_file.close()


def read_cpg_metadata(meta_path: Path) -> CpgMetadata | None:
    if not meta_path.is_file():
        return None
    raw_data = json.loads(meta_path.read_text(encoding="utf-8"))
    return parse_cpg_metadata(raw_data)


def is_cpg_fresh(repo: RepositoryIdentity, brain_paths: BrainPaths) -> bool:
    if not brain_paths.cpg_path.is_file():
        return False
    metadata = read_cpg_metadata(brain_paths.meta_path)
    if metadata is None:
        return False
    return metadata.tree_fingerprint == repo.tree_fingerprint


def detect_primary_language(root_path: Path) -> str:
    counts: Counter[str] = Counter()
    for current_dir, dir_names, file_names in os.walk(root_path):
        dir_names[:] = [name for name in dir_names if name not in IGNORED_DIR_NAMES]
        if Path(current_dir).name == "joern-cpg":
            continue
        for file_name in file_names:
            suffix = Path(file_name).suffix.lower()
            if suffix in LANGUAGE_EXTENSION_COUNTS:
                counts[LANGUAGE_EXTENSION_COUNTS[suffix]] += 1

    if not counts:
        return "auto"
    return counts.most_common(1)[0][0]


def read_joern_version(joern_bin: str) -> str:
    result = run_subprocess([joern_bin, "--version"], cwd=PLUGIN_ROOT, timeout_sec=20)
    output = (result.stdout or result.stderr).strip().splitlines()
    return output[-1].strip() if output else "unknown"


def render_cpg(repo: RepositoryIdentity, brain_paths: BrainPaths) -> CpgMetadata:
    joern_parse_bin = find_joern_binary("joern-parse")
    joern_bin = find_joern_binary("joern")
    language = detect_primary_language(repo.root_path)

    temp_cpg_path = brain_paths.repo_dir / "cpg.bin.tmp"
    if temp_cpg_path.exists():
        temp_cpg_path.unlink()

    command = [joern_parse_bin, str(repo.root_path), "-o", str(temp_cpg_path)]
    if language != "auto":
        command.extend(["--language", language])

    started_ns = time.monotonic_ns()
    result = run_subprocess(command, cwd=brain_paths.workspace_dir, timeout_sec=300)
    duration_ms = int((time.monotonic_ns() - started_ns) / 1_000_000)

    if result.returncode != 0 or not temp_cpg_path.is_file():
        raw_output = result.stderr if result.stderr.strip() else result.stdout
        raise RuntimeError(raw_output)

    temp_cpg_path.replace(brain_paths.cpg_path)
    for child in brain_paths.workspace_dir.iterdir():
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)

    metadata = CpgMetadata(
        repo_root=str(repo.root_path),
        repo_id=repo.repo_id,
        branch=repo.branch,
        head_commit=repo.head_commit,
        tree_fingerprint=repo.tree_fingerprint,
        language=language,
        rendered_at=datetime.now(timezone.utc).isoformat(),
        joern_version=read_joern_version(joern_bin),
        render_duration_ms=duration_ms,
    )
    brain_paths.meta_path.write_text(
        json.dumps(asdict(metadata), indent=2) + "\n",
        encoding="utf-8",
    )
    return metadata


def ensure_fresh_cpg(
    repo: RepositoryIdentity,
    brain_paths: BrainPaths,
    force_rebuild: bool = False,
) -> tuple[CpgMetadata, bool]:
    with repo_lock(brain_paths):
        if not force_rebuild and is_cpg_fresh(repo, brain_paths):
            existing = read_cpg_metadata(brain_paths.meta_path)
            if existing is not None:
                if existing.branch != repo.branch:
                    updated = CpgMetadata(
                        repo_root=existing.repo_root,
                        repo_id=existing.repo_id,
                        branch=repo.branch,
                        head_commit=existing.head_commit,
                        tree_fingerprint=existing.tree_fingerprint,
                        language=existing.language,
                        rendered_at=existing.rendered_at,
                        joern_version=existing.joern_version,
                        render_duration_ms=existing.render_duration_ms,
                    )
                    brain_paths.meta_path.write_text(
                        json.dumps(asdict(updated), indent=2) + "\n",
                        encoding="utf-8",
                    )
                    return updated, False
                return existing, False
        metadata = render_cpg(repo, brain_paths)
        return metadata, True


def strip_joern_banner(raw_stdout: str) -> str:
    filtered_lines: list[str] = []
    skip_prefixes = (
        "executing ",
        "Creating project ",
        "Creating working copy ",
        "Loading base CPG from:",
        "Overlay ",
        "The graph has been modified.",
        "closing/saving project ",
        "Using existing project ",
    )
    for line in raw_stdout.splitlines():
        if line.startswith(skip_prefixes):
            continue
        filtered_lines.append(line)
    return "\n".join(filtered_lines).strip()


def run_joern_script_file(
    script_path: Path,
    brain_paths: BrainPaths,
    language: str,
    timeout_sec: int = 90,
) -> QueryExecutionResult:
    joern_bin = find_joern_binary("joern")
    brain_paths.workspace_dir.mkdir(parents=True, exist_ok=True)
    started_ns = time.monotonic_ns()
    result = run_subprocess(
        [
            joern_bin,
            "--nocolors",
            "--script",
            str(script_path),
            str(brain_paths.cpg_path),
        ],
        cwd=brain_paths.workspace_dir,
        timeout_sec=timeout_sec,
    )
    duration_ms = int((time.monotonic_ns() - started_ns) / 1_000_000)

    return QueryExecutionResult(
        success=result.returncode == 0,
        stdout=strip_joern_banner(result.stdout),
        stderr=result.stderr.strip(),
        duration_ms=duration_ms,
        cpg_path=str(brain_paths.cpg_path),
        language=language,
    )


def install_missing_git_hooks(repo: RepositoryIdentity) -> list[str]:
    if not repo.is_git_repo or repo.hooks_dir is None:
        return []

    repo.hooks_dir.mkdir(parents=True, exist_ok=True)
    plugin_hook_runner = (PLUGIN_ROOT / "bin" / "git_hook.sh").resolve()
    installed: list[str] = []

    for hook_name in GIT_HOOK_NAMES:
        hook_path = repo.hooks_dir / hook_name
        if hook_path.exists():
            continue
        script_body = f"""#!/usr/bin/env bash
# Installed by joern-cpg plugin for automatic CPG sync on {hook_name}
set -euo pipefail
exec "{plugin_hook_runner}" "{hook_name}" "$(git rev-parse --show-toplevel)"
"""
        hook_path.write_text(script_body, encoding="utf-8")
        hook_path.chmod(0o755)
        installed.append(hook_name)

    return installed
