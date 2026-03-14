#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

DEFAULT_CONFIG="scripts/qa/gameplay_smoke.config.json"
CONFIG_PATH="${GAMEPLAY_SMOKE_CONFIG:-$DEFAULT_CONFIG}"
PLAYWRIGHT_CACHE_ROOT="${PLAYWRIGHT_CACHE_ROOT:-$HOME/.npm/_npx}"

if ! command -v npx >/dev/null 2>&1; then
  echo "gameplay smoke: npx is required to run the Playwright smoke gate" >&2
  exit 1
fi

if [[ ! -f "$CONFIG_PATH" ]]; then
  echo "gameplay smoke: missing smoke config: $CONFIG_PATH" >&2
  if [[ -n "${GAMEPLAY_SMOKE_CONFIG:-}" ]]; then
    echo "gameplay smoke: GAMEPLAY_SMOKE_CONFIG must point at an existing repo-relative or absolute JSON file" >&2
  else
    echo "gameplay smoke: add scripts/qa/gameplay_smoke.config.json for the real browser game or set GAMEPLAY_SMOKE_CONFIG" >&2
  fi
  echo "gameplay smoke: self-check the runner with GAMEPLAY_SMOKE_CONFIG=scripts/qa/fixtures/gameplay-smoke/config.json bash scripts/qa/gameplay_smoke.sh" >&2
  exit 1
fi

npx --yes playwright --version >/dev/null

NODE_MODULES_PATH="$(
  find "$PLAYWRIGHT_CACHE_ROOT" -maxdepth 3 -path '*/node_modules/playwright' -type d -printf '%T@ %h\n' \
    | sort -nr \
    | head -n 1 \
    | cut -d' ' -f2-
)"

if [[ -z "$NODE_MODULES_PATH" ]]; then
  echo "gameplay smoke: unable to locate a cached Playwright module under $PLAYWRIGHT_CACHE_ROOT" >&2
  exit 1
fi

export NODE_PATH="$NODE_MODULES_PATH${NODE_PATH:+:$NODE_PATH}"

exec node scripts/qa/gameplay_smoke.spec.cjs "$@"
