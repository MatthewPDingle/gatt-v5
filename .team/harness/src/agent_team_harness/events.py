from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .paths import TeamPaths
from .state_db import append_event_mirror, ensure_state_db, insert_event, load_all_events, read_connection, write_connection

EVENT_TYPES = {
    "assignment",
    "assignment_released",
    "task_claimed",
    "worker_cycle_start",
    "worker_cycle_finish",
    "heartbeat",
    "progress_checkin",
    "task_signal",
    "work_result",
    "test_result",
    "push_result",
    "blocker_raised",
    "blocker_cleared",
    "restart_reason",
    "coordinator_decision",
    "cancel",
    "reassign",
    "feedback_intake",
    "task_injected",
    "review_decision",
    "landing_result",
    "fsm_transition",
}


@dataclass
class EventStore:
    paths: TeamPaths

    def append(
        self,
        event_type: str,
        *,
        role: str,
        task_id: str | None = None,
        cycle_id: str | None = None,
        data: dict[str, Any] | None = None,
        timestamp: str | None = None,
        event_id: str | None = None,
    ) -> dict[str, Any]:
        if event_type not in EVENT_TYPES:
            raise ValueError(f"Unsupported event type: {event_type}")

        event = {
            "event_id": str(event_id or uuid.uuid4()),
            "timestamp": str(timestamp or utc_now()),
            "event_type": event_type,
            "role": role,
            "task_id": task_id,
            "cycle_id": cycle_id,
            "data": data or {},
        }

        ensure_state_db(self.paths)
        with write_connection(self.paths) as conn:
            insert_event(conn, event)
        append_event_mirror(self.paths, event)
        return event

    def read_events(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        ensure_state_db(self.paths)
        with read_connection(self.paths) as conn:
            return load_all_events(conn, limit=limit)


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_utc(value: str) -> datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value).astimezone(UTC)
