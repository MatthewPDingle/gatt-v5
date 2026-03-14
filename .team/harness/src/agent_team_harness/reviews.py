from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import TeamConfig
from .events import EventStore
from .tasks import TaskStore, task_parent_task_id, task_priority
from .worktrees import task_workspace_root

AGENT_REVIEW_TASK_KIND = "agent_review"
REVIEW_DECISIONS = frozenset({"approve", "rework", "block"})


def review_agent_role(config: TeamConfig) -> str | None:
    value = str(config.review.agent_role or "").strip()
    return value or None


def role_requires_manual_review(config: TeamConfig, role: str) -> bool:
    normalized_role = role.strip().lower()
    return normalized_role in {name.strip().lower() for name in config.review.manual_required_roles}


def role_requires_agent_review(config: TeamConfig, role: str) -> bool:
    normalized_role = role.strip().lower()
    return normalized_role in {name.strip().lower() for name in config.review.agent_required_roles}


def is_agent_review_task(task: dict[str, Any] | None) -> bool:
    if not isinstance(task, dict):
        return False
    return str(task.get("kind") or "").strip().lower() == AGENT_REVIEW_TASK_KIND


def find_open_agent_review_task(
    tasks: list[dict[str, Any]],
    *,
    parent_task_id: str,
    reviewer_role: str,
) -> dict[str, Any] | None:
    candidates = [
        task
        for task in tasks
        if isinstance(task, dict)
        and str(task.get("role") or "").strip() == reviewer_role
        and task_parent_task_id(task) == parent_task_id
        and is_agent_review_task(task)
        and str(task.get("state") or "").strip().lower() not in {"done", "canceled"}
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda task: (str(task.get("created_at") or ""), str(task.get("id") or "")))
    return candidates[0]


def build_agent_review_task_title(parent_task: dict[str, Any]) -> str:
    parent_id = str(parent_task.get("id") or "").strip() or "TASK-UNKNOWN"
    parent_title = str(parent_task.get("title") or "").strip() or "Untitled task"
    return f"Review {parent_id}: {parent_title}"


def build_agent_review_task_description(
    *,
    paths,
    parent_task: dict[str, Any],
    reviewer_role: str,
) -> str:
    parent_id = str(parent_task.get("id") or "").strip() or "TASK-UNKNOWN"
    parent_role = str(parent_task.get("role") or "").strip() or "unknown"
    parent_title = str(parent_task.get("title") or "").strip() or "Untitled task"
    parent_description = str(parent_task.get("description") or "").strip() or "(no parent task description provided)"
    workspace_root = task_workspace_root(paths, parent_id)
    review_evidence = parent_task.get("review_evidence")
    latest_evidence = ""
    if isinstance(review_evidence, list) and review_evidence:
        latest_evidence = str(review_evidence[-1] or "").strip()

    last_work = _result_summary("work", parent_task.get("last_work_result"))
    last_test = _result_summary("test", parent_task.get("last_test_result"))
    last_push = _result_summary("push", parent_task.get("last_push_result"))
    cycle_manifest = _artifact_path(parent_task.get("last_test_result"), "cycle_manifest_path")
    live_log = _artifact_path(parent_task.get("last_test_result"), "live_log_path")

    lines = [
        f"Review the parent task `{parent_id}` for role `{parent_role}` and decide whether to approve, request rework, or block it.",
        "",
        "Review expectations:",
        "- Inspect the parent task workspace and the latest cycle artifacts before deciding.",
        "- Verify the task stayed within scope and that the claimed checks/evidence are coherent.",
        "- Prefer approve only when the evidence is strong enough that the task should land as done.",
        "- If changes are needed, send the parent task back to todo so the originating role can continue from the same worktree.",
        "- If the task is materially unsafe or fundamentally failing, block it with a concrete reason.",
        "",
        "When you decide, record it with:",
        f'./teamctl task review {{this_task_id}} --decision <approve|rework|block> --summary "..." --actor {reviewer_role}',
        "",
        "Parent task context:",
        f"- Parent task: {parent_id}",
        f"- Parent role: {parent_role}",
        f"- Parent title: {parent_title}",
        "- Parent description:",
        parent_description,
        "",
        "Latest execution evidence:",
        f"- Last work: {last_work}",
        f"- Last test: {last_test}",
        f"- Last push: {last_push}",
    ]
    if latest_evidence:
        lines.append(f"- Latest review evidence: {latest_evidence}")
    if workspace_root is not None:
        lines.append(f"- Parent workspace: {workspace_root}")
    if cycle_manifest is not None:
        lines.append(f"- Latest cycle manifest: {cycle_manifest}")
    if live_log is not None:
        lines.append(f"- Latest live log: {live_log}")
    return "\n".join(lines) + "\n"


def apply_review_decision(
    task_store: TaskStore,
    events: EventStore,
    *,
    review_task_id: str,
    decision: str,
    actor: str,
    summary: str,
) -> dict[str, dict[str, Any]]:
    normalized_decision = str(decision or "").strip().lower()
    if normalized_decision not in REVIEW_DECISIONS:
        raise ValueError(f"Unsupported review decision: {decision}")
    normalized_summary = str(summary or "").strip()
    if not normalized_summary:
        raise ValueError("review summary cannot be empty")

    review_task = task_store.get_task(review_task_id)
    if not is_agent_review_task(review_task):
        raise ValueError("task is not an agent review task")

    parent_task_id = task_parent_task_id(review_task)
    if parent_task_id is None:
        raise ValueError("review task does not reference a parent task")

    parent_task = task_store.get_task(parent_task_id)
    parent_state = str(parent_task.get("state") or "").strip().lower()
    if parent_state != "review":
        raise ValueError(f"parent task must be in review state before decision (found {parent_state or '-'})")

    note = f"agent review via {review_task_id}: {normalized_summary}"
    landing: dict[str, Any] | None = None
    if normalized_decision == "approve":
        parent_task, landing = task_store.complete_task(
            task_id=parent_task_id,
            actor=actor,
            reason="agent review approved task",
            evidence=note,
            override_no_review=False,
        )
    elif normalized_decision == "rework":
        parent_task = task_store.transition(
            task_id=parent_task_id,
            to_state="todo",
            actor=actor,
            reason=f"agent review requested rework: {normalized_summary}",
            evidence=None,
            override_no_review=False,
        )
        parent_role = str(parent_task.get("role") or "").strip()
        if parent_role:
            parent_task = task_store.assign(
                task_id=parent_task_id,
                role=parent_role,
                actor=actor,
                reason=f"agent review requested rework via {review_task_id}",
            )
    else:
        parent_task = task_store.transition(
            task_id=parent_task_id,
            to_state="blocked",
            actor=actor,
            reason=f"agent review blocked task: {normalized_summary}",
            evidence=None,
            override_no_review=False,
        )

    review_task = task_store.transition(
        task_id=review_task_id,
        to_state="done",
        actor=actor,
        reason=f"agent review completed: {normalized_decision}",
        evidence=note,
        override_no_review=True,
    )
    events.append(
        "review_decision",
        role=str(review_task.get("role") or ""),
        task_id=review_task_id,
        cycle_id=None,
        data={
            "actor": actor,
            "decision": normalized_decision,
            "summary": normalized_summary,
            "parent_task_id": parent_task_id,
            "parent_role": parent_task.get("role"),
            "parent_state": parent_task.get("state"),
            "landing_status": landing.get("status") if normalized_decision == "approve" else None,
        },
    )
    return {
        "review_task": task_store.get_task(review_task_id),
        "parent_task": task_store.get_task(parent_task_id),
    }


def _artifact_path(result: Any, key: str) -> str | None:
    if not isinstance(result, dict):
        return None
    artifacts = result.get("artifacts")
    if not isinstance(artifacts, dict):
        return None
    value = str(artifacts.get(key) or "").strip()
    return value or None


def _result_summary(kind: str, result: Any) -> str:
    if not isinstance(result, dict):
        return f"{kind}=none"
    status = str(result.get("status") or "-").strip()
    returncode = result.get("returncode")
    duration = result.get("duration_seconds")
    parts = [f"{kind}={status or '-'}"]
    if returncode not in (None, ""):
        parts.append(f"rc={returncode}")
    if duration not in (None, ""):
        parts.append(f"duration={duration}s")
    return " ".join(parts)
