from __future__ import annotations

import csv
import json
import os
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .config import TeamConfig
from .events import EventStore, parse_utc, utc_now
from .paths import TeamPaths
from .viewer import build_viewer_snapshot, viewer_status_for_lane

ASSET_HTML = Path(__file__).resolve().parent / "assets" / "activity_viewer.html"


@dataclass(frozen=True)
class ActivityRow:
    timestamp: str
    role: str
    kind: str
    generation_id: str
    message: str


def ensure_web_viewer_assets(paths: TeamPaths, *, force: bool = False) -> None:
    paths.viewer_web_dir.mkdir(parents=True, exist_ok=True)
    if not ASSET_HTML.exists():
        raise FileNotFoundError(f"Missing viewer asset: {ASSET_HTML}")
    source_text = ASSET_HTML.read_text(encoding="utf-8")
    if paths.viewer_web_html.exists() and not force:
        current = paths.viewer_web_html.read_text(encoding="utf-8")
        if current == source_text:
            return
    paths.viewer_web_html.write_text(source_text, encoding="utf-8")


def generate_web_activity_files(paths: TeamPaths, config: TeamConfig) -> tuple[Path, Path]:
    ensure_web_viewer_assets(paths)
    snapshot = build_viewer_snapshot(paths, config)
    generation_id = _snapshot_generation_id(snapshot)
    snapshot["generation_id"] = generation_id
    events = EventStore(paths).read_events()
    rows = _convert_events(events, generation_id=generation_id)
    rows.extend(_snapshot_rows(snapshot, generation_id=generation_id))
    rows = _sorted_rows(rows)

    paths.team_logs_dir.mkdir(parents=True, exist_ok=True)
    csv_path = paths.team_logs_dir / "activity_events.csv"
    summary_path = paths.team_logs_dir / "activity_summary.md"
    snapshot_path = paths.team_logs_dir / "activity_snapshot.json"

    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp", "role", "type", "generation_id", "message"])
        for row in rows:
            writer.writerow([row.timestamp, row.role, row.kind, row.generation_id, row.message])

    summary_path.write_text(_render_summary(snapshot), encoding="utf-8")
    snapshot_path.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return csv_path, summary_path


def run_web_viewer(paths: TeamPaths, config: TeamConfig, *, port: int, refresh_seconds: int) -> None:
    if port < 1 or port > 65535:
        raise ValueError("port must be between 1 and 65535")
    if refresh_seconds <= 0:
        raise ValueError("refresh_seconds must be > 0")

    ensure_web_viewer_assets(paths)
    generate_web_activity_files(paths, config)

    stop_event = threading.Event()

    def updater() -> None:
        while not stop_event.is_set():
            try:
                generate_web_activity_files(paths, config)
            except Exception:
                pass
            stop_event.wait(refresh_seconds)

    updater_thread = threading.Thread(target=updater, name="web-viewer-updater", daemon=True)
    updater_thread.start()

    handler = partial(SimpleHTTPRequestHandler, directory=str(paths.root))
    server = ThreadingHTTPServer(("0.0.0.0", port), handler)
    print(f"Activity Viewer (web): http://localhost:{port}/.team/viewer-web/activity_viewer.html")
    print(f"Refresh interval: {refresh_seconds}s")
    print("Press Ctrl+C to stop.")

    cwd_before = os.getcwd()
    try:
        os.chdir(paths.root)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        updater_thread.join(timeout=1)
        server.server_close()
        os.chdir(cwd_before)


def _convert_events(events: list[dict[str, Any]], *, generation_id: str | None = None) -> list[ActivityRow]:
    rows: list[ActivityRow] = []
    generation = generation_id or utc_now()
    for event in events:
        ts = event.get("timestamp")
        role = event.get("role")
        event_type = event.get("event_type")
        task_id = event.get("task_id") or "-"
        data_raw = event.get("data")
        data: dict[str, Any] = data_raw if isinstance(data_raw, dict) else {}

        if not isinstance(ts, str) or not isinstance(role, str) or not role or not isinstance(event_type, str):
            continue

        if event_type == "heartbeat":
            status = str(data.get("status") or "heartbeat")
            runtime_status = _runtime_status_from_heartbeat(status)
            rows.append(
                ActivityRow(
                    ts,
                    role,
                    "heartbeat",
                    generation,
                    f"status={runtime_status} heartbeat={status} task={task_id}",
                )
            )
            continue

        if event_type == "progress_checkin":
            summary = str(data.get("summary") or "-")
            next_step = str(data.get("next_step") or "-")
            kind = str(data.get("kind") or "progress")
            rows.append(
                ActivityRow(
                    ts,
                    role,
                    "runtime",
                    generation,
                    f"status=active checkin={kind} summary={summary} next={next_step} task={task_id}",
                )
            )
            continue

        if event_type == "task_signal":
            signal_name = str(data.get("signal") or "needs_decision")
            severity = str(data.get("severity") or "warning")
            action = str(data.get("recommended_action") or "review_soon")
            summary = str(data.get("summary") or "-")
            rows.append(
                ActivityRow(
                    ts,
                    role,
                    "runtime",
                    generation,
                    f"status=needs_input signal={signal_name} severity={severity} action={action} summary={summary} task={task_id}",
                )
            )
            continue

        if event_type == "blocker_raised":
            reason = str(data.get("reason") or "blocked")
            rows.append(ActivityRow(ts, role, "blocker", generation, f"status=blocked blocked: {reason} task={task_id}"))
            continue

        if event_type == "blocker_cleared":
            rows.append(ActivityRow(ts, role, "blocker", generation, f"status=idle cleared task={task_id}"))
            continue

        if event_type == "worker_cycle_start":
            rows.append(ActivityRow(ts, role, "runtime", generation, f"status=active cycle_start task={task_id}"))
            continue

        if event_type == "worker_cycle_finish":
            rows.append(ActivityRow(ts, role, "runtime", generation, f"status=idle cycle_finish task={task_id}"))
            continue

        if event_type == "task_claimed":
            rows.append(ActivityRow(ts, role, "runtime", generation, f"status=active task_claimed task={task_id}"))
            continue

        if event_type == "work_result":
            status = str(data.get("status") or "-")
            runtime_status = "active" if status == "pass" else "needs_input"
            rows.append(
                ActivityRow(
                    ts,
                    role,
                    "runtime",
                    generation,
                    f"status={runtime_status} work_result={status} task={task_id}",
                )
            )
            continue

        if event_type in {"assignment", "reassign"}:
            rows.append(ActivityRow(ts, role, "runtime", generation, f"status=active assignment task={task_id}"))
            continue

        if event_type == "assignment_released":
            rows.append(ActivityRow(ts, role, "runtime", generation, f"status=idle assignment_released task={task_id}"))
            continue

        if event_type == "coordinator_decision":
            decision = str(data.get("decision") or "decision")
            reason = str(data.get("reason") or "-")
            runtime_status = _runtime_status_from_coordinator_decision(decision)
            rows.append(
                ActivityRow(
                    ts,
                    role,
                    "runtime",
                    generation,
                    f"status={runtime_status} coordinator={decision} reason={reason} task={task_id}",
                )
            )
            continue

        if event_type == "review_decision":
            decision = str(data.get("decision") or "approve")
            parent_task_id = str(data.get("parent_task_id") or "-")
            summary = str(data.get("summary") or "-")
            runtime_status = "review" if decision == "rework" else ("blocked" if decision == "block" else "idle")
            rows.append(
                ActivityRow(
                    ts,
                    role,
                    "runtime",
                    generation,
                    f"status={runtime_status} review_decision={decision} parent={parent_task_id} summary={summary} task={task_id}",
                )
            )
            continue

        if event_type == "cancel":
            rows.append(ActivityRow(ts, role, "runtime", generation, f"status=idle cancel task={task_id}"))
            continue

        if event_type == "restart_reason":
            reason = str(data.get("reason") or "restart")
            runtime_status = _runtime_status_from_restart_reason(reason)
            rows.append(
                ActivityRow(
                    ts,
                    role,
                    "runtime",
                    generation,
                    f"status={runtime_status} lifecycle={reason} task={task_id}",
                )
            )
            continue

        if event_type == "fsm_transition":
            to_state = str(data.get("to") or "")
            status = _runtime_status_from_fsm(to_state)
            rows.append(ActivityRow(ts, role, "runtime", generation, f"status={status} fsm={to_state} task={task_id}"))
            continue

    return rows


def _snapshot_rows(snapshot: dict[str, Any], *, generation_id: str | None = None) -> list[ActivityRow]:
    now = utc_now()
    generation = generation_id or _snapshot_generation_id(snapshot)
    rows: list[ActivityRow] = []
    for lane in snapshot.get("lanes", []):
        role = lane.get("role")
        if not isinstance(role, str) or not role:
            continue

        task_state = str(lane.get("fsm_state") or "idle")
        task_id = str(lane.get("current_task_id") or "-")
        attention = str(lane.get("attention_level") or "ok")
        heartbeat_status = str(lane.get("last_heartbeat_status") or "-")
        lane_state = str(lane.get("lane_process_state") or "idle")
        task_execution = str(lane.get("task_execution_state") or "-")
        lifecycle_raw = lane.get("worker_lifecycle")
        lifecycle = lifecycle_raw if isinstance(lifecycle_raw, dict) else {}
        lifecycle_action = str(lifecycle.get("action") or "-")
        coordinator_raw = lane.get("last_coordinator_decision")
        coordinator = coordinator_raw if isinstance(coordinator_raw, dict) else {}
        coordinator_decision = str(coordinator.get("decision") or "-")
        status = _snapshot_lane_status(lane)
        active_signal = lane.get("active_signal") if isinstance(lane.get("active_signal"), dict) else {}
        signal_name = str(active_signal.get("signal") or "-")
        checkin_status = str(lane.get("progress_checkin_status") or "-")

        rows.append(
            ActivityRow(
                timestamp=now,
                role=role,
                kind="runtime",
                generation_id=generation,
                message=(
                    f"status={status} lane={lane_state} task_exec={task_execution} fsm={task_state} task={task_id} "
                    f"attention={attention} heartbeat={heartbeat_status} coordinator={coordinator_decision} "
                    f"checkin={checkin_status} signal={signal_name} lifecycle={lifecycle_action}"
                ),
            )
        )
    return rows


def _snapshot_lane_status(lane: dict[str, Any]) -> str:
    viewer_status = lane.get("viewer_status")
    if isinstance(viewer_status, str) and viewer_status.strip():
        return viewer_status.strip()
    return viewer_status_for_lane(
        lane_process_state=str(lane.get("lane_process_state") or "idle"),
        task_state=str(lane.get("fsm_state") or "idle"),
        heartbeat_status=lane.get("last_heartbeat_status"),
        active_signal=lane.get("active_signal"),
    )


def _sorted_rows(rows: list[ActivityRow]) -> list[ActivityRow]:
    def key(row: ActivityRow) -> tuple[datetime, str, str, str]:
        try:
            ts = parse_utc(row.timestamp)
        except Exception:
            ts = datetime(1970, 1, 1, tzinfo=UTC)
        return ts, row.role, row.kind, row.message

    return sorted(rows, key=key)


def _render_summary(snapshot: dict[str, Any]) -> str:
    totals = snapshot.get("totals", {})
    tasks_raw = snapshot.get("tasks")
    tasks: dict[str, Any] = tasks_raw if isinstance(tasks_raw, dict) else {}
    progress = totals.get("progress_percent")
    progress_text = f"{float(progress):.1f}%" if isinstance(progress, (int, float)) else "-"
    lane_health = _lane_health_totals(snapshot)
    health_raw = snapshot.get("health")
    health: dict[str, Any] = health_raw if isinstance(health_raw, dict) else {}
    attention_raw = snapshot.get("attention")
    attention: dict[str, Any] = attention_raw if isinstance(attention_raw, dict) else {}
    blockers_raw = snapshot.get("blockers")
    blockers: dict[str, Any] = blockers_raw if isinstance(blockers_raw, dict) else {}
    operator_activity_raw = snapshot.get("operator_activity")
    operator_activity: dict[str, Any] = operator_activity_raw if isinstance(operator_activity_raw, dict) else {}
    stale_workers_raw = snapshot.get("stale_workers")
    stale_workers: dict[str, Any] = stale_workers_raw if isinstance(stale_workers_raw, dict) else {}
    recent_activity_raw = snapshot.get("recent_activity")
    recent_activity: dict[str, Any] = recent_activity_raw if isinstance(recent_activity_raw, dict) else {}
    recent_items_raw = recent_activity.get("items")
    recent_items: list[dict[str, Any]] = [
        item for item in recent_items_raw if isinstance(item, dict)
    ] if isinstance(recent_items_raw, list) else []
    latest_recent = recent_items[0] if recent_items else None
    signal_counts_raw = health.get("signal_counts")
    signal_counts: dict[str, Any] = signal_counts_raw if isinstance(signal_counts_raw, dict) else {}
    attention_by_level_raw = attention.get("by_level")
    attention_by_level: dict[str, Any] = attention_by_level_raw if isinstance(attention_by_level_raw, dict) else {}
    operator_counts_raw = operator_activity.get("by_event_type")
    operator_counts: dict[str, Any] = operator_counts_raw if isinstance(operator_counts_raw, dict) else {}
    lines = [
        "# Activity Summary",
        "",
        f"Generated: {utc_now()}",
        f"Generation: {snapshot.get('generation_id') or '-'}",
        f"Snapshot schema: {snapshot.get('schema_version') or '-'}",
        "",
        (
            "Task totals: "
            f"todo={totals.get('todo', 0)} "
            f"in_progress={totals.get('in_progress', 0)} "
            f"review={totals.get('review', 0)} "
            f"done={totals.get('done', 0)} "
            f"blocked={totals.get('blocked', 0)} "
            f"canceled={totals.get('canceled', 0)} "
            f"in_flight={totals.get('in_flight', 0)} "
            f"progress={progress_text}"
        ),
        (
            "Queue health: "
            f"open={tasks.get('open_count', 0)} "
            f"unassigned={tasks.get('unassigned_count', 0)} "
            f"review={totals.get('review', 0)} "
            f"blocked={totals.get('blocked', 0)} "
            f"in_flight={totals.get('in_flight', 0)}"
        ),
        "",
        (
            "Lane health: "
            f"active={lane_health.get('active', 0)} "
            f"parked={lane_health.get('parked', 0)} "
            f"starting={lane_health.get('starting', 0)} "
            f"stalled={lane_health.get('stalled', 0)} "
            f"offline={lane_health.get('offline', 0)} "
            f"attention_ok={lane_health.get('attention_ok', 0)} "
            f"info={lane_health.get('attention_info', 0)} "
            f"watch={lane_health.get('attention_watch', 0)} "
            f"warning={lane_health.get('attention_warning', 0)} "
            f"critical={lane_health.get('attention_critical', 0)}"
        ),
        (
            "Attention lanes: "
            f"count={attention.get('count', 0)} "
            f"highest={attention.get('highest_level') or 'ok'} "
            f"critical={attention_by_level.get('critical', 0)} "
            f"warning={attention_by_level.get('warning', 0)} "
            f"watch={attention_by_level.get('watch', 0)} "
            f"info={attention_by_level.get('info', 0)}"
        ),
        "",
        (
            "Project health: "
            f"level={health.get('level') or 'ok'} "
            f"summary={health.get('summary') or '-'} "
            f"signals_ok={signal_counts.get('ok', 0)} "
            f"signals_info={signal_counts.get('info', 0)} "
            f"signals_watch={signal_counts.get('watch', 0)} "
            f"signals_warning={signal_counts.get('warning', 0)} "
            f"signals_critical={signal_counts.get('critical', 0)}"
        ),
        (
            "Runtime risks: "
            f"blockers={blockers.get('count', 0)} "
            f"stale_workers={stale_workers.get('count', 0)} "
            f"recent_activity_items={len(recent_activity.get('items', [])) if isinstance(recent_activity.get('items'), list) else 0}"
        ),
        (
            "Operator activity: "
            f"count={operator_activity.get('count', 0)} "
            f"feedback={operator_counts.get('feedback_intake', 0)} "
            f"injected={operator_counts.get('task_injected', 0)} "
            f"latest={_md_text(operator_activity.get('latest_timestamp') or '-')}"
        ),
        (
            "Recent activity: "
            f"latest={_md_text(latest_recent.get('role') if isinstance(latest_recent, dict) else '-')}/"
            f"{_md_text(latest_recent.get('event_type') if isinstance(latest_recent, dict) else '-')} "
            f"summary={_md_text(latest_recent.get('summary') if isinstance(latest_recent, dict) else '-')}"
        ),
        "",
        "| role | kind | task | title | fsm | lane | task_exec | attention | coordinator | lifecycle | role_status | heartbeat_status | heartbeat_age | task_age | blocker | checkin | signal | last_event | last_work | last_test | last_push |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | ---: | ---: | --- | --- | --- | --- | --- | --- | --- |",
    ]

    signals = health.get("signals")
    if isinstance(signals, list) and signals:
        lines.append("")
        lines.append("Health signals:")
        for signal in signals:
            if not isinstance(signal, dict):
                continue
            lines.append(
                "- "
                f"{_md_text(signal.get('level') or '-')} "
                f"{_md_text(signal.get('id') or '-')} "
                f"count={_md_text(signal.get('count') or 0)} "
                f"{_md_text(signal.get('summary') or '-')}"
            )

    for lane in snapshot.get("lanes", []):
        role = _md_text(lane.get("role") or "-")
        role_kind = _md_text(lane.get("role_kind") or "worker")
        task = _md_text(lane.get("current_task_id") or "-")
        task_title = _md_text(lane.get("current_task_title") or "-")
        fsm = _md_text(lane.get("fsm_state") or "-")
        lane_state = _md_text(lane.get("lane_process_state") or "-")
        task_exec = _md_text(lane.get("task_execution_state") or "-")
        attention_text = _md_text(lane.get("attention_level") or "-")
        coordinator_decision = lane.get("last_coordinator_decision")
        coordinator = (
            _md_text(coordinator_decision.get("decision") or "-")
            if isinstance(coordinator_decision, dict)
            else "-"
        )
        lifecycle = lane.get("worker_lifecycle")
        lifecycle_action = _md_text(lifecycle.get("action") or "-") if isinstance(lifecycle, dict) else "-"
        role_status = _md_text(lane.get("role_task_status_text") or "-")
        heartbeat_status = _md_text(lane.get("last_heartbeat_status") or "-")
        hb_age = lane.get("last_heartbeat_age_seconds")
        hb_age_text = "-" if hb_age is None else str(hb_age)
        task_age = lane.get("current_task_age_seconds")
        task_age_text = "-" if task_age is None else str(task_age)
        blocker = _md_text(lane.get("blocker_status") or "clear")
        checkin = _md_text(lane.get("progress_checkin_status") or "-")
        active_signal = lane.get("active_signal") if isinstance(lane.get("active_signal"), dict) else {}
        signal_text = _md_text(active_signal.get("signal") or "-")
        last_event = lane.get("last_event") if isinstance(lane.get("last_event"), dict) else {}
        event_type = _md_text(last_event.get("event_type") or "-")
        event_status = _md_text(last_event.get("status") or "-")
        last_event_text = event_type if event_status == "-" else f"{event_type}/{event_status}"
        last_work = _result_status(lane.get("last_work_result"))
        last_test = _result_status(lane.get("last_test_result"))
        last_push = _result_status(lane.get("last_push_result"))
        lines.append(
            f"| {role} | {role_kind} | {task} | {task_title} | {fsm} | {lane_state} | {task_exec} | {attention_text} | "
            f"{coordinator} | {lifecycle_action} | {role_status} | {heartbeat_status} | "
            f"{hb_age_text} | {task_age_text} | {blocker} | {checkin} | {signal_text} | {last_event_text} | {last_work} | {last_test} | {last_push} |"
        )

    lines.append("")
    lines.append("Role totals:")
    lines.append("")
    lines.append("| role | total | todo | in_progress | review | blocked | done | canceled |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    role_totals_raw = snapshot.get("role_totals")
    role_totals: dict[str, Any] = role_totals_raw if isinstance(role_totals_raw, dict) else {}
    for role in sorted(role_totals.keys()):
        counts_raw = role_totals.get(role)
        counts: dict[str, Any] = counts_raw if isinstance(counts_raw, dict) else {}
        lines.append(
            f"| {_md_text(role)} | {counts.get('total', 0)} | {counts.get('todo', 0)} | "
            f"{counts.get('in_progress', 0)} | {counts.get('review', 0)} | {counts.get('blocked', 0)} | "
            f"{counts.get('done', 0)} | {counts.get('canceled', 0)} |"
        )

    lines.append("")
    lines.append("Recent events by lane:")
    for lane in snapshot.get("lanes", []):
        role = _md_text(lane.get("role") or "-")
        lines.append("")
        lines.append(f"## {role}")
        recent = lane.get("why_active") or []
        if not recent:
            lines.append("- (no recent events)")
            continue
        for event in recent:
            ts = event.get("timestamp") or "-"
            event_type = event.get("event_type") or "-"
            task = event.get("task_id") or "-"
            status = event.get("status")
            to_state = event.get("to_state")
            reason = event.get("reason")
            actor = event.get("actor")
            decision = event.get("decision")
            lifecycle_action = event.get("lifecycle_action")
            details: list[str] = [f"{ts} {event_type} task={task}"]
            if status not in (None, ""):
                details.append(f"status={status}")
            if to_state not in (None, ""):
                details.append(f"to={to_state}")
            if reason not in (None, ""):
                details.append(f"reason={reason}")
            if actor not in (None, ""):
                details.append(f"actor={actor}")
            if decision not in (None, ""):
                details.append(f"decision={decision}")
            if lifecycle_action not in (None, ""):
                details.append(f"lifecycle={lifecycle_action}")
            lines.append(f"- {' '.join(details)}")

    return "\n".join(lines) + "\n"


def _result_status(result: Any) -> str:
    if not isinstance(result, dict):
        return "-"
    status = result.get("status")
    if status is None:
        return "-"
    return str(status)


def _lane_health_totals(snapshot: dict[str, Any]) -> dict[str, int]:
    counts = {
        "active": 0,
        "parked": 0,
        "starting": 0,
        "stalled": 0,
        "offline": 0,
        "attention_ok": 0,
        "attention_watch": 0,
        "attention_info": 0,
        "attention_warning": 0,
        "attention_critical": 0,
    }
    for lane in snapshot.get("lanes", []):
        lane_state = str(lane.get("lane_process_state") or "")
        if lane_state in counts:
            counts[lane_state] += 1
        attention = str(lane.get("attention_level") or "")
        key = f"attention_{attention}"
        if key in counts:
            counts[key] += 1
    return counts


def _runtime_status_from_heartbeat(status: str) -> str:
    lowered = status.strip().lower()
    if lowered in {"idle", "sleeping"}:
        return "idle"
    if lowered in {"awaiting_review", "review"}:
        return "review"
    if lowered == "blocked":
        return "blocked"
    if lowered == "needs_input":
        return "needs_input"
    if lowered == "executing_test_gate":
        return "testing"
    if lowered in {"offline", "down"}:
        return "offline"
    return "active"


def _runtime_status_from_restart_reason(reason: str) -> str:
    lowered = reason.strip().lower()
    if lowered == "parked_idle":
        return "idle"
    if lowered == "runtime_shutdown":
        return "idle"
    if lowered in {"heartbeat_timeout", "cycle_timeout", "process_exited"}:
        return "needs_input"
    if lowered in {"spawn_for_assigned_task", "initial_start", "startup_no_resume"}:
        return "active"
    return "active"


def _runtime_status_from_coordinator_decision(decision: str) -> str:
    lowered = decision.strip().lower()
    if lowered.startswith("assigned"):
        return "active"
    if lowered == "hold_active_task":
        return "active"
    if lowered.startswith("hold_"):
        return "idle"
    return "active"


def _runtime_status_from_fsm(state: str) -> str:
    normalized = state.strip().lower()
    if normalized in {"", "todo", "idle", "canceled"}:
        return "idle"
    if normalized == "in_progress":
        return "active"
    if normalized == "review":
        return "review"
    if normalized == "blocked":
        return "blocked"
    if normalized == "done":
        return "done"
    return "active"


def _md_text(value: Any) -> str:
    text = str(value)
    text = text.replace("|", "\\|").replace("\n", " ").strip()
    return text or "-"


def _snapshot_generation_id(snapshot: dict[str, Any]) -> str:
    generation_id = snapshot.get("generation_id")
    if isinstance(generation_id, str) and generation_id.strip():
        return generation_id.strip()
    timestamp = snapshot.get("timestamp")
    if isinstance(timestamp, str) and timestamp.strip():
        return timestamp.strip()
    return utc_now()
