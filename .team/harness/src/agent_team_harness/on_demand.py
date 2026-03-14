from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .tasks import task_priority_rank

ACTIVE_ASSIGNED_TASK_STATES = frozenset({"todo", "in_progress", "review", "blocked"})
BLOCKING_ASSIGNED_TASK_STATES = frozenset({"todo", "in_progress", "blocked"})
EXECUTABLE_ASSIGNED_TASK_STATES = frozenset({"todo", "in_progress"})

_ACTIVE_TASK_PRIORITY = {
    "in_progress": 0,
    "todo": 1,
    "review": 2,
    "blocked": 3,
}


def current_assigned_task(tasks: Iterable[dict[str, Any]], role: str) -> dict[str, Any] | None:
    candidates = [
        task
        for task in tasks
        if task.get("role") == role
        and task.get("assigned_role") == role
        and _task_state(task) in ACTIVE_ASSIGNED_TASK_STATES
    ]
    if not candidates:
        return None
    candidates.sort(key=_active_task_sort_key)
    return candidates[0]


def current_blocking_assigned_task(tasks: Iterable[dict[str, Any]], role: str) -> dict[str, Any] | None:
    candidates = [
        task
        for task in tasks
        if task.get("role") == role
        and task.get("assigned_role") == role
        and _task_state(task) in BLOCKING_ASSIGNED_TASK_STATES
    ]
    if not candidates:
        return None
    candidates.sort(key=_active_task_sort_key)
    return candidates[0]


def next_unassigned_todo_task(tasks: Iterable[dict[str, Any]], role: str) -> dict[str, Any] | None:
    candidates = [
        task
        for task in tasks
        if task.get("role") == role
        and _task_state(task) == "todo"
        and task.get("assigned_role") in (None, "")
    ]
    if not candidates:
        return None
    candidates.sort(key=_task_order_key)
    return candidates[0]


def pending_unassigned_todo_count(tasks: Iterable[dict[str, Any]], role: str) -> int:
    return sum(
        1
        for task in tasks
        if task.get("role") == role
        and _task_state(task) == "todo"
        and task.get("assigned_role") in (None, "")
    )


def role_needs_worker(tasks: Iterable[dict[str, Any]], role: str, worker_lifecycle: str) -> bool:
    if worker_lifecycle.strip().lower() == "always_on":
        return True
    task = current_assigned_task(tasks, role)
    if task is None:
        return False
    return _task_state(task) in EXECUTABLE_ASSIGNED_TASK_STATES


def task_claim_required(task: dict[str, Any] | None, role: str) -> bool:
    if not isinstance(task, dict):
        return False
    return task.get("assigned_role") == role and _task_state(task) == "todo"


def is_executable_task_state(task_state: str) -> bool:
    return task_state.strip().lower() in EXECUTABLE_ASSIGNED_TASK_STATES


def _task_state(task: dict[str, Any]) -> str:
    return str(task.get("state") or "").strip().lower()


def _active_task_sort_key(task: dict[str, Any]) -> tuple[int, str, str, str]:
    state = _task_state(task)
    return (
        _ACTIVE_TASK_PRIORITY.get(state, 99),
        str(task.get("created_at") or ""),
        str(task.get("id") or ""),
        str(task.get("updated_at") or ""),
    )


def _task_order_key(task: dict[str, Any]) -> tuple[int, str, str, str]:
    return (
        task_priority_rank(task),
        str(task.get("created_at") or ""),
        str(task.get("id") or ""),
        str(task.get("updated_at") or ""),
    )
