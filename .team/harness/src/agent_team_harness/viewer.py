from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from .config import TeamConfig
from .events import EventStore, parse_utc
from .on_demand import current_assigned_task, is_executable_task_state
from .paths import TeamPaths
from .runtime_utils import pid_alive, read_pid_file, read_worker_registry
from .tasks import TaskStore, task_verification_profile

SYSTEM_RUNTIME_ROLES = ("coordinator", "supervisor")
SNAPSHOT_SCHEMA_VERSION = "viewer-snapshot.v1"
ACTIVE_COMMAND_OUTPUT_TAIL_CHARS = 640
ACTIVE_COMMAND_FILE_READ_BYTES = 8192


def build_viewer_snapshot(paths: TeamPaths, config: TeamConfig) -> dict[str, Any]:
    events = EventStore(paths).read_events(limit=10000)
    task_store = TaskStore(paths, EventStore(paths))
    tasks = task_store.list_tasks()
    worker_registry = read_worker_registry(paths)

    role_stats = _collect_role_stats(events, config.viewer.recent_events)
    configured_roles = [role_cfg.name for role_cfg in config.roles]
    configured_role_set = {role for role in configured_roles if role}
    role_names = _snapshot_role_names(
        paths=paths,
        configured_roles=configured_roles,
        role_stats=role_stats,
        worker_registry=worker_registry,
    )
    role_totals = _role_totals(tasks, configured_roles)
    now = datetime.now(UTC)
    lanes: list[dict[str, Any]] = []

    for role in role_names:
        role_kind = "worker" if role in configured_role_set else "system"
        stat = role_stats.get(role, _empty_role_stat())
        worker_payload = worker_registry.get(role)
        pid, pid_file = _resolve_role_pid(
            paths=paths,
            role=role,
            worker_payload=worker_payload,
            configured_role_set=configured_role_set,
        )
        running = pid_alive(pid)
        worker_launched_at, worker_launch_age = _role_launch_info(now, worker_payload, pid_file)

        current_task = _find_current_task(tasks, role)
        task_id = current_task.get("id") if current_task else None
        task_state = str(current_task.get("state") or "idle") if current_task else "idle"
        executable_task = is_executable_task_state(task_state)

        last_lifecycle_raw = stat.get("last_lifecycle_event")
        last_lifecycle: dict[str, Any] = last_lifecycle_raw if isinstance(last_lifecycle_raw, dict) else {}
        last_lifecycle_ts_raw = last_lifecycle.get("timestamp")
        last_lifecycle_ts = last_lifecycle_ts_raw if isinstance(last_lifecycle_ts_raw, datetime) else None
        lifecycle_action_raw = last_lifecycle.get("lifecycle_action")
        lifecycle_action = (
            str(lifecycle_action_raw).strip()
            if isinstance(lifecycle_action_raw, str) and lifecycle_action_raw.strip()
            else _lifecycle_action_from_reason(last_lifecycle.get("reason"))
        )

        last_heartbeat = stat.get("last_heartbeat")
        heartbeat_age = _age_seconds(now, last_heartbeat)
        heartbeat_timeout = config.timeouts.heartbeat_timeout_seconds
        parked_idle_lane = (
            role_kind == "worker"
            and config.startup.worker_lifecycle == "on_demand"
            and not executable_task
            and (not running or lifecycle_action == "parked")
        )
        if parked_idle_lane:
            lane_process_state = "parked"
            if lifecycle_action == "parked":
                lane_process_reason = "worker parked by supervisor (idle on-demand lane)"
            else:
                lane_process_reason = "on-demand lane idle (worker not running)"
        elif running:
            if heartbeat_age is not None and heartbeat_age <= heartbeat_timeout:
                lane_process_state = "active"
                lane_process_reason = "heartbeat healthy"
            elif heartbeat_age is None and worker_launch_age is not None and worker_launch_age <= config.timeouts.start_grace_seconds:
                lane_process_state = "starting"
                lane_process_reason = f"waiting for first heartbeat ({worker_launch_age}s since launch)"
            elif heartbeat_age is None:
                lane_process_state = "stalled"
                lane_process_reason = "heartbeat missing"
            else:
                lane_process_state = "stalled"
                lane_process_reason = f"heartbeat timeout exceeded ({heartbeat_age}s > {heartbeat_timeout}s)"
        else:
            lane_process_state = "offline"
            lane_process_reason = "worker process not running"

        open_cycle = stat.get("open_cycle")
        if open_cycle and task_state == "in_progress":
            task_execution_state = "executing"
        elif task_id:
            task_execution_state = f"task_{task_state}"
        elif lane_process_state == "parked":
            task_execution_state = "parked"
        elif role_kind == "system" and running and lane_process_state in {"active", "starting"}:
            task_execution_state = "service_active"
        else:
            task_execution_state = "idle"

        blocker = current_task.get("blocker") if current_task else None
        blocker_status, blocker_age = _blocker_status(now, blocker)
        task_updated_at, task_age = _task_age(now, current_task)
        last_event_raw = stat.get("last_event")
        last_event: dict[str, Any] = last_event_raw if isinstance(last_event_raw, dict) else {}
        last_event_ts = last_event.get("timestamp")
        coordinator_decision_raw = stat.get("last_coordinator_decision")
        coordinator_decision: dict[str, Any] = (
            coordinator_decision_raw if isinstance(coordinator_decision_raw, dict) else {}
        )
        coordinator_decision_ts_raw = coordinator_decision.get("timestamp")
        coordinator_decision_ts = (
            coordinator_decision_ts_raw if isinstance(coordinator_decision_ts_raw, datetime) else None
        )
        last_work_result = stat.get("last_work_result")
        last_test_result = stat.get("last_test_result")
        last_push_result = stat.get("last_push_result")
        last_progress_checkin = _task_entry(current_task, "last_progress_checkin")
        progress_checkin_age = _entry_age(now, last_progress_checkin)
        current_cycle_progress_checkin = _entry_for_open_cycle(last_progress_checkin, open_cycle)
        last_task_signal = _task_entry(current_task, "last_task_signal")
        task_signal_age = _entry_age(now, last_task_signal)
        current_cycle_signal = _entry_for_open_cycle(last_task_signal, open_cycle)
        active_signal = _active_signal(
            task_state=task_state,
            current_cycle_signal=current_cycle_signal,
            current_cycle_progress_checkin=current_cycle_progress_checkin,
            last_task_signal=last_task_signal,
        )
        progress_checkin_status, progress_checkin_reason = _progress_checkin_health(
            now=now,
            task_state=task_state,
            open_cycle=open_cycle,
            progress_checkin=current_cycle_progress_checkin,
            stale_seconds=config.timeouts.progress_checkin_stale_seconds,
            start_grace_seconds=config.timeouts.start_grace_seconds,
        )
        active_command = _active_command_context(paths=paths, role=role, open_cycle=open_cycle, now=now)
        inspection_refs = _inspection_refs(
            paths=paths,
            role=role,
            open_cycle=open_cycle,
            active_command=active_command,
            results=(last_push_result, last_test_result, last_work_result),
        )
        role_counts = role_totals.get(role, {})
        role_task_status = _role_task_status(role_counts)
        viewer_status = viewer_status_for_lane(
            lane_process_state=lane_process_state,
            task_state=task_state,
            heartbeat_status=stat.get("last_heartbeat_status"),
            active_signal=active_signal,
        )
        attention_level, attention_reason = _attention(
            lane_process_state=lane_process_state,
            task_state=task_state,
            blocker_status=blocker_status,
            heartbeat_age=heartbeat_age,
            heartbeat_timeout_seconds=config.timeouts.heartbeat_timeout_seconds,
            heartbeat_status=stat.get("last_heartbeat_status"),
            active_signal=active_signal,
            progress_checkin_status=progress_checkin_status,
            progress_checkin_reason=progress_checkin_reason,
        )

        lane = {
            "role": role,
            "role_kind": role_kind,
            "is_configured_role": role in configured_role_set,
            "pid": pid,
            "lane_process_state": lane_process_state,
            "lane_process_reason": lane_process_reason,
            "task_execution_state": task_execution_state,
            "viewer_status": viewer_status,
            "current_task_id": task_id,
            "current_task_title": current_task.get("title") if current_task else None,
            "current_task_updated_at": _fmt_dt(task_updated_at),
            "current_task_age_seconds": task_age,
            "fsm_state": task_state,
            "last_heartbeat": _fmt_dt(last_heartbeat),
            "last_heartbeat_age_seconds": heartbeat_age,
            "last_heartbeat_status": stat.get("last_heartbeat_status"),
            "last_heartbeat_task_id": stat.get("last_heartbeat_task_id"),
            "last_work_result": last_work_result,
            "last_test_result": last_test_result,
            "last_push_result": last_push_result,
            "last_progress_checkin": last_progress_checkin,
            "last_progress_checkin_age_seconds": progress_checkin_age,
            "progress_checkin_status": progress_checkin_status,
            "progress_checkin_reason": progress_checkin_reason,
            "last_task_signal": last_task_signal,
            "last_task_signal_age_seconds": task_signal_age,
            "active_signal": active_signal,
            "active_command": active_command,
            "inspection_refs": inspection_refs,
            "worker_launched_at": _fmt_dt(worker_launched_at),
            "worker_launch_age_seconds": worker_launch_age,
            "last_event": {
                "timestamp": _fmt_dt(last_event_ts),
                "event_type": last_event.get("event_type"),
                "task_id": last_event.get("task_id"),
                "status": last_event.get("status"),
                "reason": last_event.get("reason"),
                "to_state": last_event.get("to_state"),
                "actor": last_event.get("actor"),
                "decision": last_event.get("decision"),
                "lifecycle_action": last_event.get("lifecycle_action"),
            },
            "last_event_age_seconds": _age_seconds(now, last_event_ts if isinstance(last_event_ts, datetime) else None),
            "worker_lifecycle": {
                "timestamp": _fmt_dt(last_lifecycle_ts),
                "event_type": last_lifecycle.get("event_type"),
                "action": lifecycle_action,
                "reason": last_lifecycle.get("reason"),
                "old_pid": last_lifecycle.get("old_pid"),
                "new_pid": last_lifecycle.get("new_pid"),
            },
            "worker_lifecycle_age_seconds": _age_seconds(now, last_lifecycle_ts),
            "last_coordinator_decision": {
                "timestamp": _fmt_dt(coordinator_decision_ts),
                "event_type": coordinator_decision.get("event_type"),
                "decision": coordinator_decision.get("decision"),
                "task_id": coordinator_decision.get("task_id"),
                "reason": coordinator_decision.get("reason"),
                "to_state": coordinator_decision.get("to_state"),
                "actor": coordinator_decision.get("actor"),
                "target_role": coordinator_decision.get("target_role"),
            },
            "last_coordinator_decision_age_seconds": _age_seconds(now, coordinator_decision_ts),
            "blocker_status": blocker_status,
            "blocker_age_seconds": blocker_age,
            "blocker_reason": blocker.get("reason") if isinstance(blocker, dict) else None,
            "attention_level": attention_level,
            "attention_reason": attention_reason,
            "why_active": stat.get("recent_key_events", []) or stat.get("recent_events", []),
            "open_cycle_id": open_cycle[0] if open_cycle else None,
            "open_cycle_age_seconds": _age_seconds(now, open_cycle[1] if open_cycle else None),
            "role_task_totals": role_counts,
            "role_task_status": role_task_status,
            "role_task_status_text": _role_task_status_text(role_task_status),
            "role_progress_percent": _role_progress_percent(role_counts),
        }
        lanes.append(lane)

    done = _count_state(tasks, "done")
    canceled = _count_state(tasks, "canceled")
    blocked = _count_state(tasks, "blocked")
    in_progress = _count_state(tasks, "in_progress")
    review = _count_state(tasks, "review")
    todo = _count_state(tasks, "todo")
    total_tasks = len(tasks)

    task_totals = {
        "tasks": total_tasks,
        "todo": todo,
        "in_progress": in_progress,
        "review": review,
        "done": done,
        "blocked": blocked,
        "canceled": canceled,
        "in_flight": in_progress + review + blocked,
        "progress_percent": _progress_percent(total_tasks, done + canceled),
    }
    roles_section = _roles_section(lanes)
    task_items = _task_items(now, tasks)
    tasks_section = {
        "totals": task_totals,
        "open_count": len(task_items),
        "unassigned_count": sum(1 for item in task_items if not item.get("assigned_role")),
        "items": task_items,
    }
    blockers_section = _blockers_section(task_items)
    attention_section = _attention_section(lanes)
    recent_activity_limit = max(12, min(50, config.viewer.recent_events * max(2, len(role_names))))
    recent_activity_section = _recent_activity(now, role_stats=role_stats, limit=recent_activity_limit)
    operator_activity_limit = max(6, min(20, config.viewer.recent_events * max(1, len(role_names))))
    operator_activity_section = _operator_activity(
        now,
        tasks=tasks,
        role_stats=role_stats,
        limit=operator_activity_limit,
    )
    stale_workers_section = _stale_workers_section(lanes)
    health_section = _health_section(
        lanes=lanes,
        roles_section=roles_section,
        tasks_section=tasks_section,
        blockers_section=blockers_section,
        stale_workers_section=stale_workers_section,
    )

    summary = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "generation_id": _snapshot_generation_id(now),
        "timestamp": _fmt_dt(now),
        "totals": task_totals,
        "role_totals": role_totals,
        "lanes": lanes,
        "roles": roles_section,
        "tasks": tasks_section,
        "attention": attention_section,
        "blockers": blockers_section,
        "stale_workers": stale_workers_section,
        "recent_activity": recent_activity_section,
        "operator_activity": operator_activity_section,
        "health": health_section,
    }
    return summary


def _snapshot_generation_id(now: datetime) -> str:
    return now.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def render_viewer_text(snapshot: dict[str, Any]) -> str:
    totals = snapshot.get("totals", {})
    progress = totals.get("progress_percent")
    progress_text = f"{float(progress):.1f}%" if isinstance(progress, (int, float)) else "-"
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
    lines = [
        f"Agent Team Activity Viewer V2 ({snapshot.get('schema_version') or SNAPSHOT_SCHEMA_VERSION})",
        f"Generated: {snapshot.get('timestamp', '-')}",
        "Process lane state and task execution state are shown separately.",
        (
            "Task totals: "
            f"todo={totals.get('todo', 0)} in_progress={totals.get('in_progress', 0)} "
            f"review={totals.get('review', 0)} done={totals.get('done', 0)} "
            f"blocked={totals.get('blocked', 0)} canceled={totals.get('canceled', 0)} "
            f"in_flight={totals.get('in_flight', 0)} progress={progress_text}"
        ),
        (
            "Project health: "
            f"level={health.get('level') or 'ok'} "
            f"attention={attention.get('count', 0)} "
            f"blockers={blockers.get('count', 0)} "
            f"stale_workers={stale_workers.get('count', 0)} "
            f"summary={health.get('summary') or '-'}"
        ),
        (
            "Operator activity: "
            f"count={operator_activity.get('count', 0)} "
            f"latest={_fmt_value(operator_activity.get('latest_timestamp'))}"
        ),
        "",
    ]

    signals = health.get("signals")
    if isinstance(signals, list) and signals:
        lines.append("Health signals:")
        for signal in signals:
            if not isinstance(signal, dict):
                continue
            lines.append(
                "  - "
                f"{signal.get('level') or '-'} "
                f"{signal.get('id') or '-'} "
                f"count={_fmt_value(signal.get('count'))} "
                f"{signal.get('summary') or '-'}"
            )
        lines.append("")

    for lane in snapshot.get("lanes", []):
        lines.append(
            f"[{lane.get('role')}] kind={lane.get('role_kind') or '-'} pid={lane.get('pid') or '-'}"
        )
        lines.append(
            "  lane/process: "
            f"{lane.get('lane_process_state')} ({lane.get('lane_process_reason') or '-'}) "
            f"| task/execution: {lane.get('task_execution_state')} "
            f"| attention={lane.get('attention_level')} ({lane.get('attention_reason') or '-'})"
        )
        lines.append(
            f"  current_task={lane.get('current_task_id') or '-'} "
            f"title={_compact_title(lane.get('current_task_title'))} "
            f"fsm_state={lane.get('fsm_state')} age={_fmt_age(lane.get('current_task_age_seconds'))}"
        )
        lines.append(
            f"  worker_launch={lane.get('worker_launched_at')} "
            f"age={_fmt_age(lane.get('worker_launch_age_seconds'))}"
        )
        lifecycle = lane.get("worker_lifecycle") if isinstance(lane.get("worker_lifecycle"), dict) else {}
        lines.append(
            "  worker_lifecycle="
            f"{lifecycle.get('timestamp') or '-'} "
            f"action={lifecycle.get('action') or '-'} "
            f"reason={lifecycle.get('reason') or '-'} "
            f"old_pid={_fmt_value(lifecycle.get('old_pid'))} "
            f"new_pid={_fmt_value(lifecycle.get('new_pid'))} "
            f"age={_fmt_age(lane.get('worker_lifecycle_age_seconds'))}"
        )
        coordinator_decision = (
            lane.get("last_coordinator_decision") if isinstance(lane.get("last_coordinator_decision"), dict) else {}
        )
        lines.append(
            "  coordinator_decision="
            f"{coordinator_decision.get('timestamp') or '-'} "
            f"event={coordinator_decision.get('event_type') or '-'} "
            f"decision={coordinator_decision.get('decision') or '-'} "
            f"task={coordinator_decision.get('task_id') or '-'} "
            f"reason={coordinator_decision.get('reason') or '-'} "
            f"target={coordinator_decision.get('target_role') or '-'} "
            f"age={_fmt_age(lane.get('last_coordinator_decision_age_seconds'))}"
        )
        lines.append(
            f"  last_heartbeat={lane.get('last_heartbeat')} "
            f"status={lane.get('last_heartbeat_status') or '-'} "
            f"task={lane.get('last_heartbeat_task_id') or '-'} "
            f"age={_fmt_age(lane.get('last_heartbeat_age_seconds'))}"
        )
        progress_checkin = lane.get("last_progress_checkin") if isinstance(lane.get("last_progress_checkin"), dict) else {}
        active_signal = lane.get("active_signal") if isinstance(lane.get("active_signal"), dict) else {}
        lines.append(
            "  progress_checkin="
            f"{progress_checkin.get('timestamp') or '-'} "
            f"status={lane.get('progress_checkin_status') or '-'} "
            f"age={_fmt_age(lane.get('last_progress_checkin_age_seconds'))} "
            f"summary={progress_checkin.get('summary') or '-'} "
            f"next={progress_checkin.get('next_step') or '-'}"
        )
        lines.append(
            "  task_signal="
            f"{active_signal.get('timestamp') or '-'} "
            f"signal={active_signal.get('signal') or '-'} "
            f"severity={active_signal.get('severity') or '-'} "
            f"action={active_signal.get('recommended_action') or '-'} "
            f"summary={active_signal.get('summary') or '-'}"
        )
        last_event = lane.get("last_event") if isinstance(lane.get("last_event"), dict) else {}
        lines.append(
            "  last_event="
            f"{last_event.get('timestamp') or '-'} "
            f"type={last_event.get('event_type') or '-'} "
            f"task={last_event.get('task_id') or '-'} "
            f"status={last_event.get('status') or '-'} "
            f"to={last_event.get('to_state') or '-'} "
            f"reason={last_event.get('reason') or '-'} "
            f"age={_fmt_age(lane.get('last_event_age_seconds'))}"
        )

        work = lane.get("last_work_result")
        test = lane.get("last_test_result")
        push = lane.get("last_push_result")
        lines.append(
            "  last_work="
            + (_compact_result(work) if isinstance(work, dict) else "-")
            + " | last_test="
            + (_compact_result(test) if isinstance(test, dict) else "-")
            + " | last_push="
            + (_compact_result(push) if isinstance(push, dict) else "-")
        )
        active_command = lane.get("active_command") if isinstance(lane.get("active_command"), dict) else {}
        lines.append(
            "  active_command="
            f"{_compact_active_command(active_command)}"
        )
        inspection_refs = lane.get("inspection_refs") if isinstance(lane.get("inspection_refs"), dict) else {}
        lines.append(
            "  inspect_refs="
            f"{_compact_inspection_refs(inspection_refs)}"
        )

        lines.append(
            f"  blocker={lane.get('blocker_status')} reason={lane.get('blocker_reason') or '-'} "
            f"age={_fmt_age(lane.get('blocker_age_seconds'))}"
        )
        role_counts = lane.get("role_task_totals") if isinstance(lane.get("role_task_totals"), dict) else {}
        lines.append(
            "  role_totals="
            f"todo={role_counts.get('todo', 0)} in_progress={role_counts.get('in_progress', 0)} "
            f"review={role_counts.get('review', 0)} blocked={role_counts.get('blocked', 0)} "
            f"done={role_counts.get('done', 0)} canceled={role_counts.get('canceled', 0)} "
            f"progress={lane.get('role_progress_percent', 0.0)}% "
            f"status={lane.get('role_task_status_text') or '-'}"
        )

        lines.append("  recent_events:")
        for event in lane.get("why_active", []):
            lines.append(f"    - {_compact_recent_event(event)}")
        if not lane.get("why_active"):
            lines.append("    - (no recent events)")
        lines.append("")

    return "\n".join(lines)


def render_monitor_view(paths: TeamPaths, snapshot: dict[str, Any], *, roles: list[str] | None = None) -> str:
    focus_roles = _normalize_focus_roles(roles)
    if focus_roles:
        return _render_monitor_role_focus(paths, snapshot, focus_roles)
    return _render_monitor_overview(paths, snapshot)


def run_viewer(paths: TeamPaths, config: TeamConfig, *, follow: bool, once: bool, refresh_seconds: int, as_json: bool) -> None:
    def emit() -> None:
        snapshot = build_viewer_snapshot(paths, config)
        if as_json:
            print(json.dumps(snapshot, indent=2, sort_keys=True))
        else:
            print(render_viewer_text(snapshot))

    if once or not follow:
        emit()
        return

    while True:
        print("\033[2J\033[H", end="")
        emit()
        time.sleep(refresh_seconds)


def run_monitor_view(
    paths: TeamPaths,
    config: TeamConfig,
    *,
    roles: list[str] | None,
    once: bool,
    refresh_seconds: int,
) -> None:
    def emit() -> None:
        snapshot = build_viewer_snapshot(paths, config)
        print(render_monitor_view(paths, snapshot, roles=roles))

    if once:
        emit()
        return

    while True:
        print("\033[2J\033[H", end="")
        emit()
        time.sleep(refresh_seconds)


def _render_monitor_overview(paths: TeamPaths, snapshot: dict[str, Any]) -> str:
    totals = snapshot.get("totals", {})
    roles_section = _dict_view(snapshot.get("roles"))
    health = _dict_view(snapshot.get("health"))
    attention = _dict_view(snapshot.get("attention"))
    blockers = _dict_view(snapshot.get("blockers"))
    stale_workers = _dict_view(snapshot.get("stale_workers"))
    recent_activity = _dict_view(snapshot.get("recent_activity"))
    operator_activity = _dict_view(snapshot.get("operator_activity"))

    process_counts = _dict_view(roles_section.get("by_process_state"))
    attention_counts = _dict_view(roles_section.get("by_attention_level"))
    lanes = _dict_list(roles_section.get("items"))
    if not lanes:
        lanes = _dict_list(snapshot.get("lanes"))
    sorted_lanes = sorted(lanes, key=_monitor_lane_sort_key)
    focus_lanes = [lane for lane in sorted_lanes if _lane_needs_focus(lane)]
    if not focus_lanes:
        focus_lanes = sorted_lanes[: min(6, len(sorted_lanes))]

    lines = [
        "Live Activity Monitor",
        f"Generated: {snapshot.get('timestamp', '-')}",
        "Mode: project overview",
        "",
        (
            "Project health: "
            f"{health.get('level') or 'ok'} | {health.get('summary') or '-'}"
        ),
        (
            "Task totals: "
            f"todo={totals.get('todo', 0)} in_progress={totals.get('in_progress', 0)} "
            f"review={totals.get('review', 0)} blocked={totals.get('blocked', 0)} "
            f"done={totals.get('done', 0)} canceled={totals.get('canceled', 0)} "
            f"progress={_progress_text(totals.get('progress_percent'))}"
        ),
        (
            "Lane states: "
            f"active={process_counts.get('active', 0)} parked={process_counts.get('parked', 0)} "
            f"starting={process_counts.get('starting', 0)} stalled={process_counts.get('stalled', 0)} "
            f"offline={process_counts.get('offline', 0)}"
        ),
        (
            "Attention: "
            f"critical={attention_counts.get('critical', 0)} warning={attention_counts.get('warning', 0)} "
            f"watch={attention_counts.get('watch', 0)} info={attention_counts.get('info', 0)} "
            f"ok={attention_counts.get('ok', 0)}"
        ),
        (
            "Attention lanes: "
            f"count={attention.get('count', 0)} highest={attention.get('highest_level') or 'ok'}"
        ),
        "",
        "Lanes to watch:",
    ]

    if focus_lanes:
        for lane in focus_lanes[:8]:
            lines.append(f"- {_monitor_lane_line(lane)}")
    else:
        lines.append("- none")

    lines.extend(
        [
            "",
            "Recent cross-role activity:",
        ]
    )
    recent_items = _dict_list(recent_activity.get("items"))
    if recent_items:
        for item in recent_items[:8]:
            if not isinstance(item, dict):
                continue
            lines.append(f"- {_monitor_recent_activity_line(item)}")
    else:
        lines.append("- none")

    blocker_items = _dict_list(blockers.get("items"))
    if blocker_items:
        lines.extend(["", "Blocked tasks:"])
        for item in blocker_items[:6]:
            if not isinstance(item, dict):
                continue
            lines.append(f"- {_monitor_task_line(item)}")

    operator_items = _dict_list(operator_activity.get("items"))
    if operator_items:
        lines.extend(["", "Operator activity:"])
        for item in operator_items[:6]:
            if not isinstance(item, dict):
                continue
            lines.append(f"- {_monitor_recent_activity_line(item)}")

    stale_items = _dict_list(stale_workers.get("items"))
    if stale_items:
        lines.extend(["", "Stale workers:"])
        for item in stale_items[:6]:
            if not isinstance(item, dict):
                continue
            reason = item.get("lane_process_reason") or "-"
            heartbeat_age = _fmt_age(_coerce_int_or_none(item.get("last_heartbeat_age_seconds")))
            lines.append(
                "- "
                f"{item.get('role') or '-'} task={item.get('current_task_id') or '-'} "
                f"heartbeat_age={heartbeat_age} reason={reason}"
            )

    lines.extend(
        [
            "",
            (
                "Artifacts: "
                f"snapshot={_display_path(paths, paths.team_logs_dir / 'activity_snapshot.json')} "
                f"viewer={_display_path(paths, paths.viewer_web_html)} "
                f"cycles={_display_path(paths, paths.cycles_dir)}"
            ),
        ]
    )
    return "\n".join(lines)


def _render_monitor_role_focus(paths: TeamPaths, snapshot: dict[str, Any], focus_roles: list[str]) -> str:
    lanes = _dict_list(snapshot.get("lanes"))
    lane_by_role = {
        str(lane.get("role")): lane
        for lane in lanes
        if _string_or_none(lane.get("role"))
    }
    tasks_section = _dict_view(snapshot.get("tasks"))
    task_items = _dict_list(tasks_section.get("items"))
    lines = [
        "Live Activity Monitor",
        f"Generated: {snapshot.get('timestamp', '-')}",
        f"Mode: focus on {', '.join(focus_roles)}",
    ]

    for role in focus_roles:
        lane = lane_by_role.get(role)
        lines.extend(["", f"[{role}]"])
        if not isinstance(lane, dict):
            lines.append("status=missing lane not present in snapshot")
            continue

        viewer_status = lane.get("viewer_status") or viewer_status_for_lane(
            lane_process_state=str(lane.get("lane_process_state") or "idle"),
            task_state=str(lane.get("fsm_state") or "idle"),
            heartbeat_status=lane.get("last_heartbeat_status"),
        )
        lines.append(
            f"status={viewer_status} attention={lane.get('attention_level') or 'ok'} "
            f"lane={lane.get('lane_process_state') or '-'} task_exec={lane.get('task_execution_state') or '-'} "
            f"task={lane.get('current_task_id') or '-'}"
        )
        lines.append(
            f"title={_compact_title(lane.get('current_task_title'), max_len=96)} "
            f"fsm={lane.get('fsm_state') or '-'} task_age={_fmt_age(_coerce_int_or_none(lane.get('current_task_age_seconds')))} "
            f"blocker={lane.get('blocker_status') or '-'}"
        )
        lines.append(
            f"heartbeat={lane.get('last_heartbeat_status') or '-'} "
            f"heartbeat_age={_fmt_age(_coerce_int_or_none(lane.get('last_heartbeat_age_seconds')))} "
            f"reason={lane.get('lane_process_reason') or '-'}"
        )
        progress_checkin = _dict_view(lane.get("last_progress_checkin"))
        active_signal = _dict_view(lane.get("active_signal"))
        lines.append(
            f"progress_checkin={lane.get('progress_checkin_status') or '-'} "
            f"checkin_age={_fmt_age(_coerce_int_or_none(lane.get('last_progress_checkin_age_seconds')))} "
            f"summary={progress_checkin.get('summary') or '-'}"
        )
        lines.append(
            f"task_signal={active_signal.get('signal') or '-'} "
            f"severity={active_signal.get('severity') or '-'} "
            f"action={active_signal.get('recommended_action') or '-'} "
            f"summary={active_signal.get('summary') or '-'}"
        )
        coordinator = _dict_view(lane.get("last_coordinator_decision"))
        lifecycle = _dict_view(lane.get("worker_lifecycle"))
        lines.append(
            f"coordinator={coordinator.get('decision') or '-'} "
            f"lifecycle={lifecycle.get('action') or '-'} "
            f"role_progress={_progress_text(lane.get('role_progress_percent'))}"
        )

        role_totals = _dict_view(lane.get("role_task_totals"))
        lines.append(
            "role queue: "
            f"todo={role_totals.get('todo', 0)} in_progress={role_totals.get('in_progress', 0)} "
            f"review={role_totals.get('review', 0)} blocked={role_totals.get('blocked', 0)} "
            f"done={role_totals.get('done', 0)} canceled={role_totals.get('canceled', 0)}"
        )

        lines.append("recent activity:")
        recent_events = _dict_list(lane.get("why_active"))
        if recent_events:
            for event in recent_events[:6]:
                lines.append(f"- {_compact_recent_event(event)}")
        else:
            lines.append("- none")

        result_lines = _monitor_result_lines(lane)
        active_command_lines = _monitor_active_command_lines(lane)
        lines.append("active command:")
        if active_command_lines:
            lines.extend(active_command_lines)
        else:
            lines.append("- none")

        lines.append("latest result context:")
        if result_lines:
            lines.extend(result_lines)
        else:
            lines.append("- none")

        lines.append("open tasks:")
        role_tasks = _focus_task_items(task_items, {role})
        if role_tasks:
            for item in role_tasks[:6]:
                lines.append(f"- {_monitor_task_line(item)}")
        else:
            lines.append("- none")

        lines.append(f"live log: {_display_path(paths, _log_path_for_role(paths, role))}")
        lines.append(f"cycle artifacts root: {_display_path(paths, paths.cycles_dir / role)}")

    return "\n".join(lines)


def _collect_role_stats(events: list[dict[str, Any]], recent_events: int) -> dict[str, dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    open_cycles: dict[str, tuple[str, datetime]] = {}

    for event in events:
        role = str(event.get("role") or "")
        if not role:
            continue
        stat = stats.setdefault(role, _empty_role_stat())

        ts_raw = event.get("timestamp")
        if not isinstance(ts_raw, str):
            continue
        ts = parse_utc(ts_raw)
        event_type = str(event.get("event_type") or "")
        data_raw = event.get("data")
        data: dict[str, Any] = data_raw if isinstance(data_raw, dict) else {}
        status = data.get("status")
        status_text = str(status) if status is not None else None
        reason = data.get("reason")
        reason_text = str(reason) if reason is not None else None
        to_state = data.get("to")
        to_state_text = str(to_state) if to_state is not None else None
        actor = data.get("actor")
        actor_text = str(actor) if actor is not None else None
        decision = data.get("decision")
        decision_text = str(decision) if decision is not None else None
        target_role = data.get("target_role")
        target_role_text = str(target_role) if target_role is not None else None
        source = data.get("source")
        source_text = str(source) if source is not None else None
        priority = data.get("priority")
        priority_text = str(priority) if priority is not None else None
        requested_by = data.get("requested_by")
        requested_by_text = str(requested_by) if requested_by is not None else None
        parent_task_id = data.get("parent_task_id")
        parent_task_id_text = str(parent_task_id) if parent_task_id is not None else None
        followup_task_id = data.get("followup_task_id")
        followup_task_id_text = str(followup_task_id) if followup_task_id is not None else None
        title = data.get("title")
        title_text = str(title) if title is not None else None
        summary = data.get("summary")
        summary_text = str(summary) if summary is not None else None
        detail = data.get("detail")
        detail_text = str(detail) if detail is not None else None
        next_step = data.get("next_step")
        next_step_text = str(next_step) if next_step is not None else None
        progress_kind = data.get("kind")
        progress_kind_text = str(progress_kind) if progress_kind is not None else None
        progress_percent = data.get("percent")
        signal_name = data.get("signal")
        signal_name_text = str(signal_name) if signal_name is not None else None
        severity = data.get("severity")
        severity_text = str(severity) if severity is not None else None
        recommended_action = data.get("recommended_action")
        recommended_action_text = str(recommended_action) if recommended_action is not None else None
        old_pid = data.get("old_pid")
        new_pid = data.get("new_pid")
        lifecycle_action = _lifecycle_action_from_reason(reason_text) if event_type == "restart_reason" else None
        task_id = event.get("task_id")

        stat["last_event"] = {
            "timestamp": ts,
            "event_type": event_type,
            "task_id": task_id,
            "status": status_text,
            "reason": reason_text,
            "to_state": to_state_text,
            "actor": actor_text,
            "decision": decision_text,
            "target_role": target_role_text,
            "source": source_text,
            "priority": priority_text,
            "requested_by": requested_by_text,
            "parent_task_id": parent_task_id_text,
            "followup_task_id": followup_task_id_text,
            "title": title_text,
            "summary": summary_text,
            "detail": detail_text,
            "next_step": next_step_text,
            "kind": progress_kind_text,
            "percent": progress_percent,
            "signal": signal_name_text,
            "severity": severity_text,
            "recommended_action": recommended_action_text,
            "old_pid": old_pid,
            "new_pid": new_pid,
            "lifecycle_action": lifecycle_action,
        }

        event_summary = {
            "timestamp": ts_raw,
            "event_type": event_type,
            "task_id": task_id,
            "status": status_text,
            "reason": reason_text,
            "to_state": to_state_text,
            "actor": actor_text,
            "decision": decision_text,
            "target_role": target_role_text,
            "source": source_text,
            "priority": priority_text,
            "requested_by": requested_by_text,
            "parent_task_id": parent_task_id_text,
            "followup_task_id": followup_task_id_text,
            "title": title_text,
            "summary": summary_text,
            "detail": detail_text,
            "next_step": next_step_text,
            "kind": progress_kind_text,
            "percent": progress_percent,
            "signal": signal_name_text,
            "severity": severity_text,
            "recommended_action": recommended_action_text,
            "old_pid": old_pid,
            "new_pid": new_pid,
            "lifecycle_action": lifecycle_action,
        }

        if event_type == "heartbeat":
            previous_status = stat.get("last_heartbeat_status")
            previous_task = stat.get("last_heartbeat_task_id")
            stat["last_heartbeat"] = ts
            stat["last_heartbeat_status"] = status_text
            stat["last_heartbeat_task_id"] = task_id
            if previous_status != status_text or previous_task != task_id:
                _append_recent(stat, "recent_key_events", event_summary, recent_events)
        elif event_type == "work_result":
            stat["last_work_result"] = event.get("data")
            _append_recent(stat, "recent_key_events", event_summary, recent_events)
        elif event_type == "test_result":
            stat["last_test_result"] = event.get("data")
            _append_recent(stat, "recent_key_events", event_summary, recent_events)
        elif event_type == "push_result":
            stat["last_push_result"] = event.get("data")
            _append_recent(stat, "recent_key_events", event_summary, recent_events)
        elif event_type == "progress_checkin":
            stat["last_progress_checkin"] = event.get("data")
            _append_recent(stat, "recent_key_events", event_summary, recent_events)
        elif event_type == "task_signal":
            stat["last_task_signal"] = event.get("data")
            _append_recent(stat, "recent_key_events", event_summary, recent_events)
        elif event_type == "restart_reason":
            stat["last_lifecycle_event"] = {
                "timestamp": ts,
                "event_type": event_type,
                "task_id": task_id,
                "status": status_text,
                "reason": reason_text,
                "to_state": to_state_text,
                "actor": actor_text,
                "decision": decision_text,
                "target_role": target_role_text,
                "old_pid": old_pid,
                "new_pid": new_pid,
                "lifecycle_action": lifecycle_action,
            }
            _append_recent(stat, "recent_key_events", event_summary, recent_events)
        elif event_type == "worker_cycle_start":
            cycle_id = str(event.get("cycle_id") or "")
            if cycle_id:
                open_cycles[role] = (cycle_id, ts)
                stat["open_cycle"] = open_cycles[role]
            _append_recent(stat, "recent_key_events", event_summary, recent_events)
        elif event_type == "worker_cycle_finish":
            cycle_id = str(event.get("cycle_id") or "")
            open_cycle = open_cycles.get(role)
            if open_cycle and open_cycle[0] == cycle_id:
                open_cycles.pop(role, None)
                stat["open_cycle"] = None
            _append_recent(stat, "recent_key_events", event_summary, recent_events)
        elif event_type != "heartbeat":
            _append_recent(stat, "recent_key_events", event_summary, recent_events)

        if _is_coordinator_decision_event(event_type=event_type, actor=actor_text):
            stat["last_coordinator_decision"] = {
                "timestamp": ts,
                "event_type": event_type,
                "task_id": task_id,
                "decision": _coordinator_decision_label(
                    event_type=event_type,
                    decision_text=decision_text,
                    to_state_text=to_state_text,
                ),
                "reason": reason_text,
                "to_state": to_state_text,
                "actor": actor_text,
                "target_role": target_role_text,
            }

        _append_recent(stat, "recent_events", event_summary, recent_events)

    return stats


def _find_current_task(tasks: list[dict[str, Any]], role: str) -> dict[str, Any] | None:
    return current_assigned_task(tasks, role)


def _snapshot_role_names(
    *,
    paths: TeamPaths,
    configured_roles: list[str],
    role_stats: dict[str, dict[str, Any]],
    worker_registry: dict[str, Any],
) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()

    def add(role: Any) -> None:
        if not isinstance(role, str):
            return
        normalized = role.strip()
        if not normalized or normalized in seen:
            return
        seen.add(normalized)
        ordered.append(normalized)

    for role in configured_roles:
        add(role)

    discovered_roles = set(role_stats.keys()) | set(worker_registry.keys()) | _roles_from_pid_files(paths)
    for role in SYSTEM_RUNTIME_ROLES:
        if role in discovered_roles:
            add(role)

    for role in sorted(discovered_roles):
        add(role)
    return ordered


def _roles_from_pid_files(paths: TeamPaths) -> set[str]:
    roles: set[str] = set()
    if not paths.pids_dir.exists():
        return roles
    for pid_file in paths.pids_dir.glob("*.pid"):
        stem = pid_file.stem.strip()
        if not stem:
            continue
        if stem.startswith("worker_"):
            stem = stem[len("worker_") :]
        if stem:
            roles.add(stem)
    return roles


def _empty_role_stat() -> dict[str, Any]:
    return {
        "last_heartbeat": None,
        "last_heartbeat_status": None,
        "last_heartbeat_task_id": None,
        "last_work_result": None,
        "last_test_result": None,
        "last_push_result": None,
        "last_progress_checkin": None,
        "last_task_signal": None,
        "last_event": None,
        "recent_events": [],
        "recent_key_events": [],
        "open_cycle": None,
        "last_lifecycle_event": None,
        "last_coordinator_decision": None,
    }


def _fmt_dt(value: datetime | None) -> str:
    if value is None:
        return "-"
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _age_seconds(now: datetime, ts: datetime | None) -> int | None:
    if ts is None:
        return None
    seconds = int((now - ts).total_seconds())
    if seconds < 0:
        return 0
    return seconds


def _fmt_age(value: int | None) -> str:
    if value is None:
        return "-"
    return f"{value}s"


def _blocker_status(now: datetime, blocker: Any) -> tuple[str, int | None]:
    if not isinstance(blocker, dict):
        return "clear", None
    raised_raw = blocker.get("raised_at")
    if not isinstance(raised_raw, str):
        return "blocked", None
    try:
        raised = parse_utc(raised_raw)
    except Exception:
        return "blocked", None
    return "blocked", _age_seconds(now, raised)


def _extract_pid(payload: Any) -> int | None:
    if not isinstance(payload, dict):
        return None
    pid_raw = payload.get("pid")
    if isinstance(pid_raw, int):
        return pid_raw
    if isinstance(pid_raw, str) and pid_raw.strip():
        try:
            return int(pid_raw)
        except ValueError:
            return None
    return None


def _worker_launch_info(now: datetime, payload: Any) -> tuple[datetime | None, int | None]:
    if not isinstance(payload, dict):
        return None, None
    launched_raw = payload.get("launched_at_epoch")
    if launched_raw is None:
        return None, None
    try:
        launched_epoch = float(launched_raw)
    except Exception:
        return None, None
    if launched_epoch <= 0:
        return None, None
    launched = datetime.fromtimestamp(launched_epoch, tz=UTC)
    return launched, _age_seconds(now, launched)


def _resolve_role_pid(
    *,
    paths: TeamPaths,
    role: str,
    worker_payload: Any,
    configured_role_set: set[str],
) -> tuple[int | None, Path | None]:
    pid = _extract_pid(worker_payload)
    if pid is not None:
        return pid, None

    candidates: list[Path] = []
    if role in configured_role_set:
        candidates.append(paths.pids_dir / f"worker_{role}.pid")
    candidates.append(paths.pids_dir / f"{role}.pid")

    for pid_file in candidates:
        pid = read_pid_file(pid_file)
        if pid is not None:
            return pid, pid_file
    return None, None


def _role_launch_info(now: datetime, payload: Any, pid_file: Path | None) -> tuple[datetime | None, int | None]:
    launched_at, launch_age = _worker_launch_info(now, payload)
    if launched_at is not None:
        return launched_at, launch_age
    if pid_file is None:
        return None, None
    if not pid_file.exists():
        return None, None
    try:
        launched = datetime.fromtimestamp(pid_file.stat().st_mtime, tz=UTC)
    except Exception:
        return None, None
    return launched, _age_seconds(now, launched)


def _active_command_context(
    *,
    paths: TeamPaths,
    role: str,
    open_cycle: Any,
    now: datetime,
) -> dict[str, Any] | None:
    cycle_id = _open_cycle_id(open_cycle)
    if cycle_id is None:
        return None

    cycle_dir = paths.cycle_dir(role=role, cycle_id=cycle_id)
    metadata_path, metadata = _find_running_command_metadata(cycle_dir)
    if metadata_path is None or metadata is None:
        return None

    phase = _string_or_none(metadata.get("phase")) or metadata_path.stem
    artifacts = _normalize_artifact_refs(
        paths=paths,
        role=role,
        cycle_id=cycle_id,
        phase=phase,
        artifacts_raw=metadata.get("artifacts"),
    )
    transcript_tail = _tail_from_artifact(paths, artifacts.get("transcript_path"))
    metadata_tail = _compact_tail_text(metadata.get("output_tail"))
    output_tail = transcript_tail or metadata_tail
    started_at = _parse_optional_utc(metadata.get("started_at"))

    return {
        "phase": phase,
        "status": _string_or_none(metadata.get("status")) or "running",
        "command": _string_or_none(metadata.get("command")),
        "started_at": _fmt_dt(started_at),
        "age_seconds": _age_seconds(now, started_at),
        "heartbeat_status": _string_or_none(metadata.get("heartbeat_status")),
        "output_tail": output_tail,
        "artifacts": artifacts,
    }


def _inspection_refs(
    *,
    paths: TeamPaths,
    role: str,
    open_cycle: Any,
    active_command: dict[str, Any] | None,
    results: tuple[Any, ...],
) -> dict[str, Any]:
    cycle_id = _open_cycle_id(open_cycle)
    refs: dict[str, Any] = {
        "source": "lane_default",
        "phase": None,
        "live_log_path": _display_path(paths, _log_path_for_role(paths, role)),
        "cycle_root_path": _display_path(paths, paths.cycles_dir / role),
        "cycle_dir": _display_path(paths, paths.cycle_dir(role=role, cycle_id=cycle_id)) if cycle_id else None,
        "cycle_manifest_path": (
            _display_path(paths, paths.cycle_dir(role=role, cycle_id=cycle_id) / "cycle.json") if cycle_id else None
        ),
        "transcript_path": None,
        "metadata_path": None,
        "stdin_path": None,
    }

    active_command_data = _dict_view(active_command)
    active_artifacts = _dict_view(active_command_data.get("artifacts"))
    if active_artifacts:
        refs["source"] = "active_command"
        refs["phase"] = _string_or_none(active_command_data.get("phase")) or _string_or_none(active_artifacts.get("phase"))
        _merge_artifact_refs(refs, active_artifacts)
        return refs

    for source_name, result in zip(("push_result", "test_result", "work_result"), results, strict=False):
        if not isinstance(result, dict):
            continue
        artifacts = result.get("artifacts")
        if not isinstance(artifacts, dict):
            continue
        refs["source"] = source_name
        refs["phase"] = _string_or_none(artifacts.get("phase"))
        _merge_artifact_refs(refs, artifacts)
        return refs

    return refs


def _merge_artifact_refs(refs: dict[str, Any], artifacts: dict[str, Any]) -> None:
    for key in (
        "live_log_path",
        "cycle_root_path",
        "cycle_dir",
        "cycle_manifest_path",
        "transcript_path",
        "metadata_path",
        "stdin_path",
    ):
        value = _string_or_none(artifacts.get(key))
        if value is not None:
            refs[key] = value


def _find_running_command_metadata(cycle_dir: Path) -> tuple[Path | None, dict[str, Any] | None]:
    if not cycle_dir.exists():
        return None, None

    candidates: list[tuple[datetime, str, Path, dict[str, Any]]] = []
    for metadata_path in cycle_dir.glob("*.json"):
        if metadata_path.name == "cycle.json":
            continue
        metadata = _load_json_object(metadata_path)
        if metadata is None:
            continue
        status = _string_or_none(metadata.get("status"))
        if status != "running":
            continue
        started_at = _parse_optional_utc(metadata.get("started_at"))
        if started_at is None:
            try:
                started_at = datetime.fromtimestamp(metadata_path.stat().st_mtime, tz=UTC)
            except Exception:
                started_at = datetime(1970, 1, 1, tzinfo=UTC)
        candidates.append((started_at, metadata_path.name, metadata_path, metadata))

    if not candidates:
        return None, None

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    _started_at, _name, metadata_path, metadata = candidates[0]
    return metadata_path, metadata


def _load_json_object(path: Path) -> dict[str, Any] | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except Exception:
        return None
    try:
        loaded = json.loads(raw)
    except Exception:
        return None
    if not isinstance(loaded, dict):
        return None
    return loaded


def _normalize_artifact_refs(
    *,
    paths: TeamPaths,
    role: str,
    cycle_id: str,
    phase: str,
    artifacts_raw: Any,
) -> dict[str, Any]:
    cycle_dir = paths.cycle_dir(role=role, cycle_id=cycle_id)
    refs: dict[str, Any] = {
        "phase": phase,
        "live_log_path": _display_path(paths, _log_path_for_role(paths, role)),
        "cycle_dir": _display_path(paths, cycle_dir),
        "cycle_manifest_path": _display_path(paths, cycle_dir / "cycle.json"),
        "transcript_path": _display_path(paths, cycle_dir / f"{phase}.log"),
        "metadata_path": _display_path(paths, cycle_dir / f"{phase}.json"),
        "stdin_path": None,
    }

    if not isinstance(artifacts_raw, dict):
        return refs

    for key in ("phase", "live_log_path", "cycle_dir", "cycle_manifest_path", "transcript_path", "metadata_path", "stdin_path"):
        value = _string_or_none(artifacts_raw.get(key))
        if value is not None:
            refs[key] = value
    return refs


def _tail_from_artifact(paths: TeamPaths, display_path: Any) -> str | None:
    resolved = _resolve_artifact_path(paths, display_path)
    if resolved is None:
        return None
    return _read_text_tail(resolved)


def _resolve_artifact_path(paths: TeamPaths, display_path: Any) -> Path | None:
    normalized = _string_or_none(display_path)
    if normalized is None:
        return None
    candidate = Path(normalized)
    if not candidate.is_absolute():
        candidate = paths.root / candidate
    return candidate


def _read_text_tail(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return None

    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            offset = max(0, size - ACTIVE_COMMAND_FILE_READ_BYTES)
            handle.seek(offset)
            if offset > 0:
                handle.readline()
            tail = handle.read()
    except Exception:
        return None

    return _compact_tail_text(tail.decode("utf-8", errors="replace"))


def _compact_tail_text(value: Any) -> str | None:
    text = _string_or_none(value)
    if text is None:
        return None
    compact = text.strip()
    if not compact:
        return None
    if len(compact) <= ACTIVE_COMMAND_OUTPUT_TAIL_CHARS:
        return compact
    return compact[-ACTIVE_COMMAND_OUTPUT_TAIL_CHARS:]


def _parse_optional_utc(value: Any) -> datetime | None:
    normalized = _string_or_none(value)
    if normalized is None:
        return None
    try:
        return parse_utc(normalized)
    except Exception:
        return None


def _open_cycle_id(open_cycle: Any) -> str | None:
    if not isinstance(open_cycle, tuple) or not open_cycle:
        return None
    cycle_id = _string_or_none(open_cycle[0])
    return cycle_id


def _string_or_none(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not normalized:
        return None
    return normalized


def _dict_view(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return cast(dict[str, Any], value)


def _dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [cast(dict[str, Any], item) for item in value if isinstance(item, dict)]


def _count_state(tasks: list[dict[str, Any]], state: str) -> int:
    return sum(1 for task in tasks if task.get("state") == state)


def _compact_result(result: dict[str, Any]) -> str:
    status = result.get("status")
    rc = result.get("returncode")
    duration = result.get("duration_seconds")
    parts = [f"status={status}"]
    if rc is not None:
        parts.append(f"rc={rc}")
    if duration is not None:
        parts.append(f"duration={duration}s")
    reason = result.get("reason")
    if reason:
        parts.append(f"reason={reason}")
    return " ".join(parts)


def _append_recent(stat: dict[str, Any], key: str, item: dict[str, Any], limit: int) -> None:
    cap = max(1, int(limit))
    recent = stat.setdefault(key, [])
    recent.append(item)
    if len(recent) > cap:
        stat[key] = recent[-cap:]


def _task_age(now: datetime, task: dict[str, Any] | None) -> tuple[datetime | None, int | None]:
    if not isinstance(task, dict):
        return None, None
    updated_raw = task.get("updated_at")
    if not isinstance(updated_raw, str):
        return None, None
    try:
        updated = parse_utc(updated_raw)
    except Exception:
        return None, None
    return updated, _age_seconds(now, updated)


def _lifecycle_action_from_reason(reason: Any) -> str | None:
    if not isinstance(reason, str) or not reason.strip():
        return None
    normalized = reason.strip().lower()
    if normalized == "parked_idle":
        return "parked"
    if normalized in {"spawn_for_assigned_task", "initial_start"}:
        return "spawned"
    if normalized == "startup_no_resume":
        return "startup"
    if normalized == "runtime_shutdown":
        return "stopped"
    if normalized in {"process_exited", "heartbeat_timeout", "cycle_timeout"}:
        return "restarted"
    return "restarted"


def _is_coordinator_decision_event(*, event_type: str, actor: str | None) -> bool:
    if actor != "coordinator":
        return False
    return event_type in {"assignment", "reassign", "fsm_transition", "coordinator_decision"}


def _coordinator_decision_label(*, event_type: str, decision_text: str | None, to_state_text: str | None) -> str:
    if decision_text and decision_text.strip():
        return decision_text.strip()
    if event_type == "assignment":
        return "assign"
    if event_type == "reassign":
        return "reassign"
    if event_type == "fsm_transition":
        if to_state_text and to_state_text.strip():
            return f"transition_to_{to_state_text.strip().lower()}"
        return "transition"
    return event_type or "decision"


def _task_entry(task: dict[str, Any] | None, key: str) -> dict[str, Any] | None:
    if not isinstance(task, dict):
        return None
    entry = task.get(key)
    return dict(entry) if isinstance(entry, dict) else None


def _entry_timestamp(entry: dict[str, Any] | None) -> datetime | None:
    if not isinstance(entry, dict):
        return None
    raw = entry.get("timestamp")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return parse_utc(raw)
    except Exception:
        return None


def _entry_age(now: datetime, entry: dict[str, Any] | None) -> int | None:
    return _age_seconds(now, _entry_timestamp(entry))


def _entry_for_open_cycle(
    entry: dict[str, Any] | None,
    open_cycle: tuple[str, datetime] | None,
) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    if not isinstance(open_cycle, tuple) or len(open_cycle) < 2:
        return entry
    entry_ts = _entry_timestamp(entry)
    cycle_started_at = open_cycle[1]
    if entry_ts is None or entry_ts < cycle_started_at:
        return None
    return entry


def _signal_requires_input(signal_payload: dict[str, Any] | None) -> bool:
    if not isinstance(signal_payload, dict):
        return False
    recommended_action = str(signal_payload.get("recommended_action") or "").strip().lower()
    severity = str(signal_payload.get("severity") or "").strip().lower()
    if recommended_action in {"review_soon", "stop_and_block"}:
        return True
    return severity in {"warning", "critical"}


def _active_signal(
    *,
    task_state: str,
    current_cycle_signal: dict[str, Any] | None,
    current_cycle_progress_checkin: dict[str, Any] | None,
    last_task_signal: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if task_state == "blocked":
        return last_task_signal if _signal_requires_input(last_task_signal) else None
    if task_state != "in_progress":
        return None
    if not _signal_requires_input(current_cycle_signal):
        return None
    signal_ts = _entry_timestamp(current_cycle_signal)
    progress_ts = _entry_timestamp(current_cycle_progress_checkin)
    if signal_ts is not None and progress_ts is not None and progress_ts > signal_ts:
        return None
    return current_cycle_signal


def _progress_checkin_health(
    *,
    now: datetime,
    task_state: str,
    open_cycle: tuple[str, datetime] | None,
    progress_checkin: dict[str, Any] | None,
    stale_seconds: int,
    start_grace_seconds: int,
) -> tuple[str, str]:
    if task_state != "in_progress" or open_cycle is None:
        return "not_applicable", "no active execution"
    checkin_ts = _entry_timestamp(progress_checkin)
    if checkin_ts is None:
        open_cycle_age = _age_seconds(now, open_cycle[1])
        first_checkin_grace = max(start_grace_seconds, min(60, max(30, stale_seconds // 2)))
        if open_cycle_age is not None and open_cycle_age <= first_checkin_grace:
            return "startup_grace", "waiting for first progress check-in"
        return "missing", "no progress check-in observed for the active cycle"
    checkin_age = _age_seconds(now, checkin_ts)
    if checkin_age is None:
        return "missing", "progress check-in timestamp missing"
    if checkin_age > stale_seconds:
        return "stale", f"progress check-in overdue ({checkin_age}s > {stale_seconds}s)"
    if checkin_age > max(60, stale_seconds // 2):
        return "aging", "progress check-in aging"
    return "fresh", "recent progress check-in recorded"


def _attention(
    *,
    lane_process_state: str,
    task_state: str,
    blocker_status: str,
    heartbeat_age: int | None,
    heartbeat_timeout_seconds: int,
    heartbeat_status: Any,
    active_signal: dict[str, Any] | None,
    progress_checkin_status: str,
    progress_checkin_reason: str,
) -> tuple[str, str]:
    if active_signal is not None:
        severity = str(active_signal.get("severity") or "warning").strip().lower()
        signal_name = str(active_signal.get("signal") or "needs_decision").strip().lower()
        summary = str(active_signal.get("summary") or "").strip()
        signal_reason = f"agent signaled {signal_name}"
        if summary:
            signal_reason = f"{signal_reason}: {summary}"
        if severity == "critical":
            return "critical", signal_reason
        if severity == "warning":
            return "warning", signal_reason
        if severity == "watch":
            return "watch", signal_reason
        return "info", signal_reason
    if blocker_status == "blocked":
        return "critical", "task blocker raised"
    if lane_process_state == "offline":
        return "critical", "lane process offline"
    if lane_process_state == "starting":
        return "info", "worker startup grace period"
    if lane_process_state == "stalled":
        return "warning", f"heartbeat exceeded timeout ({heartbeat_timeout_seconds}s)"
    if task_state == "blocked":
        return "warning", "task state blocked"
    if progress_checkin_status in {"missing", "stale"}:
        return "warning", progress_checkin_reason
    if progress_checkin_status == "aging":
        return "watch", progress_checkin_reason
    if progress_checkin_status == "startup_grace":
        return "info", progress_checkin_reason
    if lane_process_state == "parked":
        return "info", "worker parked (idle on-demand lane)"
    if heartbeat_status == "awaiting_review" or task_state == "review":
        return "info", "awaiting human review"
    if heartbeat_age is None:
        return "warning", "heartbeat not observed"
    if heartbeat_age > max(5, heartbeat_timeout_seconds // 2):
        return "watch", "heartbeat aging"
    return "ok", "healthy"


def viewer_status_for_lane(
    *,
    lane_process_state: str,
    task_state: str,
    heartbeat_status: Any,
    active_signal: dict[str, Any] | None = None,
) -> str:
    normalized_lane_state = str(lane_process_state or "idle").strip().lower()
    normalized_task_state = str(task_state or "idle").strip().lower()
    task_runtime = _viewer_status_from_task_state(normalized_task_state)
    heartbeat_runtime = _viewer_status_from_heartbeat(heartbeat_status)

    if normalized_lane_state == "offline":
        return "offline"
    if normalized_lane_state == "stalled":
        return "needs_input"
    if task_runtime == "blocked":
        return "blocked"
    if _signal_requires_input(active_signal):
        return "needs_input"
    if heartbeat_runtime == "needs_input":
        return "needs_input"
    if normalized_lane_state == "starting":
        return "active" if normalized_task_state == "in_progress" else "idle"
    if normalized_lane_state == "parked":
        return "idle"
    if heartbeat_runtime in {"testing", "review", "blocked", "done", "idle", "offline", "needs_input"}:
        return heartbeat_runtime

    if heartbeat_runtime == "active" and task_runtime == "idle":
        return "active"
    return task_runtime


def _viewer_status_from_heartbeat(status: Any) -> str | None:
    if not isinstance(status, str):
        return None
    normalized = status.strip().lower()
    if normalized in {"", "-"}:
        return None
    if normalized in {"idle", "sleeping"}:
        return "idle"
    if normalized in {"awaiting_review", "review"}:
        return "review"
    if normalized == "blocked":
        return "blocked"
    if normalized == "needs_input":
        return "needs_input"
    if normalized == "executing_test_gate":
        return "testing"
    if normalized in {"done", "completed"}:
        return "done"
    if normalized in {"offline", "down"}:
        return "offline"
    return "active"


def _viewer_status_from_task_state(task_state: str) -> str:
    if task_state in {"", "todo", "idle", "canceled"}:
        return "idle"
    if task_state == "in_progress":
        return "active"
    if task_state == "review":
        return "review"
    if task_state == "blocked":
        return "blocked"
    if task_state == "done":
        return "done"
    return "active"


def _progress_percent(total: int, complete: int) -> float:
    if total <= 0:
        return 0.0
    ratio = (complete / total) * 100.0
    return round(ratio, 1)


def _roles_section(lanes: list[dict[str, Any]]) -> dict[str, Any]:
    by_process_state = {
        "active": 0,
        "parked": 0,
        "starting": 0,
        "stalled": 0,
        "offline": 0,
    }
    by_attention_level = {
        "ok": 0,
        "info": 0,
        "watch": 0,
        "warning": 0,
        "critical": 0,
    }
    configured = 0
    workers = 0
    system = 0

    for lane in lanes:
        if bool(lane.get("is_configured_role")):
            configured += 1
        if str(lane.get("role_kind") or "worker") == "system":
            system += 1
        else:
            workers += 1

        process_state = str(lane.get("lane_process_state") or "")
        if process_state in by_process_state:
            by_process_state[process_state] += 1

        attention_level = str(lane.get("attention_level") or "")
        if attention_level in by_attention_level:
            by_attention_level[attention_level] += 1

    return {
        "total": len(lanes),
        "configured": configured,
        "workers": workers,
        "system": system,
        "unconfigured_runtime": len(lanes) - configured,
        "by_process_state": by_process_state,
        "by_attention_level": by_attention_level,
        "items": lanes,
    }


def _task_items(now: datetime, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    active_states = {"todo", "in_progress", "review", "blocked"}
    items: list[dict[str, Any]] = []

    for task in tasks:
        state = str(task.get("state") or "todo")
        if state not in active_states:
            continue

        blocker = task.get("blocker")
        blocker_status, blocker_age = _blocker_status(now, blocker)
        task_updated_at, task_age = _task_age(now, task)
        blocker_raised_at = blocker.get("raised_at") if isinstance(blocker, dict) else None
        review_evidence = task.get("review_evidence")
        review_evidence_count = len(review_evidence) if isinstance(review_evidence, list) else 0
        intake_raw = task.get("intake")
        intake = intake_raw if isinstance(intake_raw, dict) else {}
        roadmap_refs_raw = intake.get("roadmap_refs")
        roadmap_refs = [str(ref) for ref in roadmap_refs_raw if isinstance(ref, str)] if isinstance(roadmap_refs_raw, list) else []

        items.append(
            {
                "id": task.get("id"),
                "title": task.get("title"),
                "role": task.get("role"),
                "assigned_role": task.get("assigned_role"),
                "state": state,
                "updated_at": _fmt_dt(task_updated_at),
                "age_seconds": task_age,
                "blocker_status": blocker_status,
                "blocker_reason": blocker.get("reason") if isinstance(blocker, dict) else None,
                "blocker_raised_at": blocker_raised_at,
                "blocker_age_seconds": blocker_age,
                "review_evidence_count": review_evidence_count,
                "intake_source": str(intake.get("source") or "manual"),
                "intake_priority": str(intake.get("priority") or "normal"),
                "intake_reason": intake.get("reason"),
                "requested_by": intake.get("requested_by"),
                "parent_task_id": intake.get("parent_task_id"),
                "roadmap_refs": roadmap_refs,
                "verification_profile": task_verification_profile(task),
                "last_landing_result": _task_entry(task, "last_landing_result"),
            }
        )

    items.sort(key=_task_sort_key)
    return items


def _task_sort_key(task: dict[str, Any]) -> tuple[int, int, int, str]:
    priority = {
        "blocked": 0,
        "in_progress": 1,
        "review": 2,
        "todo": 3,
    }
    intake_priority = {
        "urgent": 0,
        "high": 1,
        "normal": 2,
        "low": 3,
    }
    state = str(task.get("state") or "")
    task_priority = str(task.get("intake_priority") or "normal").strip().lower()
    age_seconds = _coerce_int(task.get("age_seconds"))
    task_id = str(task.get("id") or "")
    return priority.get(state, 99), intake_priority.get(task_priority, 99), -age_seconds, task_id


def _blockers_section(task_items: list[dict[str, Any]]) -> dict[str, Any]:
    blocked_items = [
        item
        for item in task_items
        if item.get("blocker_status") == "blocked" or item.get("state") == "blocked"
    ]
    oldest_age_seconds = max((_coerce_int(item.get("blocker_age_seconds")) for item in blocked_items), default=0)
    return {
        "count": len(blocked_items),
        "oldest_age_seconds": oldest_age_seconds if blocked_items else None,
        "items": blocked_items,
    }


def _attention_section(lanes: list[dict[str, Any]]) -> dict[str, Any]:
    by_level = {
        "critical": 0,
        "warning": 0,
        "watch": 0,
        "info": 0,
    }
    items = [
        dict(lane)
        for lane in lanes
        if str(lane.get("attention_level") or "ok").strip().lower() != "ok"
    ]
    items.sort(key=_monitor_lane_sort_key)

    for item in items:
        level = str(item.get("attention_level") or "").strip().lower()
        if level in by_level:
            by_level[level] += 1

    highest_level = "ok"
    for level in ("critical", "warning", "watch", "info"):
        if by_level[level] > 0:
            highest_level = level
            break

    return {
        "count": len(items),
        "highest_level": highest_level,
        "by_level": by_level,
        "items": items,
    }


def _recent_activity(now: datetime, *, role_stats: dict[str, dict[str, Any]], limit: int) -> dict[str, Any]:
    cap = max(1, int(limit))
    items: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()

    for role, stat in role_stats.items():
        recent_raw = stat.get("recent_key_events") or stat.get("recent_events") or []
        if not isinstance(recent_raw, list):
            continue
        for event in recent_raw:
            if not isinstance(event, dict):
                continue
            dedupe_key = (
                role,
                event.get("timestamp"),
                event.get("event_type"),
                event.get("task_id"),
                event.get("status"),
                event.get("reason"),
                event.get("decision"),
                event.get("source"),
                event.get("priority"),
                event.get("parent_task_id"),
                event.get("followup_task_id"),
                event.get("summary"),
                event.get("signal"),
                event.get("lifecycle_action"),
            )
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)

            ts_raw = event.get("timestamp")
            event_ts: datetime | None = None
            if isinstance(ts_raw, str) and ts_raw:
                try:
                    event_ts = parse_utc(ts_raw)
                except Exception:
                    event_ts = None

            event_summary = dict(event)
            items.append(
                {
                    "timestamp": ts_raw if isinstance(ts_raw, str) and ts_raw else "-",
                    "age_seconds": _age_seconds(now, event_ts),
                    "role": role,
                    "event_type": event.get("event_type"),
                    "task_id": event.get("task_id"),
                    "status": event.get("status"),
                    "reason": event.get("reason"),
                    "to_state": event.get("to_state"),
                    "actor": event.get("actor"),
                    "decision": event.get("decision"),
                    "target_role": event.get("target_role"),
                    "source": event.get("source"),
                    "priority": event.get("priority"),
                    "parent_task_id": event.get("parent_task_id"),
                    "followup_task_id": event.get("followup_task_id"),
                    "title": event.get("title"),
                    "summary_text": event.get("summary"),
                    "detail": event.get("detail"),
                    "next_step": event.get("next_step"),
                    "kind": event.get("kind"),
                    "percent": event.get("percent"),
                    "signal": event.get("signal"),
                    "severity": event.get("severity"),
                    "recommended_action": event.get("recommended_action"),
                    "lifecycle_action": event.get("lifecycle_action"),
                    "summary": _compact_recent_event(event_summary),
                }
            )

    def sort_key(item: dict[str, Any]) -> tuple[datetime, str, str]:
        timestamp = item.get("timestamp")
        if isinstance(timestamp, str):
            try:
                parsed = parse_utc(timestamp)
            except Exception:
                parsed = datetime(1970, 1, 1, tzinfo=UTC)
        else:
            parsed = datetime(1970, 1, 1, tzinfo=UTC)
        return parsed, str(item.get("role") or ""), str(item.get("event_type") or "")

    items.sort(key=sort_key, reverse=True)
    return {
        "limit": cap,
        "items": items[:cap],
    }


def _operator_activity(
    now: datetime,
    *,
    tasks: list[dict[str, Any]],
    role_stats: dict[str, dict[str, Any]],
    limit: int,
) -> dict[str, Any]:
    cap = max(1, int(limit))
    items: list[dict[str, Any]] = []
    counts = {
        "feedback_intake": 0,
        "task_injected": 0,
    }
    task_lookup = {
        str(task.get("id")): task
        for task in tasks
        if isinstance(task, dict) and _string_or_none(task.get("id"))
    }
    seen: set[tuple[Any, ...]] = set()

    for role, stat in role_stats.items():
        recent_raw = stat.get("recent_key_events") or stat.get("recent_events") or []
        if not isinstance(recent_raw, list):
            continue
        for event in recent_raw:
            if not isinstance(event, dict):
                continue
            event_type = str(event.get("event_type") or "")
            if event_type not in counts:
                continue

            dedupe_key = (
                role,
                event.get("timestamp"),
                event_type,
                event.get("task_id"),
                event.get("followup_task_id"),
                event.get("reason"),
                event.get("source"),
                event.get("priority"),
            )
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)

            timestamp = _string_or_none(event.get("timestamp")) or "-"
            event_ts = _parse_optional_utc(timestamp)
            task_id = _string_or_none(event.get("task_id"))
            followup_task_id = _string_or_none(event.get("followup_task_id"))
            task = task_lookup.get(task_id or "")
            followup_task = task_lookup.get(followup_task_id or "")
            counts[event_type] += 1

            items.append(
                {
                    "timestamp": timestamp,
                    "age_seconds": _age_seconds(now, event_ts),
                    "role": role,
                    "event_type": event_type,
                    "task_id": task_id,
                    "task_title": task.get("title") if isinstance(task, dict) else event.get("title"),
                    "task_state": task.get("state") if isinstance(task, dict) else None,
                    "assigned_role": task.get("assigned_role") if isinstance(task, dict) else None,
                    "reason": event.get("reason"),
                    "actor": event.get("actor") or event.get("requested_by"),
                    "source": event.get("source"),
                    "priority": event.get("priority"),
                    "parent_task_id": event.get("parent_task_id"),
                    "followup_task_id": followup_task_id,
                    "followup_state": followup_task.get("state") if isinstance(followup_task, dict) else None,
                    "followup_assigned_role": followup_task.get("assigned_role") if isinstance(followup_task, dict) else None,
                    "target_role": event.get("target_role") or (followup_task.get("role") if isinstance(followup_task, dict) else None),
                    "summary": _operator_activity_summary(event, task=task, followup_task=followup_task),
                }
            )

    items.sort(
        key=lambda item: (
            _parse_optional_utc(item.get("timestamp")) or datetime(1970, 1, 1, tzinfo=UTC),
            str(item.get("role") or ""),
            str(item.get("event_type") or ""),
        ),
        reverse=True,
    )

    latest_timestamp = items[0]["timestamp"] if items else None
    return {
        "count": len(items),
        "limit": cap,
        "latest_timestamp": latest_timestamp,
        "by_event_type": counts,
        "items": items[:cap],
    }


def _stale_workers_section(lanes: list[dict[str, Any]]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for lane in lanes:
        if str(lane.get("lane_process_state") or "") != "stalled":
            continue
        items.append(
            {
                "role": lane.get("role"),
                "role_kind": lane.get("role_kind"),
                "pid": lane.get("pid"),
                "current_task_id": lane.get("current_task_id"),
                "current_task_title": lane.get("current_task_title"),
                "fsm_state": lane.get("fsm_state"),
                "lane_process_state": lane.get("lane_process_state"),
                "lane_process_reason": lane.get("lane_process_reason"),
                "last_heartbeat": lane.get("last_heartbeat"),
                "last_heartbeat_age_seconds": lane.get("last_heartbeat_age_seconds"),
                "attention_level": lane.get("attention_level"),
                "attention_reason": lane.get("attention_reason"),
            }
        )

    oldest_age_seconds = max((_coerce_int(item.get("last_heartbeat_age_seconds")) for item in items), default=0)
    return {
        "count": len(items),
        "oldest_age_seconds": oldest_age_seconds if items else None,
        "items": items,
    }


def _health_section(
    *,
    lanes: list[dict[str, Any]],
    roles_section: dict[str, Any],
    tasks_section: dict[str, Any],
    blockers_section: dict[str, Any],
    stale_workers_section: dict[str, Any],
) -> dict[str, Any]:
    signals: list[dict[str, Any]] = []
    task_items_raw = tasks_section.get("items")
    task_items: list[dict[str, Any]] = task_items_raw if isinstance(task_items_raw, list) else []

    blocker_items_raw = blockers_section.get("items")
    blocker_items: list[dict[str, Any]] = blocker_items_raw if isinstance(blocker_items_raw, list) else []
    if blocker_items:
        signals.append(
            _health_signal(
                signal_id="blocked_tasks",
                level="critical",
                count=len(blocker_items),
                summary=_count_summary(len(blocker_items), "blocked task"),
                roles=_task_roles(blocker_items),
                task_ids=_task_ids(blocker_items),
            )
        )

    offline_lanes = [lane for lane in lanes if str(lane.get("lane_process_state") or "") == "offline"]
    if offline_lanes:
        signals.append(
            _health_signal(
                signal_id="offline_roles",
                level="critical",
                count=len(offline_lanes),
                summary=_count_summary(len(offline_lanes), "lane offline", "lanes offline"),
                roles=_lane_roles(offline_lanes),
                task_ids=_lane_task_ids(offline_lanes),
            )
        )

    stale_items_raw = stale_workers_section.get("items")
    stale_items: list[dict[str, Any]] = stale_items_raw if isinstance(stale_items_raw, list) else []
    if stale_items:
        signals.append(
            _health_signal(
                signal_id="stale_workers",
                level="warning",
                count=len(stale_items),
                summary=_count_summary(len(stale_items), "stale worker heartbeat", "stale worker heartbeats"),
                roles=_task_roles(stale_items, role_key="role"),
                task_ids=_task_ids(stale_items, task_id_key="current_task_id"),
            )
        )

    watch_lanes = [lane for lane in lanes if str(lane.get("attention_level") or "") == "watch"]
    if watch_lanes:
        signals.append(
            _health_signal(
                signal_id="aging_heartbeats",
                level="watch",
                count=len(watch_lanes),
                summary=_count_summary(
                    len(watch_lanes),
                    "lane with aging heartbeat",
                    "lanes with aging heartbeats",
                ),
                roles=_lane_roles(watch_lanes),
                task_ids=_lane_task_ids(watch_lanes),
            )
        )

    signal_lanes = [lane for lane in lanes if isinstance(lane.get("active_signal"), dict)]
    if signal_lanes:
        signal_level = "warning"
        if any(str(_dict_view(lane.get("active_signal")).get("severity") or "") == "critical" for lane in signal_lanes):
            signal_level = "critical"
        elif any(str(_dict_view(lane.get("active_signal")).get("severity") or "") == "watch" for lane in signal_lanes):
            signal_level = "watch"
        signals.append(
            _health_signal(
                signal_id="agent_signals",
                level=signal_level,
                count=len(signal_lanes),
                summary=_count_summary(
                    len(signal_lanes),
                    "lane requesting operator input",
                    "lanes requesting operator input",
                ),
                roles=_lane_roles(signal_lanes),
                task_ids=_lane_task_ids(signal_lanes),
            )
        )

    stale_checkin_lanes = [
        lane
        for lane in lanes
        if str(lane.get("progress_checkin_status") or "") in {"missing", "stale"}
    ]
    if stale_checkin_lanes:
        signals.append(
            _health_signal(
                signal_id="stale_checkins",
                level="warning",
                count=len(stale_checkin_lanes),
                summary=_count_summary(
                    len(stale_checkin_lanes),
                    "lane missing progress check-in",
                    "lanes missing progress check-ins",
                ),
                roles=_lane_roles(stale_checkin_lanes),
                task_ids=_lane_task_ids(stale_checkin_lanes),
            )
        )

    review_tasks = [item for item in task_items if str(item.get("state") or "") == "review"]
    if review_tasks:
        signals.append(
            _health_signal(
                signal_id="review_queue",
                level="info",
                count=len(review_tasks),
                summary=_count_summary(len(review_tasks), "task awaiting review", "tasks awaiting review"),
                roles=_task_roles(review_tasks),
                task_ids=_task_ids(review_tasks),
            )
        )

    parked_lanes = [lane for lane in lanes if str(lane.get("lane_process_state") or "") == "parked"]
    if parked_lanes:
        signals.append(
            _health_signal(
                signal_id="parked_lanes",
                level="info",
                count=len(parked_lanes),
                summary=_count_summary(len(parked_lanes), "on-demand lane parked", "on-demand lanes parked"),
                roles=_lane_roles(parked_lanes),
                task_ids=_lane_task_ids(parked_lanes),
            )
        )

    starting_lanes = [lane for lane in lanes if str(lane.get("lane_process_state") or "") == "starting"]
    if starting_lanes:
        signals.append(
            _health_signal(
                signal_id="starting_lanes",
                level="info",
                count=len(starting_lanes),
                summary=_count_summary(len(starting_lanes), "worker starting", "workers starting"),
                roles=_lane_roles(starting_lanes),
                task_ids=_lane_task_ids(starting_lanes),
            )
        )

    if not signals:
        signals = [
            _health_signal(
                signal_id="healthy",
                level="ok",
                count=0,
                summary="no blockers, stale workers, or offline lanes",
                roles=[],
                task_ids=[],
            )
        ]

    signal_counts = {
        "ok": 0,
        "info": 0,
        "watch": 0,
        "warning": 0,
        "critical": 0,
    }
    for signal in signals:
        level = str(signal.get("level") or "")
        if level in signal_counts:
            signal_counts[level] += 1

    level = max(signals, key=_signal_priority).get("level", "ok")
    summaries = [str(signal.get("summary") or "").strip() for signal in signals if str(signal.get("summary") or "").strip()]
    summary = "; ".join(summaries[:3]) if summaries else "no notable signals"

    return {
        "level": level,
        "summary": summary,
        "signal_counts": signal_counts,
        "attention_counts": roles_section.get("by_attention_level", {}),
        "process_counts": roles_section.get("by_process_state", {}),
        "signals": signals,
    }


def _health_signal(
    *,
    signal_id: str,
    level: str,
    count: int,
    summary: str,
    roles: list[str],
    task_ids: list[str],
) -> dict[str, Any]:
    return {
        "id": signal_id,
        "level": level,
        "count": count,
        "summary": summary,
        "roles": roles,
        "task_ids": task_ids,
    }


def _signal_priority(signal: dict[str, Any]) -> int:
    order = {
        "ok": 0,
        "info": 1,
        "watch": 2,
        "warning": 3,
        "critical": 4,
    }
    return order.get(str(signal.get("level") or "ok"), 0)


def _task_roles(items: list[dict[str, Any]], *, role_key: str = "assigned_role") -> list[str]:
    roles: set[str] = set()
    for item in items:
        role = item.get(role_key) or item.get("role")
        if isinstance(role, str) and role.strip():
            roles.add(role.strip())
    return sorted(roles)


def _lane_roles(lanes: list[dict[str, Any]]) -> list[str]:
    roles: set[str] = set()
    for lane in lanes:
        role = lane.get("role")
        if isinstance(role, str) and role.strip():
            roles.add(role.strip())
    return sorted(roles)


def _task_ids(items: list[dict[str, Any]], *, task_id_key: str = "id") -> list[str]:
    task_ids: set[str] = set()
    for item in items:
        task_id = item.get(task_id_key)
        if isinstance(task_id, str) and task_id.strip() and task_id != "-":
            task_ids.add(task_id.strip())
    return sorted(task_ids)


def _lane_task_ids(lanes: list[dict[str, Any]]) -> list[str]:
    task_ids: set[str] = set()
    for lane in lanes:
        task_id = lane.get("current_task_id")
        if isinstance(task_id, str) and task_id.strip() and task_id != "-":
            task_ids.add(task_id.strip())
    return sorted(task_ids)


def _count_summary(count: int, singular: str, plural: str | None = None) -> str:
    if count == 1:
        return f"1 {singular}"
    return f"{count} {plural or singular + 's'}"


def _role_totals(tasks: list[dict[str, Any]], configured_roles: list[str]) -> dict[str, dict[str, int]]:
    role_names = {role for role in configured_roles if role}
    for task in tasks:
        role = task.get("role")
        if isinstance(role, str) and role:
            role_names.add(role)

    states = ("todo", "in_progress", "review", "blocked", "done", "canceled")
    output: dict[str, dict[str, int]] = {}
    for role in sorted(role_names):
        role_tasks = [task for task in tasks if task.get("role") == role]
        role_counts = {state: sum(1 for task in role_tasks if task.get("state") == state) for state in states}
        role_counts["total"] = len(role_tasks)
        output[role] = role_counts
    return output


def _role_progress_percent(counts: dict[str, Any]) -> float:
    total = _coerce_int(counts.get("total"))
    complete = _coerce_int(counts.get("done")) + _coerce_int(counts.get("canceled"))
    return _progress_percent(total, complete)


def _role_task_status(counts: dict[str, Any]) -> dict[str, int]:
    todo = _coerce_int(counts.get("todo"))
    in_progress = _coerce_int(counts.get("in_progress"))
    review = _coerce_int(counts.get("review"))
    blocked = _coerce_int(counts.get("blocked"))
    done = _coerce_int(counts.get("done"))
    canceled = _coerce_int(counts.get("canceled"))
    total = _coerce_int(counts.get("total"))
    return {
        "todo": todo,
        "in_progress": in_progress,
        "review": review,
        "blocked": blocked,
        "done": done,
        "canceled": canceled,
        "total": total,
        "backlog": todo + in_progress,
        "in_flight": in_progress + review + blocked,
        "complete": done + canceled,
    }


def _role_task_status_text(status: dict[str, Any]) -> str:
    return (
        f"backlog={_coerce_int(status.get('backlog'))} "
        f"in_flight={_coerce_int(status.get('in_flight'))} "
        f"complete={_coerce_int(status.get('complete'))}/{_coerce_int(status.get('total'))}"
    )


def _coerce_int(value: Any) -> int:
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except Exception:
        return 0


def _coerce_int_or_none(value: Any) -> int | None:
    if value in (None, "", "-"):
        return None
    try:
        return int(value)
    except Exception:
        return None


def _progress_text(value: Any) -> str:
    if isinstance(value, (int, float)):
        return f"{float(value):.1f}%"
    return "-"


def _normalize_focus_roles(roles: list[str] | None) -> list[str]:
    if not roles:
        return []
    ordered: list[str] = []
    seen: set[str] = set()
    for role in roles:
        normalized = str(role or "").strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        ordered.append(normalized)
    return ordered


def _display_path(paths: TeamPaths, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(paths.root))
    except ValueError:
        return str(path.resolve())


def _log_path_for_role(paths: TeamPaths, role: str) -> Path:
    if role in {"coordinator", "supervisor", "viewer"}:
        return paths.logs_dir / f"{role}.log"
    return paths.logs_dir / f"worker-{role}.log"


def _monitor_lane_sort_key(lane: dict[str, Any]) -> tuple[int, int, int, str]:
    attention_order = {
        "critical": 0,
        "warning": 1,
        "watch": 2,
        "info": 3,
        "ok": 4,
    }
    status_order = {
        "needs_input": 0,
        "blocked": 1,
        "offline": 2,
        "active": 3,
        "testing": 4,
        "review": 5,
        "done": 6,
        "idle": 7,
    }
    viewer_status = str(lane.get("viewer_status") or "idle")
    task_age = -_coerce_int(lane.get("current_task_age_seconds"))
    return (
        attention_order.get(str(lane.get("attention_level") or "ok"), 99),
        status_order.get(viewer_status, 99),
        task_age,
        str(lane.get("role") or ""),
    )


def _lane_needs_focus(lane: dict[str, Any]) -> bool:
    attention = str(lane.get("attention_level") or "ok")
    status = str(lane.get("viewer_status") or "idle")
    if attention != "ok":
        return True
    return status in {"active", "testing", "review", "blocked", "needs_input", "offline"}


def _monitor_lane_line(lane: dict[str, Any]) -> str:
    task_title = _compact_title(lane.get("current_task_title"), max_len=52)
    heartbeat_age = _fmt_age(_coerce_int_or_none(lane.get("last_heartbeat_age_seconds")))
    checkin_age = _fmt_age(_coerce_int_or_none(lane.get("last_progress_checkin_age_seconds")))
    parts = [
        f"{lane.get('role') or '-'} status={lane.get('viewer_status') or '-'} "
        f"attention={lane.get('attention_level') or '-'} task={lane.get('current_task_id') or '-'} "
        f"title={task_title} lane={lane.get('lane_process_state') or '-'} "
        f"task_exec={lane.get('task_execution_state') or '-'} heartbeat_age={heartbeat_age} "
        f"checkin_age={checkin_age}"
    ]
    active_signal = lane.get("active_signal")
    if isinstance(active_signal, dict):
        parts.append(
            f"signal={active_signal.get('signal') or '-'}:{active_signal.get('severity') or '-'}"
        )
    active_command = lane.get("active_command")
    if isinstance(active_command, dict):
        phase = _compact_inline(active_command.get("phase"), max_len=18)
        command = _compact_inline(active_command.get("command"), max_len=48)
        if phase != "-" or command != "-":
            parts.append(f"active={phase}")
            if command != "-":
                parts.append(f"cmd={command}")
    return " ".join(parts)


def _monitor_recent_activity_line(item: dict[str, Any]) -> str:
    age = _fmt_age(_coerce_int_or_none(item.get("age_seconds")))
    summary = _compact_title(item.get("summary"), max_len=120)
    return f"{age} {item.get('role') or '-'} {summary}"


def _focus_task_items(task_items: Any, focus_roles: set[str]) -> list[dict[str, Any]]:
    if not isinstance(task_items, list):
        return []
    items: list[dict[str, Any]] = []
    for item in task_items:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        assigned_role = item.get("assigned_role")
        if role in focus_roles or assigned_role in focus_roles:
            items.append(item)
    return items


def _monitor_task_line(item: dict[str, Any]) -> str:
    age = _fmt_age(_coerce_int_or_none(item.get("age_seconds")))
    blocker = item.get("blocker_reason")
    suffix = f" blocker={blocker}" if blocker else ""
    return (
        f"{item.get('id') or '-'} state={item.get('state') or '-'} role={item.get('role') or '-'} "
        f"assigned={item.get('assigned_role') or '-'} age={age} "
        f"title={_compact_title(item.get('title'), max_len=64)}{suffix}"
    )


def _monitor_result_lines(lane: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for label, key in (("work", "last_work_result"), ("test", "last_test_result"), ("push", "last_push_result")):
        result = lane.get(key)
        if not isinstance(result, dict):
            continue
        parts = [f"- {label}: {_compact_result(result)}"]
        command = _compact_inline(result.get("command"), max_len=96)
        if command != "-":
            parts.append(f"cmd={command}")
        output_tail = _compact_inline(result.get("output_tail"), max_len=132)
        if output_tail != "-":
            parts.append(f"tail={output_tail}")
        artifacts = result.get("artifacts")
        if isinstance(artifacts, dict):
            transcript = _compact_inline(artifacts.get("transcript_path"), max_len=104)
            metadata = _compact_inline(artifacts.get("metadata_path"), max_len=104)
            manifest = _compact_inline(artifacts.get("cycle_manifest_path"), max_len=104)
            stdin_path = _compact_inline(artifacts.get("stdin_path"), max_len=104)
            if transcript != "-":
                parts.append(f"transcript={transcript}")
            if metadata != "-":
                parts.append(f"meta={metadata}")
            if manifest != "-":
                parts.append(f"manifest={manifest}")
            if stdin_path != "-":
                parts.append(f"stdin={stdin_path}")
        lines.append(" ".join(parts))
    return lines


def _monitor_active_command_lines(lane: dict[str, Any]) -> list[str]:
    active_command = lane.get("active_command")
    if not isinstance(active_command, dict):
        return []

    parts = ["- running"]
    status = _compact_inline(active_command.get("status"), max_len=20)
    phase = _compact_inline(active_command.get("phase"), max_len=20)
    age = _fmt_age(_coerce_int_or_none(active_command.get("age_seconds")))
    if status != "-":
        parts.append(f"status={status}")
    if phase != "-":
        parts.append(f"phase={phase}")
    if age != "-":
        parts.append(f"age={age}")
    command = _compact_inline(active_command.get("command"), max_len=112)
    if command != "-":
        parts.append(f"cmd={command}")
    output_tail = _compact_inline(active_command.get("output_tail"), max_len=160)
    if output_tail != "-":
        parts.append(f"tail={output_tail}")

    artifacts = active_command.get("artifacts")
    if isinstance(artifacts, dict):
        transcript = _compact_inline(artifacts.get("transcript_path"), max_len=104)
        metadata = _compact_inline(artifacts.get("metadata_path"), max_len=104)
        manifest = _compact_inline(artifacts.get("cycle_manifest_path"), max_len=104)
        live_log = _compact_inline(artifacts.get("live_log_path"), max_len=104)
        stdin_path = _compact_inline(artifacts.get("stdin_path"), max_len=104)
        if transcript != "-":
            parts.append(f"transcript={transcript}")
        if metadata != "-":
            parts.append(f"meta={metadata}")
        if manifest != "-":
            parts.append(f"manifest={manifest}")
        if live_log != "-":
            parts.append(f"live={live_log}")
        if stdin_path != "-":
            parts.append(f"stdin={stdin_path}")
    return [" ".join(parts)]


def _compact_active_command(active_command: dict[str, Any]) -> str:
    if not active_command:
        return "-"
    parts: list[str] = []
    status = _compact_inline(active_command.get("status"), max_len=20)
    phase = _compact_inline(active_command.get("phase"), max_len=20)
    age = _fmt_age(_coerce_int_or_none(active_command.get("age_seconds")))
    command = _compact_inline(active_command.get("command"), max_len=88)
    output_tail = _compact_inline(active_command.get("output_tail"), max_len=120)
    if status != "-":
        parts.append(f"status={status}")
    if phase != "-":
        parts.append(f"phase={phase}")
    if age != "-":
        parts.append(f"age={age}")
    if command != "-":
        parts.append(f"cmd={command}")
    if output_tail != "-":
        parts.append(f"tail={output_tail}")
    return " ".join(parts) if parts else "-"


def _compact_inspection_refs(inspection_refs: dict[str, Any]) -> str:
    if not inspection_refs:
        return "-"
    parts: list[str] = []
    source = _compact_inline(inspection_refs.get("source"), max_len=20)
    phase = _compact_inline(inspection_refs.get("phase"), max_len=20)
    transcript = _compact_inline(inspection_refs.get("transcript_path"), max_len=92)
    metadata = _compact_inline(inspection_refs.get("metadata_path"), max_len=92)
    manifest = _compact_inline(inspection_refs.get("cycle_manifest_path"), max_len=92)
    live_log = _compact_inline(inspection_refs.get("live_log_path"), max_len=92)
    cycle_root = _compact_inline(inspection_refs.get("cycle_root_path"), max_len=92)
    if source != "-":
        parts.append(f"source={source}")
    if phase != "-":
        parts.append(f"phase={phase}")
    if live_log != "-":
        parts.append(f"log={live_log}")
    if transcript != "-":
        parts.append(f"transcript={transcript}")
    if metadata != "-":
        parts.append(f"meta={metadata}")
    if manifest != "-":
        parts.append(f"manifest={manifest}")
    if cycle_root != "-":
        parts.append(f"cycles={cycle_root}")
    return " ".join(parts) if parts else "-"


def _compact_inline(value: Any, *, max_len: int = 120) -> str:
    if not isinstance(value, str) or not value.strip():
        return "-"
    text = " ".join(value.split())
    if len(text) <= max_len:
        return text
    return f"{text[: max_len - 3]}..."


def _compact_title(value: Any, *, max_len: int = 72) -> str:
    if not isinstance(value, str) or not value.strip():
        return "-"
    text = value.strip()
    if len(text) <= max_len:
        return text
    return f"{text[: max_len - 3]}..."


def _fmt_value(value: Any) -> str:
    if value in (None, ""):
        return "-"
    return str(value)


def _operator_activity_summary(
    event: dict[str, Any],
    *,
    task: dict[str, Any] | None,
    followup_task: dict[str, Any] | None,
) -> str:
    event_type = str(event.get("event_type") or "")
    actor = _compact_inline(event.get("actor") or event.get("requested_by"), max_len=24)
    reason = _compact_inline(event.get("reason"), max_len=72)
    priority = _compact_inline(event.get("priority"), max_len=16)
    source = _compact_inline(event.get("source"), max_len=24)
    task_id = _compact_inline(event.get("task_id"), max_len=18)
    followup_task_id = _compact_inline(event.get("followup_task_id"), max_len=18)

    if event_type == "feedback_intake":
        target_role = _compact_inline(
            event.get("target_role") or (followup_task.get("role") if isinstance(followup_task, dict) else None),
            max_len=18,
        )
        followup_state = _compact_inline(
            followup_task.get("state") if isinstance(followup_task, dict) else None,
            max_len=16,
        )
        parts = [f"{actor} feedback on {task_id}"]
        if reason != "-":
            parts.append(f"reason={reason}")
        if followup_task_id != "-":
            parts.append(f"follow-up={followup_task_id}")
        if target_role != "-":
            parts.append(f"role={target_role}")
        if followup_state != "-":
            parts.append(f"state={followup_state}")
        if priority != "-":
            parts.append(f"priority={priority}")
        return " ".join(parts)

    title = _compact_title(
        event.get("title") or (task.get("title") if isinstance(task, dict) else None),
        max_len=48,
    )
    task_state = _compact_inline(task.get("state") if isinstance(task, dict) else None, max_len=16)
    assigned_role = _compact_inline(task.get("assigned_role") if isinstance(task, dict) else None, max_len=18)
    parent_task_id = _compact_inline(event.get("parent_task_id"), max_len=18)
    parts = [f"{actor} injected {task_id}"]
    if title != "-":
        parts.append(f"title={title}")
    if source != "-":
        parts.append(f"source={source}")
    if priority != "-":
        parts.append(f"priority={priority}")
    if task_state != "-":
        parts.append(f"state={task_state}")
    if assigned_role != "-":
        parts.append(f"assigned={assigned_role}")
    if parent_task_id != "-":
        parts.append(f"parent={parent_task_id}")
    return " ".join(parts)


def _compact_recent_event(event: Any) -> str:
    if not isinstance(event, dict):
        return "(invalid event)"
    parts = [
        str(event.get("timestamp") or "-"),
        str(event.get("event_type") or "-"),
        f"task={event.get('task_id') or '-'}",
    ]
    status = event.get("status")
    if status not in (None, ""):
        parts.append(f"status={status}")
    to_state = event.get("to_state")
    if to_state not in (None, ""):
        parts.append(f"to={to_state}")
    reason = event.get("reason")
    if reason not in (None, ""):
        parts.append(f"reason={reason}")
    actor = event.get("actor")
    if actor not in (None, ""):
        parts.append(f"actor={actor}")
    decision = event.get("decision")
    if decision not in (None, ""):
        parts.append(f"decision={decision}")
    target_role = event.get("target_role")
    if target_role not in (None, ""):
        parts.append(f"target={target_role}")
    source = event.get("source")
    if source not in (None, ""):
        parts.append(f"source={source}")
    priority = event.get("priority")
    if priority not in (None, ""):
        parts.append(f"priority={priority}")
    parent_task_id = event.get("parent_task_id")
    if parent_task_id not in (None, ""):
        parts.append(f"parent={parent_task_id}")
    followup_task_id = event.get("followup_task_id")
    if followup_task_id not in (None, ""):
        parts.append(f"followup={followup_task_id}")
    kind = event.get("kind")
    if kind not in (None, ""):
        parts.append(f"kind={kind}")
    percent = event.get("percent")
    if percent not in (None, ""):
        parts.append(f"percent={percent}")
    summary = event.get("summary")
    if summary not in (None, ""):
        parts.append(f"summary={summary}")
    next_step = event.get("next_step")
    if next_step not in (None, ""):
        parts.append(f"next={next_step}")
    signal = event.get("signal")
    if signal not in (None, ""):
        parts.append(f"signal={signal}")
    severity = event.get("severity")
    if severity not in (None, ""):
        parts.append(f"severity={severity}")
    recommended_action = event.get("recommended_action")
    if recommended_action not in (None, ""):
        parts.append(f"action={recommended_action}")
    lifecycle_action = event.get("lifecycle_action")
    if lifecycle_action not in (None, ""):
        parts.append(f"lifecycle={lifecycle_action}")
    old_pid = event.get("old_pid")
    if old_pid not in (None, ""):
        parts.append(f"old_pid={old_pid}")
    new_pid = event.get("new_pid")
    if new_pid not in (None, ""):
        parts.append(f"new_pid={new_pid}")
    return " ".join(parts)
