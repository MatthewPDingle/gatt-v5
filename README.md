# GATT v5

`gatt-v5` is a combined repo with three layers:

- reusable `gatt-harness` runtime copied into `.team/harness`
- the Activity Viewer served from `.team/viewer-web/`
- a scoped validation product that exercises both platform pieces

## Bootstrap Model

- Bootstrap installs only the reusable harness/viewer scaffolding and neutral planning files.
- Onboarding then scopes the validation product separately.
- Runtime stays stopped until the operator explicitly approves `./teamctl start`.

## Confirmed v5 Scope

- Improve the reusable harness with better autonomy, on-demand worker lifecycle, operator feedback handling, and token-efficient execution.
- Improve the Activity Viewer as the operator-facing live dashboard.
- Build a fresh browser-playable capture game that uses assets extracted from `/home/therealpananon/capture-the-flag`.
- Keep v5 focused: no AI models, no arena, no Elo ladder.

## On-Demand Worker Contract

- Idle on-demand lanes stay parked until the coordinator assigns runnable work to that role.
- Only role-assigned `todo` and `in_progress` tasks count as executable work for spawning a worker.
- Operator-injected tasks, including `./teamctl task feedback` follow-ups, route that injected task to an idle lane immediately unless `--queue-only` is set or the role already has active assigned work.
- Lanes park again once the assigned task becomes non-executable (`review`, `blocked`, `done`, `canceled`, or no assigned task).
- Regression coverage for this contract lives in `.team/harness/tests/test_on_demand_runtime.py` and runs from the harness gate.

## Planning Files

- `.team/planning/request.md`
- `.team/planning/project-plan.md`
- `.team/planning/tasks.json`

## Gameplay References

- `docs/gameplay/v5-game-slice-spec.md`
- `docs/gameplay/browser_game_scaffold.md`
- `docs/gameplay/capture-the-flag-asset-inventory.md`
- `docs/gameplay/capture-the-flag-asset-manifest.json`
- `scripts/gameplay/catalog_capture_the_flag_assets.py`
- `scripts/gameplay/import_legacy_assets.py`

## QA References

- `docs/qa/gameplay_smoke_contract.md`
- `docs/qa/gameplay_verification_profiles.md`
- `docs/qa/v5_acceptance_checklist.md`
- `scripts/qa/qa_gate.sh`
