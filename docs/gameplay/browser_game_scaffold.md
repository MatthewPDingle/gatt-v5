# Browser Game Scaffold

`TASK-0013` establishes the first runnable browser game shell in `gatt-v5`. It stays intentionally lightweight: plain HTML, CSS, and ES modules served directly from the repo, with the QA smoke contract wired in from day one. Later gameplay tasks now build on that shell to complete the first local objective loop.

## Folder Layout

- `gameplay/index.html`: browser entrypoint for the validation game
- `gameplay/src/main.js`: shell state, deterministic QA hooks, and board rendering
- `gameplay/src/game/legacy-atlas.js`: recovered atlas regions for terrain, units, and flags
- `gameplay/src/game/scaffold-data.js`: fixed slice-zero board data and spawn metadata
- `gameplay/src/game/legacy-assets.js`: imported asset URLs and shell preload helpers
- `assets/legacy/`: imported runtime art and map binaries

## Runtime Contract

- `#game-canvas` is the stable board selector.
- `[data-game-start]`, `[data-end-turn]`, `[data-turn-continue]`, and `[data-reset-match]` already exist in the scaffold.
- `window.render_game_to_text()` returns the current shell state as JSON.
- `window.advanceTime(ms)` re-renders deterministically for smoke tests.

## Local Run

Serve the repo root and open the gameplay entrypoint:

```bash
python3 -m http.server 4173
```

Then load `http://127.0.0.1:4173/gameplay/index.html`.

The repo now supports both the historical board-render gate and the final capture-reset gate:

```bash
python3 scripts/qa/gameplay_gate.py --profile gameplay_board_render
python3 scripts/qa/gameplay_gate.py --profile gameplay_capture_reset
```

## Legacy Asset Import

The runtime paths are intentionally stable even before later tasks parse the legacy map payloads:

- `assets/legacy/ui/title-banner.png`
- `assets/legacy/ui/title.png`
- `assets/legacy/art/capture-alpha.png`
- `assets/legacy/maps/woodrds1.map`
- `assets/legacy/maps/merced2.map`
- `assets/legacy/maps/hw2.map`

Rebuild those imports from `/home/therealpananon/capture-the-flag` with:

```bash
python3 scripts/gameplay/import_legacy_assets.py
```

Use `--dry-run` if you only want to verify the copy plan.

## Assumptions

- The shell uses direct browser-safe PNGs and raw `.map` payload copies. Representative terrain, unit, and flag regions are sliced from `capture-alpha.png` using the recovered upstream atlas layout, while exact per-raw-code map parsing remains deferred.
- The scaffold has now grown into the first complete local slice: movement, terrain costs, hot-seat handoff, flag capture, and replay reset are implemented on top of the original shell.
- If imported legacy art is missing, the shell still boots and reports the missing asset paths through the QA state payload so the operator can rerun the importer.
