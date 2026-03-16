# Gameplay Smoke Contract

`scripts/qa/gameplay_gate.sh` is now task-aware. It still enforces real gameplay checks, but it chooses the right acceptance path for the current gameplay milestone instead of forcing every task through the final playable smoke.

## Required files

- Real gameplay gate: `scripts/qa/gameplay_gate.sh`
- Task-aware gameplay gate selector: `scripts/qa/gameplay_gate.py`
- Shell smoke runner: `scripts/qa/gameplay_smoke.sh`
- Node smoke runner: `scripts/qa/gameplay_smoke.spec.cjs`
- Profile contract: `docs/qa/gameplay_verification_profiles.md`

## Verification modes

- `gameplay_spec`: validates the slice/rules spec without requiring a runnable browser game.
- `gameplay_scaffold`: expects `scripts/qa/gameplay_smoke.bootstrap.config.json`.
- `gameplay_board_render`: expects `scripts/qa/gameplay_smoke.board_render.config.json`.
- `gameplay_turn_loop`: expects `scripts/qa/gameplay_smoke.turn_loop.config.json`.
- `gameplay_capture_reset`: expects the final `scripts/qa/gameplay_smoke.config.json`.

The harness passes the active profile through `GATT_TASK_VERIFICATION_PROFILE`. For manual runs, you can also set `GAMEPLAY_VERIFICATION_PROFILE` or pass `--profile` to `scripts/qa/gameplay_gate.py`.

## What smoke-based gameplay work must provide

The final local-playable slice uses `scripts/qa/gameplay_smoke.config.json`, or you can point `GAMEPLAY_SMOKE_CONFIG` at another repo-relative config file.

The game under test must provide:

- A visible ready selector, usually the main canvas.
- `window.render_game_to_text()`, returning either a JSON string or an object with concise current game state.
- `window.advanceTime(ms)`, so the smoke test can step the game deterministically.
- A smoke path that proves gameplay changes, not just page load. The config should define start/input actions and assertions for the before/after state.

The checked-in final config drives a blue capture route, reaches the victory overlay, and clicks `Play Again` to verify the round reset loop.

## Supported app sources

The config supports three launch modes:

- `static`: serve a folder directly from the repo.
- `command`: launch a dev/build server command and wait for its URL.
- `url`: hit an already running local URL.

## Config shape

```json
{
  "app": {
    "type": "command",
    "command": "npm run dev -- --host 127.0.0.1 --port 4173",
    "cwd": ".",
    "url": "http://127.0.0.1:4173/"
  },
  "ready": {
    "selector": "#game-canvas",
    "timeoutMs": 15000
  },
  "start": {
    "selector": "[data-smoke-start]",
    "advanceTimeMs": 16
  },
  "inputs": [
    { "type": "press", "key": "ArrowRight" },
    { "type": "advanceTime", "ms": 16 }
  ],
  "assertions": {
    "before": [
      { "path": "mode", "equals": "menu" }
    ],
    "after": [
      { "path": "mode", "equals": "playing" }
    ],
    "changePaths": ["mode", "units.0.x"]
  }
}
```

## Local verification

Use the fixture to verify the smoke runner itself:

```bash
GAMEPLAY_SMOKE_CONFIG=scripts/qa/fixtures/gameplay-smoke/config.json \
  bash scripts/qa/gameplay_smoke.sh
```

Run the profile-aware gameplay gate directly when you want to verify a specific milestone:

```bash
python3 scripts/qa/gameplay_gate.py --profile gameplay_spec
python3 scripts/qa/gameplay_gate.py --profile gameplay_board_render
python3 scripts/qa/gameplay_gate.py --profile gameplay_turn_loop
python3 scripts/qa/gameplay_gate.py --profile gameplay_capture_reset
```

The smoke-based profiles should fail until the repo contains the matching config file and the real browser game satisfies it.

## Runtime notes

- The shell runner bootstraps Playwright through `npx`, then runs the Node smoke script with the cached Playwright module on `NODE_PATH`.
- Successful runs write artifacts under `output/playwright/gameplay-smoke/<timestamp>/`.
