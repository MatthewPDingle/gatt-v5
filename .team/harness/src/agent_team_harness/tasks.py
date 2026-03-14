from __future__ import annotations

import json
from typing import Any

from .events import EventStore, utc_now
from .fsm import TASK_STATES, FsmError, assert_transition
from .paths import TeamPaths
from .state_db import (
    ensure_state_db,
    load_all_tasks,
    load_task,
    next_task_number,
    read_connection,
    set_next_task_number,
    upsert_task,
    write_connection,
    write_tasks_mirror,
)
from .worktrees import LANDING_SUCCESS_STATUSES, land_task_workspace

TASK_PRIORITY_LEVELS = ("urgent", "high", "normal", "low")
_TASK_PRIORITY_RANK = {priority: index for index, priority in enumerate(TASK_PRIORITY_LEVELS)}
RECENT_PROGRESS_CHECKINS_LIMIT = 6


def normalize_task_priority(value: str | None) -> str:
    normalized = str(value or "normal").strip().lower()
    if normalized not in _TASK_PRIORITY_RANK:
        raise ValueError(f"Unsupported task priority: {value}")
    return normalized


def task_intake(task: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(task, dict):
        return {}
    intake = task.get("intake")
    if isinstance(intake, dict):
        return dict(intake)
    return {}


def task_priority(task: dict[str, Any] | None) -> str:
    intake = task_intake(task)
    raw = intake.get("priority")
    return normalize_task_priority(str(raw) if raw not in (None, "") else "normal")


def task_priority_rank(task: dict[str, Any] | None) -> int:
    return _TASK_PRIORITY_RANK[task_priority(task)]


def task_intake_source(task: dict[str, Any] | None) -> str:
    intake = task_intake(task)
    raw = intake.get("source")
    normalized = str(raw or "").strip().lower()
    return normalized or "manual"


def task_parent_task_id(task: dict[str, Any] | None) -> str | None:
    intake = task_intake(task)
    raw = intake.get("parent_task_id")
    normalized = str(raw or "").strip()
    return normalized or None


def normalize_verification_profile(value: str | None) -> str:
    normalized = str(value or "").strip()
    return normalized or "role_default"


def task_verification_profile(task: dict[str, Any] | None) -> str:
    intake = task_intake(task)
    raw = intake.get("verification_profile")
    return normalize_verification_profile(str(raw) if raw not in (None, "") else None)


def _normalize_text(value: str | None, *, field: str, default: str | None = None) -> str:
    normalized = str(value or "").strip()
    if normalized:
        return normalized
    if default is not None:
        return default
    raise ValueError(f"{field} cannot be empty")


def _normalize_roadmap_refs(values: list[str] | tuple[str, ...] | None) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()
    for value in values or []:
        normalized = str(value or "").strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        refs.append(normalized)
    return refs


def _build_task_intake(
    *,
    actor: str,
    source: str | None,
    reason: str | None,
    priority: str | None,
    parent_task_id: str | None,
    roadmap_refs: list[str] | tuple[str, ...] | None,
    verification_profile: str | None,
) -> dict[str, Any]:
    intake: dict[str, Any] = {
        "source": _normalize_text(source, field="source", default="manual").lower(),
        "reason": _normalize_text(reason, field="reason", default="manual task creation"),
        "priority": normalize_task_priority(priority),
        "requested_by": _normalize_text(actor, field="actor", default="unknown"),
    }
    parent = str(parent_task_id or "").strip()
    if parent:
        intake["parent_task_id"] = parent
    refs = _normalize_roadmap_refs(roadmap_refs)
    if refs:
        intake["roadmap_refs"] = refs
    profile = str(verification_profile or "").strip()
    if profile:
        intake["verification_profile"] = profile
    return intake


def _default_tasks_doc() -> dict[str, Any]:
    return {
        "meta": {
            "next_task_number": 1,
        },
        "tasks": [],
    }


class TaskStore:
    def __init__(self, paths: TeamPaths, events: EventStore) -> None:
        self.paths = paths
        self.events = events

    def ensure_exists(self) -> None:
        self.paths.planning_dir.mkdir(parents=True, exist_ok=True)
        ensure_state_db(self.paths)
        if not self.paths.tasks_file.exists():
            write_tasks_mirror(self.paths)

    def list_tasks(self, *, state: str | None = None) -> list[dict[str, Any]]:
        with read_connection(self.paths) as conn:
            tasks = [dict(task) for task in load_all_tasks(conn, state=state)]
        if state is not None:
            if state not in TASK_STATES:
                raise ValueError(f"Unsupported state: {state}")
        tasks.sort(key=lambda t: t.get("id", ""))
        return tasks

    def get_task(self, task_id: str) -> dict[str, Any]:
        with read_connection(self.paths) as conn:
            return dict(load_task(conn, task_id))

    def create_task(
        self,
        *,
        title: str,
        role: str,
        description: str,
        actor: str,
        kind: str | None = None,
        intake_source: str | None = None,
        intake_reason: str | None = None,
        priority: str | None = None,
        parent_task_id: str | None = None,
        roadmap_refs: list[str] | tuple[str, ...] | None = None,
        verification_profile: str | None = None,
    ) -> dict[str, Any]:
        if not title.strip():
            raise ValueError("title cannot be empty")
        if not role.strip():
            raise ValueError("role cannot be empty")

        created = utc_now()
        with write_connection(self.paths) as conn:
            normalized_parent_task_id = str(parent_task_id or "").strip() or None
            if normalized_parent_task_id is not None:
                load_task(conn, normalized_parent_task_id)
            number = next_task_number(conn)
            task_id = f"TASK-{number:04d}"
            task: dict[str, Any] = {
                "id": task_id,
                "title": title.strip(),
                "description": description,
                "role": role,
                "intake": _build_task_intake(
                    actor=actor,
                    source=intake_source,
                    reason=intake_reason,
                    priority=priority,
                    parent_task_id=normalized_parent_task_id,
                    roadmap_refs=roadmap_refs,
                    verification_profile=verification_profile,
                ),
                "state": "todo",
                "assigned_role": None,
                "created_at": created,
                "updated_at": created,
                "history": [
                    {
                        "timestamp": created,
                        "action": "create",
                        "actor": actor,
                        "to_state": "todo",
                        "reason": "task created",
                    }
                ],
                "review_evidence": [],
                "blocker": None,
                "canceled_reason": None,
                "last_progress_checkin": None,
                "recent_progress_checkins": [],
                "last_task_signal": None,
                "last_landing_result": None,
            }
            if kind is not None:
                task["kind"] = kind
            upsert_task(conn, task)
            set_next_task_number(conn, number + 1)

        write_tasks_mirror(self.paths)

        self.events.append(
            "fsm_transition",
            role=role,
            task_id=task_id,
            cycle_id=None,
            data={
                "from": None,
                "to": "todo",
                "actor": actor,
                "reason": "task created",
                "override": False,
            },
        )
        intake = task.get("intake")
        if isinstance(intake, dict) and str(intake.get("source") or "manual").strip().lower() != "manual":
            payload: dict[str, Any] = {
                "actor": actor,
                "title": task["title"],
                "source": intake.get("source"),
                "reason": intake.get("reason"),
                "priority": intake.get("priority"),
                "requested_by": intake.get("requested_by"),
            }
            parent_task_id = intake.get("parent_task_id")
            if parent_task_id not in (None, ""):
                payload["parent_task_id"] = parent_task_id
            roadmap_refs = intake.get("roadmap_refs")
            if isinstance(roadmap_refs, list) and roadmap_refs:
                payload["roadmap_refs"] = list(roadmap_refs)
            verification_profile = intake.get("verification_profile")
            if verification_profile not in (None, ""):
                payload["verification_profile"] = verification_profile
            self.events.append(
                "task_injected",
                role=role,
                task_id=task_id,
                cycle_id=None,
                data=payload,
            )
        return task

    def record_feedback(
        self,
        *,
        task_id: str,
        actor: str,
        reason: str,
        source: str = "operator_feedback",
        priority: str = "high",
        followup_task_id: str | None = None,
        followup_role: str | None = None,
    ) -> dict[str, Any]:
        feedback_reason = _normalize_text(reason, field="reason")
        feedback_source = _normalize_text(source, field="source", default="operator_feedback").lower()
        feedback_priority = normalize_task_priority(priority)
        normalized_followup_task_id = str(followup_task_id or "").strip() or None
        normalized_followup_role = str(followup_role or "").strip() or None

        with write_connection(self.paths) as conn:
            task = load_task(conn, task_id)
            if normalized_followup_task_id is not None:
                load_task(conn, normalized_followup_task_id)
            now = utc_now()
            entry: dict[str, Any] = {
                "timestamp": now,
                "action": "feedback",
                "actor": actor,
                "reason": feedback_reason,
                "source": feedback_source,
                "priority": feedback_priority,
            }
            if normalized_followup_task_id is not None:
                entry["followup_task_id"] = normalized_followup_task_id
            if normalized_followup_role is not None:
                entry["followup_role"] = normalized_followup_role
            task["updated_at"] = now
            task.setdefault("history", []).append(entry)
            upsert_task(conn, task)
            task_copy = dict(task)

        write_tasks_mirror(self.paths)

        payload: dict[str, Any] = {
            "actor": actor,
            "reason": feedback_reason,
            "source": feedback_source,
            "priority": feedback_priority,
        }
        if normalized_followup_task_id is not None:
            payload["followup_task_id"] = normalized_followup_task_id
        if normalized_followup_role is not None:
            payload["target_role"] = normalized_followup_role
        self.events.append(
            "feedback_intake",
            role=task_copy["role"],
            task_id=task_id,
            cycle_id=None,
            data=payload,
        )
        return task_copy

    def assign(self, *, task_id: str, role: str, actor: str, reason: str) -> dict[str, Any]:
        if not role.strip():
            raise ValueError("role cannot be empty")

        with write_connection(self.paths) as conn:
            task = load_task(conn, task_id)
            if task["state"] in {"done", "canceled"}:
                raise ValueError(f"cannot assign terminal task {task_id} in state {task['state']}")
            previous_role = task.get("assigned_role")
            task["assigned_role"] = role
            task["updated_at"] = utc_now()
            task.setdefault("history", []).append(
                {
                    "timestamp": task["updated_at"],
                    "action": "assign" if previous_role is None else "reassign",
                    "actor": actor,
                    "from_role": previous_role,
                    "to_role": role,
                    "reason": reason,
                }
            )
            upsert_task(conn, task)
            event_type = "assignment" if previous_role in (None, "") else "reassign"
            task_copy = dict(task)

        write_tasks_mirror(self.paths)

        self.events.append(
            event_type,
            role=role,
            task_id=task_id,
            cycle_id=None,
            data={
                "actor": actor,
                "reason": reason,
                "from_role": previous_role,
                "to_role": role,
            },
        )
        return task_copy

    def transition(
        self,
        *,
        task_id: str,
        to_state: str,
        actor: str,
        reason: str,
        evidence: str | None,
        override_no_review: bool,
    ) -> dict[str, Any]:
        if to_state not in TASK_STATES:
            raise ValueError(f"Unsupported state: {to_state}")

        with write_connection(self.paths) as conn:
            task = load_task(conn, task_id)
            from_state = task["state"]
            review_evidence = list(task.get("review_evidence") or [])
            has_evidence = bool(review_evidence) or bool((evidence or "").strip())
            assert_transition(
                from_state,
                to_state,
                has_review_evidence=has_evidence,
                override_no_review=override_no_review,
            )

            now = utc_now()
            transition_event: dict[str, Any] = {
                "timestamp": now,
                "action": "transition",
                "actor": actor,
                "from_state": from_state,
                "to_state": to_state,
                "reason": reason,
                "override_no_review": override_no_review,
            }
            if evidence:
                transition_event["evidence"] = evidence

            if evidence and to_state in {"review", "done"}:
                review_evidence.append(evidence)
                task["review_evidence"] = review_evidence

            blocker_raised = False
            blocker_cleared = False
            if to_state == "blocked":
                blocker_raised = True
                task["blocker"] = {"reason": reason or "blocked", "raised_at": now}
            elif from_state == "blocked":
                if task.get("blocker"):
                    blocker_cleared = True
                task["blocker"] = None

            if to_state == "canceled":
                task["canceled_reason"] = reason or "canceled"
                task["assigned_role"] = None

            if to_state == "done":
                task["assigned_role"] = None

            if to_state == "todo":
                task["assigned_role"] = None

            task["state"] = to_state
            task["updated_at"] = now
            task.setdefault("history", []).append(transition_event)
            upsert_task(conn, task)
            task_copy = dict(task)

        write_tasks_mirror(self.paths)

        self.events.append(
            "fsm_transition",
            role=task_copy["role"],
            task_id=task_id,
            cycle_id=None,
            data={
                "from": from_state,
                "to": to_state,
                "actor": actor,
                "reason": reason,
                "override": override_no_review,
                "evidence": evidence,
            },
        )

        if blocker_raised:
            self.events.append(
                "blocker_raised",
                role=task_copy["role"],
                task_id=task_id,
                cycle_id=None,
                data={"reason": reason or "blocked", "actor": actor},
            )
        if blocker_cleared:
            self.events.append(
                "blocker_cleared",
                role=task_copy["role"],
                task_id=task_id,
                cycle_id=None,
                data={"actor": actor},
            )
        if to_state == "canceled":
            self.events.append(
                "cancel",
                role=task_copy["role"],
                task_id=task_id,
                cycle_id=None,
                data={"actor": actor, "reason": reason},
            )

        return task_copy

    def cancel(self, *, task_id: str, actor: str, reason: str) -> dict[str, Any]:
        task = self.get_task(task_id)
        if task["state"] == "canceled":
            return task
        if task["state"] == "done":
            raise ValueError("cannot cancel a done task")
        return self.transition(
            task_id=task_id,
            to_state="canceled",
            actor=actor,
            reason=reason,
            evidence=None,
            override_no_review=False,
        )

    def release_assignment(
        self,
        *,
        task_id: str,
        actor: str,
        reason: str,
        only_if_assigned_role: str | None = None,
    ) -> dict[str, Any]:
        with write_connection(self.paths) as conn:
            task = load_task(conn, task_id)
            previous_role = task.get("assigned_role")
            if previous_role in (None, ""):
                return dict(task)
            if only_if_assigned_role is not None and previous_role != only_if_assigned_role:
                return dict(task)
            now = utc_now()
            task["assigned_role"] = None
            task["updated_at"] = now
            task.setdefault("history", []).append(
                {
                    "timestamp": now,
                    "action": "release_assignment",
                    "actor": actor,
                    "from_role": previous_role,
                    "reason": reason,
                }
            )
            upsert_task(conn, task)
            task_copy = dict(task)

        write_tasks_mirror(self.paths)

        self.events.append(
            "assignment_released",
            role=task_copy["role"],
            task_id=task_id,
            cycle_id=None,
            data={
                "actor": actor,
                "reason": reason,
                "from_role": previous_role,
            },
        )
        return task_copy

    def set_verification_profile(self, *, task_id: str, actor: str, profile: str | None) -> dict[str, Any]:
        normalized_profile = normalize_verification_profile(profile)
        with write_connection(self.paths) as conn:
            task = load_task(conn, task_id)
            intake = task.setdefault("intake", {})
            previous_profile = normalize_verification_profile(str(intake.get("verification_profile") or ""))
            if normalized_profile == "role_default":
                intake.pop("verification_profile", None)
            else:
                intake["verification_profile"] = normalized_profile
            now = utc_now()
            task["updated_at"] = now
            task.setdefault("history", []).append(
                {
                    "timestamp": now,
                    "action": "set_verification_profile",
                    "actor": actor,
                    "from_profile": previous_profile,
                    "to_profile": normalized_profile,
                }
            )
            upsert_task(conn, task)
            task_copy = dict(task)

        write_tasks_mirror(self.paths)
        return task_copy

    def set_last_result(
        self,
        *,
        task_id: str,
        result_type: str,
        result: dict[str, Any],
    ) -> None:
        if result_type not in {"work", "test", "push"}:
            raise ValueError("result_type must be 'work', 'test', or 'push'")
        if result_type == "work":
            key = "last_work_result"
        elif result_type == "test":
            key = "last_test_result"
        else:
            key = "last_push_result"
        with write_connection(self.paths) as conn:
            task = load_task(conn, task_id)
            task[key] = result
            task["updated_at"] = utc_now()
            upsert_task(conn, task)

        write_tasks_mirror(self.paths)

    def record_progress_checkin(self, *, task_id: str, checkin: dict[str, Any]) -> None:
        with write_connection(self.paths) as conn:
            task = load_task(conn, task_id)
            recent = task.get("recent_progress_checkins")
            recent_items = [dict(item) for item in recent if isinstance(item, dict)] if isinstance(recent, list) else []
            recent_items.append(dict(checkin))
            task["last_progress_checkin"] = dict(checkin)
            task["recent_progress_checkins"] = recent_items[-RECENT_PROGRESS_CHECKINS_LIMIT:]
            task["updated_at"] = utc_now()
            task.setdefault("history", []).append(
                {
                    "timestamp": task["updated_at"],
                    "action": "progress_checkin",
                    "kind": checkin.get("kind"),
                    "summary": checkin.get("summary"),
                    "next_step": checkin.get("next_step"),
                    "phase": checkin.get("phase"),
                }
            )
            upsert_task(conn, task)

        write_tasks_mirror(self.paths)

    def record_task_signal(self, *, task_id: str, signal: dict[str, Any]) -> None:
        with write_connection(self.paths) as conn:
            task = load_task(conn, task_id)
            task["last_task_signal"] = dict(signal)
            task["updated_at"] = utc_now()
            task.setdefault("history", []).append(
                {
                    "timestamp": task["updated_at"],
                    "action": "task_signal",
                    "signal": signal.get("signal"),
                    "severity": signal.get("severity"),
                    "summary": signal.get("summary"),
                    "recommended_action": signal.get("recommended_action"),
                    "phase": signal.get("phase"),
                }
            )
            upsert_task(conn, task)

        write_tasks_mirror(self.paths)

    def record_landing_result(self, *, task_id: str, landing_result: dict[str, Any]) -> None:
        with write_connection(self.paths) as conn:
            task = load_task(conn, task_id)
            task["last_landing_result"] = dict(landing_result)
            task["updated_at"] = utc_now()
            task.setdefault("history", []).append(
                {
                    "timestamp": task["updated_at"],
                    "action": "landing_result",
                    "status": landing_result.get("status"),
                    "summary": landing_result.get("summary"),
                }
            )
            upsert_task(conn, task)

        write_tasks_mirror(self.paths)

    def complete_task(
        self,
        *,
        task_id: str,
        actor: str,
        reason: str,
        evidence: str | None,
        override_no_review: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        task = self.get_task(task_id)
        landing_result = land_task_workspace(self.paths, task=task, actor=actor)
        landing_payload = landing_result.payload(paths=self.paths)
        self.record_landing_result(task_id=task_id, landing_result=landing_payload)
        self.events.append(
            "landing_result",
            role=str(task.get("role") or ""),
            task_id=task_id,
            cycle_id=None,
            data=landing_payload,
        )
        if landing_result.status not in LANDING_SUCCESS_STATUSES:
            blocked = self.transition(
                task_id=task_id,
                to_state="blocked",
                actor=actor,
                reason=f"task landing failed: {landing_result.summary}",
                evidence=None,
                override_no_review=False,
            )
            return blocked, landing_payload

        completed = self.transition(
            task_id=task_id,
            to_state="done",
            actor=actor,
            reason=reason,
            evidence=evidence,
            override_no_review=override_no_review,
        )
        return completed, landing_payload

    def reset_for_no_resume(self, *, actor: str) -> int:
        with write_connection(self.paths) as conn:
            tasks = load_all_tasks(conn)
            count = 0
            now = utc_now()
            for task in tasks:
                if task.get("state") in {"in_progress", "review", "blocked"}:
                    from_state = task["state"]
                    task["state"] = "todo"
                    task["assigned_role"] = None
                    task["blocker"] = None
                    task["updated_at"] = now
                    task.setdefault("history", []).append(
                        {
                            "timestamp": now,
                            "action": "transition",
                            "actor": actor,
                            "from_state": from_state,
                            "to_state": "todo",
                            "reason": "startup without resume",
                            "override_no_review": True,
                        }
                    )
                    upsert_task(conn, task)
                    count += 1

        write_tasks_mirror(self.paths)
        return count

    def tasks_by_role(self, role: str) -> list[dict[str, Any]]:
        tasks = self.list_tasks()
        return [task for task in tasks if task.get("role") == role]


def safe_transition(task_store: TaskStore, **kwargs: Any) -> tuple[dict[str, Any] | None, Exception | None]:
    try:
        task = task_store.transition(**kwargs)
        return task, None
    except (FsmError, KeyError, ValueError) as exc:
        return None, exc
