#!/usr/bin/env bash
set -euo pipefail

HOOK_NAME="${1:-git-hook}"
REPO_ROOT="${2:-$(git rev-parse --show-toplevel)}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

export PATH="$HOME/.local/bin:$PATH"

exec python3 "$SCRIPT_DIR/cpg_sync.py" --repo "$REPO_ROOT"
