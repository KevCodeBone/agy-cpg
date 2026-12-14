from __future__ import annotations

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (
    build_brain_paths,
    ensure_fresh_cpg,
    inspect_repository,
    install_missing_git_hooks,
    PLUGIN_ROOT,
    run_joern_script_file,
)
from topology_budget import parse_topology_shards, render_budgeted_topology


def parse_cli_arguments(argv: list[str]) -> tuple[Path, str, bool, bool]:
    parser = argparse.ArgumentParser(description="Synchronize Joern CPG and topology cache.")
    parser.add_argument("--repo", required=True, help="Repository or workspace directory path.")
    parser.add_argument("--artifact-dir", default="", help="Optional Antigravity artifact dir.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force CPG re-render even when fingerprint matches.",
    )
    parser.add_argument(
        "--install-hooks",
        action="store_true",
        help="Install missing git hooks before syncing.",
    )
    parsed = parser.parse_args(argv)
    return (
        Path(parsed.repo).expanduser().resolve(),
        str(parsed.artifact_dir),
        bool(parsed.force),
        bool(parsed.install_hooks),
    )


def sync_repository_cpg_and_topology(
    target_dir: Path,
    artifact_dir: str = "",
    force_rebuild: bool = False,
    install_hooks: bool = False,
) -> tuple[Path, bool]:
    repo = inspect_repository(target_dir)
    brain_paths = build_brain_paths(repo, artifact_dir)

    if install_hooks:
        install_missing_git_hooks(repo)

    metadata, rebuilt = ensure_fresh_cpg(repo, brain_paths, force_rebuild=force_rebuild)
    topology_script = PLUGIN_ROOT / "scripts" / "topology.sc"
    exec_result = run_joern_script_file(
        script_path=topology_script,
        brain_paths=brain_paths,
        language=metadata.language,
        timeout_sec=90,
    )
    if not exec_result.success:
        raise RuntimeError(exec_result.stderr or exec_result.stdout)

    shards = parse_topology_shards(exec_result.stdout)
    rendered = render_budgeted_topology(
        shards=shards,
        repo_root=str(repo.root_path),
        branch=repo.branch,
        head_commit=repo.head_commit,
        language=metadata.language,
        cpg_path=str(brain_paths.cpg_path),
    )
    brain_paths.topology_path.write_text(rendered, encoding="utf-8")
    return brain_paths.cpg_path, rebuilt


def main(argv: list[str] | None = None) -> int:
    repo_dir, artifact_dir, force, install_hooks = parse_cli_arguments(
        sys.argv[1:] if argv is None else argv
    )
    sync_repository_cpg_and_topology(
        target_dir=repo_dir,
        artifact_dir=artifact_dir,
        force_rebuild=force,
        install_hooks=install_hooks,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
