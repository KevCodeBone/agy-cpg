from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (
    build_brain_paths,
    choose_target_directory,
    ensure_fresh_cpg,
    inspect_repository,
    install_missing_git_hooks,
    PLUGIN_ROOT,
    run_joern_script_file,
)
from models import HookInput, parse_hook_input
from topology_budget import parse_topology_shards, render_budgeted_topology


def generate_session_preamble(hook_input: HookInput) -> str:
    target_dir = choose_target_directory(hook_input)
    if not target_dir.exists():
        return ""

    repo = inspect_repository(target_dir)
    brain_paths = build_brain_paths(repo, hook_input.artifact_directory_path)
    installed_hooks = install_missing_git_hooks(repo)

    metadata, _ = ensure_fresh_cpg(repo, brain_paths, force_rebuild=False)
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

    if installed_hooks:
        hooks_note = ", ".join(installed_hooks)
        rendered = f"{rendered}\n\n_Installed missing git hooks: {hooks_note}._"

    brain_paths.topology_path.write_text(rendered, encoding="utf-8")
    return rendered


def main() -> int:
    raw_stdin = sys.stdin.read().strip()
    if not raw_stdin:
        print("{}")
        return 0

    raw_payload = json.loads(raw_stdin)
    hook_input = parse_hook_input(raw_payload)
    preamble = generate_session_preamble(hook_input)

    if not preamble:
        print("{}")
        return 0

    response = {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": preamble,
                }
            }
        ]
    }
    print(json.dumps(response))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
