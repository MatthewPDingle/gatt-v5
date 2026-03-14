from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any

from .paths import TeamPaths

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 2,
    "tmux": {"session_name": "agent-team-v2"},
    "roles": [
        {"name": "builder", "test_gate": "true"},
        {"name": "reviewer", "test_gate": "true"},
    ],
    "startup": {
        "resume_coordinator": True,
        "resume_workers": True,
        "reset_runtime_on_start": False,
        "worker_lifecycle": "always_on",
        "monitor_session_enabled": True,
        "monitor_web_port": 8876,
    },
    "timeouts": {
        "heartbeat_seconds": 8,
        "heartbeat_timeout_seconds": 40,
        "cycle_seconds": 1800,
        "progress_checkin_stale_seconds": 300,
        "supervisor_poll_seconds": 3,
        "start_grace_seconds": 20,
    },
    "viewer": {
        "refresh_seconds": 2,
        "recent_events": 6,
    },
    "review": {
        "auto_accept_on_green": True,
        "agent_role": "reviewer",
        "agent_required_roles": [],
        "manual_required_roles": [],
    },
    "worker_execution": {
        "mode": "test_gate_only",
        "codex_command": "codex -a never exec --skip-git-repo-check --sandbox danger-full-access --cd {project_root} -",
    },
}


@dataclass(frozen=True)
class RoleConfig:
    name: str
    test_gate: str


@dataclass(frozen=True)
class StartupConfig:
    resume_coordinator: bool
    resume_workers: bool
    reset_runtime_on_start: bool
    worker_lifecycle: str
    monitor_session_enabled: bool
    monitor_web_port: int


@dataclass(frozen=True)
class TimeoutConfig:
    heartbeat_seconds: int
    heartbeat_timeout_seconds: int
    cycle_seconds: int
    progress_checkin_stale_seconds: int
    supervisor_poll_seconds: int
    start_grace_seconds: int


@dataclass(frozen=True)
class ViewerConfig:
    refresh_seconds: int
    recent_events: int


@dataclass(frozen=True)
class ReviewConfig:
    auto_accept_on_green: bool
    agent_role: str
    agent_required_roles: tuple[str, ...]
    manual_required_roles: tuple[str, ...]


@dataclass(frozen=True)
class WorkerExecutionConfig:
    mode: str
    codex_command: str


@dataclass(frozen=True)
class TeamConfig:
    version: int
    session_name: str
    roles: list[RoleConfig]
    startup: StartupConfig
    timeouts: TimeoutConfig
    viewer: ViewerConfig
    review: ReviewConfig
    worker_execution: WorkerExecutionConfig


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _validate_config(raw: dict[str, Any]) -> TeamConfig:
    version = int(raw.get("version", 2))

    tmux = raw.get("tmux")
    if not isinstance(tmux, dict) or not isinstance(tmux.get("session_name"), str):
        raise ValueError("config.tmux.session_name must be a string")

    roles_raw = raw.get("roles")
    if not isinstance(roles_raw, list) or not roles_raw:
        raise ValueError("config.roles must be a non-empty list")

    roles: list[RoleConfig] = []
    seen_names: set[str] = set()
    for role in roles_raw:
        if not isinstance(role, dict):
            raise ValueError("each role must be an object")
        name = role.get("name")
        test_gate = role.get("test_gate", "true")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("role.name must be a non-empty string")
        if not isinstance(test_gate, str) or not test_gate.strip():
            raise ValueError(f"role {name!r} must define a non-empty test_gate command")
        if name in seen_names:
            raise ValueError(f"duplicate role name: {name}")
        seen_names.add(name)
        roles.append(RoleConfig(name=name, test_gate=test_gate))

    startup_raw = raw.get("startup")
    if not isinstance(startup_raw, dict):
        raise ValueError("config.startup must be an object")

    timeouts_raw = raw.get("timeouts")
    if not isinstance(timeouts_raw, dict):
        raise ValueError("config.timeouts must be an object")

    viewer_raw = raw.get("viewer")
    if not isinstance(viewer_raw, dict):
        raise ValueError("config.viewer must be an object")

    review_raw = raw.get("review")
    if not isinstance(review_raw, dict):
        raise ValueError("config.review must be an object")

    worker_exec_raw = raw.get("worker_execution")
    if not isinstance(worker_exec_raw, dict):
        raise ValueError("config.worker_execution must be an object")

    startup = StartupConfig(
        resume_coordinator=bool(startup_raw.get("resume_coordinator", True)),
        resume_workers=bool(startup_raw.get("resume_workers", True)),
        reset_runtime_on_start=bool(startup_raw.get("reset_runtime_on_start", False)),
        worker_lifecycle=str(startup_raw.get("worker_lifecycle", "always_on")).strip().lower(),
        monitor_session_enabled=bool(startup_raw.get("monitor_session_enabled", True)),
        monitor_web_port=int(startup_raw.get("monitor_web_port", 8876)),
    )
    if startup.worker_lifecycle not in {"always_on", "on_demand"}:
        raise ValueError("config.startup.worker_lifecycle must be 'always_on' or 'on_demand'")
    if startup.monitor_web_port < 1 or startup.monitor_web_port > 65535:
        raise ValueError("config.startup.monitor_web_port must be between 1 and 65535")

    timeout_values: dict[str, int] = {}
    for key in (
        "heartbeat_seconds",
        "heartbeat_timeout_seconds",
        "cycle_seconds",
        "progress_checkin_stale_seconds",
        "supervisor_poll_seconds",
        "start_grace_seconds",
    ):
        value = int(timeouts_raw.get(key, DEFAULT_CONFIG["timeouts"][key]))
        if value <= 0:
            raise ValueError(f"config.timeouts.{key} must be > 0")
        timeout_values[key] = value

    viewer_values: dict[str, int] = {}
    for key in ("refresh_seconds", "recent_events"):
        value = int(viewer_raw.get(key, DEFAULT_CONFIG["viewer"][key]))
        if value <= 0:
            raise ValueError(f"config.viewer.{key} must be > 0")
        viewer_values[key] = value

    agent_role = str(review_raw.get("agent_role", DEFAULT_CONFIG["review"]["agent_role"])).strip()
    if not agent_role:
        raise ValueError("config.review.agent_role must be a non-empty string")

    agent_required_roles_raw = review_raw.get("agent_required_roles", ())
    if not isinstance(agent_required_roles_raw, list):
        raise ValueError("config.review.agent_required_roles must be a list")
    agent_required_roles: list[str] = []
    for index, role_name in enumerate(agent_required_roles_raw):
        if not isinstance(role_name, str) or not role_name.strip():
            raise ValueError(
                f"config.review.agent_required_roles[{index}] must be a non-empty string"
            )
        agent_required_roles.append(role_name.strip())

    manual_required_roles_raw = review_raw.get("manual_required_roles", ())
    if not isinstance(manual_required_roles_raw, list):
        raise ValueError("config.review.manual_required_roles must be a list")
    manual_required_roles: list[str] = []
    for index, role_name in enumerate(manual_required_roles_raw):
        if not isinstance(role_name, str) or not role_name.strip():
            raise ValueError(
                f"config.review.manual_required_roles[{index}] must be a non-empty string"
            )
        manual_required_roles.append(role_name.strip())

    if set(name.strip().lower() for name in agent_required_roles) & set(
        name.strip().lower() for name in manual_required_roles
    ):
        raise ValueError("config.review.agent_required_roles and manual_required_roles must be disjoint")
    configured_roles = {role_cfg.name for role_cfg in roles}
    if agent_required_roles and agent_role not in configured_roles:
        raise ValueError("config.review.agent_role must match a configured role when agent review is enabled")

    worker_mode = str(worker_exec_raw.get("mode", "test_gate_only")).strip().lower()
    if worker_mode not in {"test_gate_only", "codex_then_test_gate"}:
        raise ValueError("config.worker_execution.mode must be 'test_gate_only' or 'codex_then_test_gate'")
    codex_command = str(worker_exec_raw.get("codex_command", "")).strip()
    if worker_mode == "codex_then_test_gate" and not codex_command:
        raise ValueError("config.worker_execution.codex_command is required for mode=codex_then_test_gate")

    return TeamConfig(
        version=version,
        session_name=tmux["session_name"],
        roles=roles,
        startup=startup,
        timeouts=TimeoutConfig(**timeout_values),
        viewer=ViewerConfig(**viewer_values),
        review=ReviewConfig(
            auto_accept_on_green=bool(review_raw.get("auto_accept_on_green", False)),
            agent_role=agent_role,
            agent_required_roles=tuple(agent_required_roles),
            manual_required_roles=tuple(manual_required_roles),
        ),
        worker_execution=WorkerExecutionConfig(mode=worker_mode, codex_command=codex_command),
    )


def write_default_config(paths: TeamPaths, *, force: bool = False) -> None:
    if paths.config_file.exists() and not force:
        return
    text = json.dumps(DEFAULT_CONFIG, indent=2, sort_keys=True) + "\n"
    paths.config_file.write_text(text, encoding="utf-8")


def load_config(paths: TeamPaths) -> TeamConfig:
    if not paths.config_file.exists():
        raise FileNotFoundError(f"Missing config file: {paths.config_file}")

    raw_text = paths.config_file.read_text(encoding="utf-8")
    try:
        loaded = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            "team.config.yaml must be JSON-compatible YAML (pure JSON syntax for zero dependencies)"
        ) from exc

    if not isinstance(loaded, dict):
        raise ValueError("config root must be an object")

    merged = _deep_merge(DEFAULT_CONFIG, loaded)
    return _validate_config(merged)
