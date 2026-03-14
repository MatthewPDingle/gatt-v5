Original prompt: You are a Codex worker running inside an autonomous multi-agent harness. Role: qa. Task ID: TASK-0017. Task Title: Replace the provisional gameplay gate. Task Description: Create a real gameplay smoke script for the browser game and wire it into scripts/qa/gameplay_gate.sh so gameplay tasks stop relying on the bootstrap baseline.

2026-03-14
- Confirmed the repo still contains bootstrap harness files only; there is no gameplay app checked in yet.
- Decided to replace the bootstrap fallback with a real Playwright-based smoke gate that enforces a browser-game contract and fails clearly until gameplay work provides a smoke config.
- Planned deliverables: `scripts/qa/gameplay_gate.sh`, a reusable smoke runner, a local fixture for validating the runner itself, and a short contract document for gameplay workers.
- Converted the smoke implementation from a Playwright Test spec into a standalone Node + Playwright script so it can run in this bare repo via `npx` without adding a project-local package manager setup.
- Added `scripts/qa/gameplay_smoke.sh` as the explicit shell entrypoint for the smoke and rewired `scripts/qa/gameplay_gate.sh` to call it instead of the legacy asset-manifest baseline.
- Kept the default gate intentionally hard-failing because the repo still has no real browser-game smoke config; this prevents gameplay tasks from passing on bootstrap-only checks.
- Fixed `scripts/qa/role_gate.sh` so optional gate failures propagate instead of being swallowed; gameplay role checks now fail when the smoke gate fails, which closes the bootstrap-pass loophole this task was targeting.

2026-03-14
- Gameplay TASK-0013 started from a repo state with docs/specs and QA smoke tooling, but no browser app shell or imported runtime assets checked in.
- Added a dependency-light browser app scaffold under `gameplay/` with a fixed 20x12 board shell, HUD, title/handoff overlays, and the required smoke selectors plus `window.render_game_to_text()` / `window.advanceTime(ms)`.
- Added `scripts/gameplay/import_legacy_assets.py` so the six recommended legacy assets can be copied reproducibly from `/home/therealpananon/capture-the-flag` into stable `assets/legacy/` runtime paths.
- Planned smoke contract for this task: `scripts/qa/gameplay_smoke.bootstrap.config.json` should prove the imported shell assets load and that the app transitions from `title` to `turn`.
- Assumption for later gameplay tasks: map parsing and sprite extraction are deferred, but the runtime paths and state shape are now stable enough to build movement/capture logic without another shell rewrite.
- Smoke validation found and fixed one real UI regression: the hidden handoff overlay was still intercepting clicks because the overlay CSS overrode the native `hidden` display behavior.
- Verified the scaffold with `python3 scripts/qa/gameplay_gate.py --profile gameplay_scaffold`, `GATT_TASK_VERIFICATION_PROFILE=gameplay_scaffold bash scripts/qa/role_gate.sh gameplay`, and an extra Playwright client pass against `http://127.0.0.1:4175/gameplay/index.html`.

2026-03-14
- Gameplay TASK-0014 upgrades the fixed playfield from vector-only placeholder art to the first imported legacy board scene.
- Added `gameplay/src/game/legacy-atlas.js` with the recovered terrain/unit/flag sprite regions from the upstream Godot port so the browser canvas can draw directly from `assets/legacy/art/capture-alpha.png`.
- Assumption for this slice: representative atlas slots are used per simplified terrain class (`.`, `~`, `#`, `X`) until a later task parses exact legacy raw codes from `WOODRDS1.MAP`.
- Added `scripts/qa/gameplay_smoke.board_render.config.json` so `gameplay_board_render` proves the atlas-backed scene is live and a board unit can be selected after start.
- Remaining deferred work is still movement, pathing, capture resolution, and victory/reset overlays; this task only changes the visual board scene and targeted smoke coverage.
- Verified the board render with `node --check gameplay/src/main.js`, `node --check gameplay/src/game/legacy-atlas.js`, `python3 scripts/qa/gameplay_gate.py --profile gameplay_board_render`, and `GATT_TASK_VERIFICATION_PROFILE=gameplay_board_render bash scripts/qa/role_gate.sh gameplay`.
- Visual smoke artifacts for this task are under `output/web-game/task-0014/` and `output/playwright/gameplay-smoke/2026-03-14T07-03-12-798Z/`.

2026-03-14
- Gameplay TASK-0015 implements the first playable turn loop on the live atlas board: selectable active-side scouts, orthogonal movement with terrain costs, hot-seat handoff, and a basic victory overlay when a unit reaches the enemy flag.
- Added richer deterministic state output in `window.render_game_to_text()` so QA can assert selected-unit legal moves, remaining move points, current feedback copy, and whether the selected unit can reach the enemy flag this turn.
- Assumption for this slice: `Space` also cycles selectable scouts and `B` also opens the end-turn handoff so the shared Playwright web-game client can exercise the loop without patching the external client script.
- Added `scripts/qa/gameplay_smoke.turn_loop.config.json` to prove both sides can move during the same smoke path and updated `docs/qa/gameplay_smoke_contract.md` to document the new profile in the local verification examples.
- Verified the turn loop with `node --check gameplay/src/main.js`, `python3 scripts/qa/gameplay_gate.py --profile gameplay_turn_loop`, and the shared web-game client against `http://127.0.0.1:4185/gameplay/index.html`.
- `bash scripts/qa/role_gate.sh gameplay` still stops before gameplay checks because `./teamctl doctor` fails its `git_worktree_ready` check in this workspace (`fatal: not a git repository`), so the targeted gameplay profile is green but the outer harness wrapper remains blocked on repo bootstrap state.
- Visual artifacts for this task are under `output/playwright/gameplay-smoke/2026-03-14T07-16-56-346Z/` and `output/web-game/task-0015/`.
