# Activity Viewer Notes

The web Activity Viewer reads generated files under `.team/logs/` and renders:

- overview cards for project health, attention lanes, blocked work, and operator activity (`activity_snapshot.json`)
- Timeline lanes (`activity_events.csv`)
- Live lane health table (`activity_snapshot.json`)
- Attention-lane panel (`activity_snapshot.json`)
- Blocked-work panel (`activity_snapshot.json`)
- Operator-activity feed (`activity_snapshot.json`)
- Queue health table (`activity_snapshot.json` open tasks)
- Recent activity feed (`activity_snapshot.json` recent activity)
- Role task progress table (`activity_snapshot.json` role totals)
- Markdown summary (`activity_summary.md`)

## Observer Validation

- Browser-level validation for this page should compare rendered state against `activity_snapshot.json`, `activity_events.csv`, and `activity_summary.md` from the same refresh bundle.
- The shared `generation_id` is the freshness guard: a browser observer should reject mixed-refresh reads where the snapshot, CSV, and summary do not match.
- Retained observer evidence should keep the rendered capture together with the source snapshot bundle so status, queue, and health mismatches can be reproduced without replaying the whole session.
- Missing viewer oracle data or instrumentation prerequisites should block observer findings instead of filing a misleading dashboard defect.

Snapshot lane coverage includes:

- Configured worker roles from `team.config.yaml`
- Runtime system lanes (`coordinator`, `supervisor`) when present in events/PID files
- Additional runtime roles discovered from `.team/runtime/pids/*.pid` and event logs

## Snapshot Contract

The JSON snapshot is now versioned with `schema_version=viewer-snapshot.v1` and exposes these top-level sections:

- `generation_id`: per-refresh bundle ID shared by `activity_snapshot.json`, `activity_events.csv`, and `activity_summary.md`
- `roles`: canonical lane model with aggregate counts and `items` for each role lane
- `tasks`: open-task queue with totals, unassigned count, and per-task status entries
- `attention`: non-`ok` lane subset with count, severity breakdown, and ready-to-render lane entries
- `blockers`: blocked-task subset with count, oldest age, and task details
- `stale_workers`: lanes in `stalled` state caused by missing/expired heartbeats
- `recent_activity`: flattened, bounded feed of recent key events across roles
- `operator_activity`: dedicated feed of `feedback_intake` and `task_injected` events for operator-originated work
- `health`: derived project-health rollup with severity, summary, and explicit signals

Compatibility aliases remain in place for existing consumers:

- `lanes` mirrors `roles.items`
- `totals` mirrors `tasks.totals`
- `role_totals` remains the per-role task count map used by the current web table

Generated CSV rows now also carry a `generation_id` column, and the markdown summary includes a matching `Generation:` line. The browser waits for a matching snapshot/events/summary bundle before it redraws the page, so a refresh that races the writer cannot render an `active` label against a stale blocked or idle lane bar.

## Status Model

Each snapshot lane now carries a canonical `viewer_status`. The web UI uses that field for:

- lane table status chips
- timeline right-edge labels
- timeline live-state tail
- timeline baseline tint when the current state is not idle
- timeline trailing open segment reconciliation when the latest historical event still reflects an older status

This keeps the operator-facing status label and lane color aligned even when the latest state only exists in the current snapshot. Solid timeline segments remain event-driven history, but the final open-ended segment is reconciled to the snapshot `viewer_status` so parked-idle or stale runtime events do not leave a blocked or `needs_input` lane looking gray.

Lane timeline statuses:

- `active`: worker currently executing work
- `testing`: worker running test gate
- `review`: task is waiting for review
- `blocked`: the held task is blocked and needs intervention, even if an on-demand worker is currently parked
- `done`: task reached done state in the window
- `idle`: lane is healthy but not actively executing (including parked on-demand workers)
- `needs_input`: lane heartbeat is stale, a work cycle failed, or the runtime explicitly requested intervention
- `offline`: worker process is not running

Status precedence highlights:

- `offline` wins when the lane process is down.
- `needs_input` is separate from `blocked`; it reflects runtime trouble rather than an explicit blocked task state.
- `blocked` wins over `parked` so blocked work does not disappear into idle gray lanes.

## Progress Check-Ins and Signals

Lanes now expose two operator-facing progress channels in addition to heartbeats:

- `last_progress_checkin`: the most recent structured worker self-report with summary, next step, optional percent/files, and age
- `active_signal`: the latest unresolved worker escalation signal when the lane is still asking for intervention

Progress-checkin health is derived separately from heartbeat health:

- `fresh`: recent structured check-in observed for the active cycle
- `aging`: check-in is getting old but not overdue yet
- `missing`: the active cycle has not produced a first check-in outside startup grace
- `stale`: the active cycle has gone too long without another check-in

Task signals are intended for operator attention, not transport liveness:

- `needs_decision`: the worker needs a product or implementation choice
- `stuck`: the worker cannot make forward progress with current assumptions
- `loop_risk`: the worker believes it is repeating itself or thrashing
- `blocked_external`: the worker is waiting on an external dependency or missing input

Signals can recommend:

- `continue`: informational only
- `review_soon`: show `needs_input` and prompt operator attention
- `stop_and_block`: end the active cycle and block the task for re-evaluation

## Attention Levels

Snapshot lanes also expose an `attention_level` with `attention_reason`:

- `critical`: lane offline or actively blocked
- `warning`: stalled heartbeat, missing heartbeat outside startup grace, or blocked task state without an explicit blocker payload
- `watch`: heartbeat aging but still within timeout
- `info`: startup grace, intentionally parked on-demand lane, or awaiting review
- `ok`: healthy lane

Attention is intentionally separate from `viewer_status`: status answers "what state is this lane in now?" while attention answers "how urgently does an operator need to care?"

## Project Health Signals

`health.level` is the highest-severity derived signal in the snapshot. Signal IDs currently include:

- `healthy`: no blockers, stale workers, or offline lanes detected
- `blocked_tasks`: one or more tasks are blocked
- `offline_roles`: one or more lanes are offline
- `stale_workers`: one or more worker heartbeats are stale
- `aging_heartbeats`: one or more lanes are approaching heartbeat timeout
- `review_queue`: one or more tasks are awaiting review
- `parked_lanes`: on-demand lanes are intentionally parked
- `starting_lanes`: workers are still inside startup grace

Severity order is `ok < info < watch < warning < critical`.
Assumption: `stale_workers` is limited to lanes in `stalled` state; offline lanes are tracked separately through `roles.by_process_state.offline` and `health.signals`.

## Lane Process State

`lane_process_state` now distinguishes startup from true stalls:

- `active`: running with heartbeat inside timeout
- `parked`: on-demand worker lane intentionally not running because no executable task is assigned
- `starting`: process is running and still within startup grace before first heartbeat
- `stalled`: process is running but heartbeat is missing/expired
- `offline`: process PID is not alive

Each lane includes `lane_process_reason`, `worker_launched_at`, and launch age for operator context.

## Coordinator + Lifecycle Visibility

- Coordinator loop decisions are logged as `coordinator_decision` events and surfaced as `last_coordinator_decision` per lane.
- Assignment/reassignment/transition actions taken by the coordinator are preserved in snapshot lane metadata.
- Worker spawn/park/restart actions are surfaced from supervisor `restart_reason` events as `worker_lifecycle` context.
- The live lane-health table includes a dedicated `Lifecycle / Active Task` cue that combines worker lifecycle action, task holding state, open-cycle age, and the latest coordinator decision/reason in one place.
- Lane table and summary include coordinator decision, lifecycle action/reason, and per-role task status (`backlog`, `in_flight`, `complete/total`).

## Usability Aids

- The dashboard opens with high-signal overview cards so operators can scan project health, live lane coverage, queue pressure, and the latest activity before dropping into tables.
- Attention lanes and blocked work are rendered as dedicated panels instead of only appearing inline inside the full lane/queue tables.
- Operator feedback and injected tasks are rendered in a dedicated feed so intake events remain visible even when the general recent-activity feed is noisy.
- Queue health is rendered as an open-task table ordered by urgency, with assignment gaps and blocker notes visible inline.
- Queue rows now include intake source/priority/parent context for non-manual work.
- Recent activity is rendered as a dedicated cross-role feed instead of requiring operators to infer it from summary markdown alone.
- `Attention only` filter narrows lane table + timeline to non-`ok` lanes.
- `Role Filter` narrows lanes by role name substring.
- `Show system lanes` toggles coordinator/supervisor visibility without losing worker context.
- Lane health table is ordered by highest attention/urgency first.
- Header includes aggregate attention counts and snapshot age (staleness cue).
- Summary markdown now includes lane-health totals (active/parked/starting/stalled/offline + attention buckets).
- Summary markdown also includes explicit queue-health and latest recent-activity lines so non-web consumers see the same operator rollup.

## Runtime Console Logs

- `teamctl start` lane windows tail `.team/runtime/logs/worker-<role>.log`.
- Those per-role logs carry the live combined stdout/stderr feed from the active Codex/test subprocess while the cycle is still running.
- In `codex_then_test_gate` mode, the same per-role log shows the Codex work phase first and the role test gate second for that cycle.
- Completed cycles also persist a stable artifact bundle under `.team/runtime/cycles/<role>/<cycle-id>/` with `cycle.json`, per-command transcript logs, and per-command metadata JSON.
- The web Activity Viewer is still event/snapshot driven; use the role log panes when you need raw console output during an in-flight cycle.

## Monitor Session

- The companion monitor tmux session is now operator-readable by default instead of raw-event centric.
- `overview` runs a snapshot-derived live monitor that highlights project health, lanes needing attention, recent cross-role activity, blockers, and stale workers.
- `coord-supervisor` uses a split window: top pane is a focused monitor view for the system lanes, bottom pane tails `coordinator.log` and `supervisor.log`.
- Each role window is also split: top pane is a focused monitor view for that role, bottom pane tails `.team/runtime/logs/worker-<role>.log`.
- Focused monitor panes surface current task/status, heartbeat/lifecycle/coordinator context, role queue totals, recent activity, live in-flight command context when an open cycle is running, and the latest bounded command-result context from task history, including transcript/metadata/manifest paths for the relevant cycle.
- Raw `.team/runtime/events.jsonl` remains available when deeper event forensics are needed, but it is no longer the primary monitor surface.

## Inspection Context

- Snapshot lanes now expose `active_command` for running work when the open cycle has a live command metadata file.
- `active_command` includes phase, command, age, bounded recent transcript output, and normalized artifact refs.
- Snapshot lanes also expose `inspection_refs` so the web viewer can show the relevant live log, transcript, metadata JSON, and cycle manifest even when the command already finished.
- The web lane table uses those fields to surface operator-facing inspection context instead of only status health.
