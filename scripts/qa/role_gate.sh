#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ROLE="${1:-}"

if [[ -z "$ROLE" ]]; then
  echo "usage: bash scripts/qa/role_gate.sh <role>" >&2
  exit 2
fi

cd "$ROOT"

./teamctl doctor >/dev/null
python3 -m compileall .team/harness/src >/dev/null

run_optional_gate() {
  local gate_path="$1"
  if [[ ! -x "$gate_path" ]]; then
    return 2
  fi
  bash "$gate_path"
}

case "$ROLE" in
  harness)
    PYTHONPATH=.team/harness/src python3 -m unittest discover -s .team/harness/tests -p 'test_*.py'
    ;;
  viewer)
    test -f .team/viewer-web/activity_viewer.html
    if run_optional_gate "scripts/qa/viewer_gate.sh"; then
      :
    else
      status=$?
      if [[ $status -ne 2 ]]; then
        exit $status
      fi
    fi
    ;;
  gameplay)
    if run_optional_gate "scripts/qa/gameplay_gate.sh"; then
      :
    else
      status=$?
      if [[ $status -ne 2 ]]; then
        exit $status
      fi
      echo "gameplay gate: no gameplay-specific acceptance script yet; bootstrap baseline only" >&2
    fi
    ;;
  qa)
    bash scripts/qa/qa_gate.sh
    ;;
  reviewer)
    ./teamctl doctor >/dev/null
    ;;
  *)
    echo "unknown role: $ROLE" >&2
    exit 2
    ;;
esac
