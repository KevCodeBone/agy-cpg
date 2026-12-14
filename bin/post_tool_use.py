from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (
    build_brain_paths,
    choose_target_directory,
    inspect_repository,
    is_cpg_fresh,
    PLUGIN_ROOT,
)
from models import HookInput, parse_hook_input


def maybe_trigger_background_sync(hook_input: HookInput) -> None:
    target_dir = choose_target_directory(hook_input)
    if not target_dir.exists():
        return

    repo = inspect_repository(target_dir)
    brain_paths = build_brain_paths(repo, hook_input.artifact_directory_path)
    if is_cpg_fresh(repo, brain_paths):
        return

    sync_script = PLUGIN_ROOT / "bin" / "cpg_sync.py"
    command = [
        sys.executable,
        str(sync_script),
        "--repo",
        str(repo.root_path),
        "--install-hooks",
    ]
    if hook_input.artifact_directory_path:
        command.extend(["--artifact-dir", hook_input.artifact_directory_path])

    log_handle = brain_paths.rebuild_log_path.open("a", encoding="utf-8")
    try:
        subprocess.Popen(
            command,
            cwd=str(brain_paths.workspace_dir),
            env=dict(os.environ),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=log_handle,
            start_new_session=True,
        )
    finally:
        log_handle.close()


def main() -> int:
    raw_stdin = sys.stdin.read().strip()
    if raw_stdin:
        hook_input = parse_hook_input(json.loads(raw_stdin))
        maybe_trigger_background_sync(hook_input)

    print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
