#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="${1:-.}"

export PYTHONPATH="${ROOT}/.team/harness/src${PYTHONPATH:+:${PYTHONPATH}}"

python3 - "$ROOT" "$TARGET" <<'PY'
from __future__ import annotations

import sys
from pathlib import Path

from agent_team_harness.bootstrap_installer import install_bootstrap

repo_root = Path(sys.argv[1]).resolve()
target_root = Path(sys.argv[2]).expanduser().resolve()

try:
    result = install_bootstrap(repo_root, target_root)
except Exception as exc:
    print(f"ERROR: {exc}", file=sys.stderr)
    raise SystemExit(1) from exc

print(f"Bootstrapped neutral harness into {target_root}")
print(f"Copied {len(result['copied'])} allowlisted harness file(s).")
for path in result["generated"]:
    print(f"Generated {path}")
if (target_root / ".git").exists():
    print("Initialized git repository with an initial bootstrap commit.")
PY
