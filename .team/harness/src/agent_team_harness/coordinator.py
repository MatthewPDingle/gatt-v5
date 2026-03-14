from __future__ import annotations

import time
from typing import Any

from .config import TeamConfig
from .events import EventStore
from .on_demand import current_assigned_task, current_blocking_assigned_task, next_unassigned_todo_task, pending_unassigned_todo_count
from .paths import TeamPaths
from .reviews import (
    AGENT_REVIEW_TASK_KIND,
    build_agent_review_task_description,
    build_agent_review_task_title,
    find_open_agent_review_task,
    review_agent_role,
    role_requires_agent_review,
    role_requires_manual_review,
)
from .runtime_utils import remove_pid, stop_requested, write_pid
from .tasks import TaskStore, task_intake_source, task_parent_task_id, task_priority
from .worktrees import reconcile_task_worktrees


def run_coordinator(paths: TeamPaths, config: TeamConfig, *, resume: bool) -> None:
    events = EventStore(paths)
    tasks = TaskStore(paths, events)
    tasks.ensure_exists()
    write_pid(paths, "coordinator", pid=_pid())
    decision_cache: dict[str, tuple[str, str | None, str | None]] = {}

    try:
        if not resume:
            reset_count = tasks.reset_for_no_resume(actor="coordinator")
            events.append(
                "restart_reason",
                role="coordinator",
                task_id=None,
                cycle_id=None,
                data={"reason": "startup_no_resume", "reset_task_count": reset_count},
            )

        while not stop_requested(paths):
            events.append(
                "heartbeat",
                role="coordinator",
                task_id=None,
                cycle_id=None,
                data={"status": "loop"},
            )
            _assign_pending_work(config, tasks, events=events, decision_cache=decision_cache)
            time.sleep(config.timeouts.supervisor_poll_seconds)
    finally:
        remove_pid(paths, "coordinator")


def _assign_pending_work(
    config: TeamConfig,
    tasks: TaskStore,
    *,
    events: EventStore,
    decision_cache: dict[str, tuple[str, str | None, str | None]],
) -> None:
    all_tasks = tasks.list_tasks()
    if _recover_stale_assignments(
        config,
        tasks,
        all_tasks=all_tasks,
        events=events,
        decision_cache=decision_cache,
    ):
        all_tasks = tasks.list_tasks()
    if _process_review_queue(
        tasks.paths,
        config,
        tasks,
        all_tasks=all_tasks,
        events=events,
        decision_cache=decision_cache,
    ):
        all_tasks = tasks.list_tasks()
    reconcile_task_worktrees(tasks.paths, all_tasks)

    for role_cfg in config.roles:
        role = role_cfg.name
        all_tasks = tasks.list_tasks()
        active_task = current_blocking_assigned_task(all_tasks, role)

        unassigned_todo_count = pending_unassigned_todo_count(all_tasks, role)

        if active_task is not None:
            _emit_coordinator_decision(
                events=events,
                decision_cache=decision_cache,
                role=role,
                decision="hold_active_task",
                task_id=str(active_task.get("id") or "") or None,
                reason="role already has active assigned task",
                details={
                    "active_task_state": str(active_task.get("state") or "-"),
                    "pending_unassigned_todo": unassigned_todo_count,
                },
            )
            continue

        candidate = next_unassigned_todo_task(all_tasks, role)

        if candidate is None:
            _emit_coordinator_decision(
                events=events,
                decision_cache=decision_cache,
                role=role,
                decision="hold_no_unassigned_todo",
                task_id=None,
                reason="no unassigned todo task available",
                details={"pending_unassigned_todo": unassigned_todo_count},
            )
            continue

        assigned_reason = "scheduled todo task to idle lane"
        tasks.assign(
            task_id=candidate["id"],
            role=role,
            actor="coordinator",
            reason=assigned_reason,
        )
        _emit_coordinator_decision(
            events=events,
            decision_cache=decision_cache,
            role=role,
            decision="assigned_todo",
            task_id=str(candidate.get("id") or "") or None,
            reason=assigned_reason,
            details={"pending_unassigned_todo": unassigned_todo_count},
        )


def route_injected_task(
    config: TeamConfig,
    tasks: TaskStore,
    *,
    events: EventStore,
    decision_cache: dict[str, tuple[str, str | None, str | None]],
    task_id: str,
    queue_only: bool,
) -> dict[str, Any]:
    task = tasks.get_task(task_id)
    role = str(task.get("role") or "").strip()
    state = str(task.get("state") or "").strip().lower()
    assigned_role = str(task.get("assigned_role") or "").strip()
    valid_roles = {role_cfg.name for role_cfg in config.roles}
    if not role:
        raise ValueError("task role cannot be empty")
    if role not in valid_roles:
        raise ValueError(f"task role is not configured: {role}")
    if state != "todo":
        raise ValueError("only todo tasks can be routed for injection")
    if assigned_role and assigned_role != role:
        raise ValueError(f"task already assigned to a different role: {assigned_role}")
    if assigned_role == role:
        return {
            "task": task,
            "routed_task": task,
            "decision": "already_assigned",
        }

    all_tasks = tasks.list_tasks()
    active_task = current_blocking_assigned_task(all_tasks, role)
    base_details: dict[str, Any] = {
        "injected_priority": task_priority(task),
        "injected_source": task_intake_source(task),
        "parent_task_id": task_parent_task_id(task),
        "pending_unassigned_todo": pending_unassigned_todo_count(all_tasks, role),
    }

    if active_task is not None:
        _emit_coordinator_decision(
            events=events,
            decision_cache=decision_cache,
            role=role,
            decision="queued_injected_task",
            task_id=task_id,
            reason="queued injected task because role already has active assigned task",
            details={
                **base_details,
                "active_task_id": str(active_task.get("id") or "") or None,
                "active_task_state": str(active_task.get("state") or "") or None,
            },
        )
        return {
            "task": tasks.get_task(task_id),
            "routed_task": None,
            "decision": "queued_injected_task",
        }

    if queue_only:
        _emit_coordinator_decision(
            events=events,
            decision_cache=decision_cache,
            role=role,
            decision="queued_injected_task",
            task_id=task_id,
            reason="left injected task queued by operator request",
            details=base_details,
        )
        return {
            "task": tasks.get_task(task_id),
            "routed_task": None,
            "decision": "queued_injected_task",
        }

    routed_task_id = task_id
    routed_is_injected = True
    assigned_reason = f"scheduled injected {task_priority(task)} priority task to idle lane"
    tasks.assign(
        task_id=routed_task_id,
        role=role,
        actor="coordinator",
        reason=assigned_reason,
    )
    _emit_coordinator_decision(
        events=events,
        decision_cache=decision_cache,
        role=role,
        decision="assigned_injected_task" if routed_is_injected else "assigned_todo",
        task_id=routed_task_id,
        reason=assigned_reason,
        details=base_details if routed_is_injected else {"pending_unassigned_todo": base_details["pending_unassigned_todo"]},
    )
    return {
        "task": tasks.get_task(task_id),
        "routed_task": tasks.get_task(routed_task_id),
        "decision": "assigned_injected_task" if routed_is_injected else "assigned_todo",
    }


def _recover_stale_assignments(
    config: TeamConfig,
    tasks: TaskStore,
    *,
    all_tasks: list[dict[str, Any]],
    events: EventStore,
    decision_cache: dict[str, tuple[str, str | None, str | None]],
) -> bool:
    changed = False
    valid_roles = {role_cfg.name for role_cfg in config.roles}

    for task in sorted(all_tasks, key=_task_sort_key):
        state = str(task.get("state") or "").strip().lower()
        assigned_role = str(task.get("assigned_role") or "").strip()
        declared_role = str(task.get("role") or "").strip()
        task_id = str(task.get("id") or "").strip()
        if not task_id or state != "todo" or not assigned_role:
            continue

        reason: str | None = None
        if assigned_role not in valid_roles:
            reason = f"released stale assignment to unknown role '{assigned_role}'"
        elif assigned_role != declared_role:
            reason = (
                f"released stale assignment to '{assigned_role}' because task role is '{declared_role}'"
            )
        if reason is None:
            continue

        tasks.release_assignment(task_id=task_id, actor="coordinator", reason=reason)
        _emit_coordinator_decision(
            events=events,
            decision_cache=decision_cache,
            role=declared_role if declared_role in valid_roles else "coordinator",
            decision="released_stale_assignment",
            task_id=task_id,
            reason=reason,
            details={"declared_role": declared_role or None, "stale_role": assigned_role},
        )
        changed = True

    if changed:
        all_tasks = tasks.list_tasks()

    for role in sorted(valid_roles):
        active_tasks = _active_assigned_tasks_for_role(all_tasks, role)
        if len(active_tasks) <= 1:
            continue

        primary = current_assigned_task(active_tasks, role)
        primary_task_id = str(primary.get("id") or "") if isinstance(primary, dict) else ""

        for task in active_tasks:
            task_id = str(task.get("id") or "").strip()
            if not task_id or task_id == primary_task_id:
                continue

            state = str(task.get("state") or "").strip().lower()
            if state == "in_progress":
                _emit_coordinator_decision(
                    events=events,
                    decision_cache=decision_cache,
                    role=role,
                    decision="duplicate_in_progress_assignment",
                    task_id=task_id,
                    reason="multiple in_progress tasks are assigned to one lane; manual intervention required",
                    details={"primary_task_id": primary_task_id or None},
                )
                continue

            reason = f"released surplus {state or 'active'} assignment; lane already held by {primary_task_id}"
            tasks.release_assignment(
                task_id=task_id,
                actor="coordinator",
                reason=reason,
                only_if_assigned_role=role,
            )
            _emit_coordinator_decision(
                events=events,
                decision_cache=decision_cache,
                role=role,
                decision="released_surplus_assignment",
                task_id=task_id,
                reason=reason,
                details={"primary_task_id": primary_task_id or None, "released_task_state": state or None},
            )
            changed = True

        if changed:
            all_tasks = tasks.list_tasks()

    return changed


def _maybe_auto_accept_review_task(
    config: TeamConfig,
    tasks: TaskStore,
    *,
    events: EventStore,
    decision_cache: dict[str, tuple[str, str | None, str | None]],
    role: str,
    active_task: dict[str, Any] | None,
) -> bool:
    if not isinstance(active_task, dict):
        return False
    if str(active_task.get("state") or "").strip().lower() != "review":
        return False
    if not config.review.auto_accept_on_green:
        return False
    if role_requires_manual_review(config, role):
        return False
    if role_requires_agent_review(config, role):
        return False
    if not _is_green_review_task(active_task):
        return False

    task_id = str(active_task.get("id") or "")
    work_status = _result_status(active_task.get("last_work_result"))
    test_status = _result_status(active_task.get("last_test_result"))
    reason = "auto-accepted green review task"
    evidence = f"coordinator auto-accepted review task; last_work={work_status}; last_test={test_status}"
    completed, landing = tasks.complete_task(
        task_id=task_id,
        actor="coordinator",
        reason=reason,
        evidence=evidence,
        override_no_review=False,
    )
    if str(completed.get("state") or "").strip().lower() != "done":
        _emit_coordinator_decision(
            events=events,
            decision_cache=decision_cache,
            role=role,
            decision="blocked_on_landing",
            task_id=task_id,
            reason=f"auto-accept blocked by landing result: {landing.get('summary') or landing.get('status') or 'unknown'}",
            details={"landing_status": landing.get("status")},
        )
        return True
    _emit_coordinator_decision(
        events=events,
        decision_cache=decision_cache,
        role=role,
            decision="auto_accepted_review",
            task_id=task_id,
            reason=reason,
            details={
                "last_work_status": work_status,
                "last_test_status": test_status,
                "landing_status": landing.get("status"),
            },
        )
    return True
def _is_green_review_task(task: dict[str, Any]) -> bool:
    if _result_status(task.get("last_test_result")) != "pass":
        return False
    last_work_result = task.get("last_work_result")
    if last_work_result is None:
        return True
    return _result_status(last_work_result) == "pass"


def _result_status(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    return str(result.get("status") or "").strip().lower()


def _emit_coordinator_decision(
    *,
    events: EventStore,
    decision_cache: dict[str, tuple[str, str | None, str | None]],
    role: str,
    decision: str,
    task_id: str | None,
    reason: str,
    details: dict[str, Any] | None = None,
) -> None:
    cache_key = (decision, task_id, reason)
    if decision_cache.get(role) == cache_key:
        return

    payload: dict[str, Any] = {
        "actor": "coordinator",
        "decision": decision,
        "reason": reason,
        "target_role": role,
    }
    if details:
        payload.update(details)

    events.append(
        "coordinator_decision",
        role=role,
        task_id=task_id,
        cycle_id=None,
        data=payload,
    )
    if role != "coordinator":
        events.append(
            "coordinator_decision",
            role="coordinator",
            task_id=task_id,
            cycle_id=None,
            data=payload,
        )
    decision_cache[role] = cache_key


def _pid() -> int:
    import os

    return os.getpid()


def _active_assigned_tasks_for_role(tasks: list[dict[str, Any]], role: str) -> list[dict[str, Any]]:
    candidates = [
        task
        for task in tasks
        if task.get("role") == role
        and task.get("assigned_role") == role
        and str(task.get("state") or "").strip().lower() in {"todo", "in_progress", "blocked"}
    ]
    candidates.sort(key=_task_sort_key)
    return candidates


def _process_review_queue(
    paths: TeamPaths,
    config: TeamConfig,
    tasks: TaskStore,
    *,
    all_tasks: list[dict[str, Any]],
    events: EventStore,
    decision_cache: dict[str, tuple[str, str | None, str | None]],
) -> bool:
    changed = False
    reviewer_role = review_agent_role(config)
    review_tasks = [
        task
        for task in sorted(all_tasks, key=_task_sort_key)
        if str(task.get("state") or "").strip().lower() == "review"
    ]
    for task in review_tasks:
        role = str(task.get("role") or "").strip()
        if not role:
            continue
        if _maybe_auto_accept_review_task(
            config,
            tasks,
            events=events,
            decision_cache=decision_cache,
            role=role,
            active_task=task,
        ):
            changed = True
            all_tasks = tasks.list_tasks()
            continue
        if role_requires_agent_review(config, role) and reviewer_role is not None:
            parent_task_id = str(task.get("id") or "").strip()
            existing = find_open_agent_review_task(all_tasks, parent_task_id=parent_task_id, reviewer_role=reviewer_role)
            if existing is not None:
                continue
            review_task = tasks.create_task(
                title=build_agent_review_task_title(task),
                role=reviewer_role,
                description=build_agent_review_task_description(paths=paths, parent_task=task, reviewer_role=reviewer_role),
                actor="coordinator",
                kind=AGENT_REVIEW_TASK_KIND,
                intake_source="manual",
                intake_reason=f"agent review follow-up for {parent_task_id}",
                priority=task_priority(task),
                parent_task_id=parent_task_id,
            )
            _emit_coordinator_decision(
                events=events,
                decision_cache=decision_cache,
                role=role,
                decision="queued_agent_review",
                task_id=parent_task_id,
                reason=f"queued reviewer task {review_task['id']} for review handoff",
                details={"followup_task_id": review_task["id"], "target_role": reviewer_role},
            )
            changed = True
            all_tasks = tasks.list_tasks()
    return changed


def _task_sort_key(task: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(task.get("created_at") or ""),
        str(task.get("id") or ""),
        str(task.get("updated_at") or ""),
    )
