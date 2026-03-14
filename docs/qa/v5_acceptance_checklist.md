# v5 Acceptance Checklist

`scripts/qa/qa_gate.sh` is the cross-project QA gate for the current v5 repo. It is meant to keep harness, viewer, and gameplay work aligned while the validation game is still landing.

The gate enforces the touchpoints below:

## Bootstrap and harness contract

- `README.md` must keep the combined-repo bootstrap model explicit: reusable harness/viewer scaffolding first, scoped validation product second, and runtime stopped until explicit operator approval.
- `team.config.yaml` must keep `startup.worker_lifecycle` set to `on_demand`.
- `team.config.yaml` must keep `worker_execution.mode` set to `codex_then_test_gate`.
- `team.config.yaml` must define the `harness`, `viewer`, `gameplay`, and `qa` roles.
- `./teamctl doctor` must pass.
- `.team/harness/src` must compile with `python3 -m compileall`.
- `.team/harness/tests/test_on_demand_runtime.py` must pass through `python3 -m unittest discover -s .team/harness/tests -p 'test_*.py'`.

## Viewer touchpoints

- `.team/viewer-web/activity_viewer.html` must expose a live lane health table.
- `.team/viewer-web/activity_viewer.html` must expose an attention-lanes table.
- `.team/viewer-web/activity_viewer.html` must expose a blocked-work table.
- `.team/viewer-web/activity_viewer.html` must expose an operator-activity feed.
- `.team/viewer-web/activity_viewer.html` must expose a recent-activity feed.
- `.team/viewer-web/activity_viewer.html` must expose a role-task progress table.
- The viewer must still load the live activity files `/.team/logs/activity_snapshot.json`, `/.team/logs/activity_summary.md`, and `/.team/logs/activity_events.csv`.
- The viewer copy must still describe parked on-demand lanes as healthy idle lanes so the operator can distinguish parked workers from broken workers.

## Gameplay touchpoints

- `docs/gameplay/capture-the-flag-asset-inventory.md` must keep the recommended import subset and the rebuild command for `/home/therealpananon/capture-the-flag`.
- `docs/gameplay/capture-the-flag-asset-manifest.json` must preserve the current six recommended imports and 100% shareware raw-code coverage across the selected three-map subset.
- Regenerating the manifest with `python3 scripts/gameplay/catalog_capture_the_flag_assets.py --legacy-root /home/therealpananon/capture-the-flag --output <tempfile>` must reproduce the checked-in manifest exactly.
- `docs/qa/gameplay_smoke_contract.md` must keep the `window.render_game_to_text()` contract.
- `docs/qa/gameplay_smoke_contract.md` must keep the `window.advanceTime(ms)` contract.
- `docs/qa/gameplay_verification_profiles.md` must keep the milestone profile map for `gameplay_spec`, `gameplay_scaffold`, `gameplay_board_render`, `gameplay_turn_loop`, and `gameplay_capture_reset`.
- `docs/qa/gameplay_smoke_contract.md` must keep the real gameplay config path `scripts/qa/gameplay_smoke.config.json`.
- `docs/qa/gameplay_smoke_contract.md` must keep the shipped smoke-runner self-check using `GAMEPLAY_SMOKE_CONFIG=scripts/qa/fixtures/gameplay-smoke/config.json`.
- The gameplay smoke fixture must pass through `GAMEPLAY_SMOKE_CONFIG=scripts/qa/fixtures/gameplay-smoke/config.json bash scripts/qa/gameplay_smoke.sh`.

## Current assumption

- The default gameplay gate remains intentionally strict and maps `role_default` to the final `gameplay_capture_reset` smoke path.
- Earlier gameplay milestones should set explicit verification profiles instead of pretending every task already targets the final playable slice.
- Because the playable v5 slice is still in progress, the cross-project QA gate validates the gameplay smoke runner with the shipped fixture instead of pretending the real game already exists.

## Entry points

- Direct gate: `bash scripts/qa/qa_gate.sh`
- Role gate: `bash scripts/qa/role_gate.sh qa`
