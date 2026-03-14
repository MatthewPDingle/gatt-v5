# Gameplay Verification Profiles

`gatt-v5` now uses task-aware gameplay verification. The gameplay role still runs through `bash scripts/qa/gameplay_gate.sh`, but the gate selects the correct acceptance path from `GATT_TASK_VERIFICATION_PROFILE` when the harness launches the task cycle.

## Why this exists

- The gameplay lane works through granular milestones.
- A spec task should not fail because the full playable smoke config does not exist yet.
- A scaffold task should prove app bootstrap, not final flag capture.
- The final playable task should still prove the full end-to-end smoke path.

## Profiles

| Profile | Intended task slice | Expected artifact |
| --- | --- | --- |
| `gameplay_spec` | Rules and slice-definition tasks | `docs/gameplay/v5-game-slice-spec.md` passes structural validation |
| `gameplay_scaffold` | App/bootstrap tasks | `scripts/qa/gameplay_smoke.bootstrap.config.json` exists and passes the smoke runner |
| `gameplay_board_render` | First playable board render | `scripts/qa/gameplay_smoke.board_render.config.json` exists and passes the smoke runner |
| `gameplay_turn_loop` | Turn and handoff loop tasks | `scripts/qa/gameplay_smoke.turn_loop.config.json` exists and passes the smoke runner |
| `gameplay_capture_reset` | Final flag-capture and reset loop | `scripts/qa/gameplay_smoke.config.json` exists and passes the smoke runner |

`role_default` is treated as `gameplay_capture_reset`.

## Local verification

Run the gameplay gate directly for a specific milestone:

```bash
python3 scripts/qa/gameplay_gate.py --profile gameplay_spec
python3 scripts/qa/gameplay_gate.py --profile gameplay_scaffold
python3 scripts/qa/gameplay_gate.py --profile gameplay_board_render
python3 scripts/qa/gameplay_gate.py --profile gameplay_turn_loop
python3 scripts/qa/gameplay_gate.py --profile gameplay_capture_reset
```

The smoke-based profiles intentionally fail until the matching config file is checked in and the real game satisfies it.

## Task authoring guidance

- Set the verification profile when creating or refining gameplay tasks.
- In the harness CLI, use `--verification-profile <profile>` on `task create`, `task inject`, or `task feedback`.
- For an existing task, update it with `./teamctl task set-verification <task-id> --profile <profile>`.
