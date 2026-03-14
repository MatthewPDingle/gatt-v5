from __future__ import annotations

from dataclasses import dataclass

TASK_STATES = {"todo", "in_progress", "review", "done", "blocked", "canceled"}

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "todo": {"in_progress", "blocked", "canceled"},
    "in_progress": {"review", "blocked", "canceled", "todo"},
    "review": {"done", "in_progress", "blocked", "canceled"},
    "blocked": {"todo", "in_progress", "canceled"},
    "done": set(),
    "canceled": set(),
}


@dataclass
class FsmError(ValueError):
    from_state: str
    to_state: str
    reason: str

    def __str__(self) -> str:
        return f"illegal transition {self.from_state!r} -> {self.to_state!r}: {self.reason}"


def assert_transition(
    from_state: str,
    to_state: str,
    *,
    has_review_evidence: bool,
    override_no_review: bool,
) -> None:
    if from_state not in TASK_STATES:
        raise FsmError(from_state, to_state, "unknown from_state")
    if to_state not in TASK_STATES:
        raise FsmError(from_state, to_state, "unknown to_state")
    if from_state == to_state:
        raise FsmError(from_state, to_state, "no-op transition is not allowed")

    # Operators may force-complete an active task when review flow is intentionally bypassed.
    if to_state == "done" and override_no_review:
        if from_state in {"done", "canceled"}:
            raise FsmError(from_state, to_state, "cannot force done from terminal state")
        return

    allowed = ALLOWED_TRANSITIONS.get(from_state, set())
    if to_state not in allowed:
        raise FsmError(from_state, to_state, "transition not in allowed set")

    if to_state == "done":
        if from_state != "review":
            raise FsmError(from_state, to_state, "done requires review state unless override is set")
        if not has_review_evidence:
            raise FsmError(from_state, to_state, "done requires review evidence unless override is set")
