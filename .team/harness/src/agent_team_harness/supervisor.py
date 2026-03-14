from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from .config import TeamConfig
from .events import EventStore, parse_utc
from .on_demand import role_needs_worker
from .paths import TeamPaths
from .runtime_utils import (
    remove_pid,
    stop_requested,
    terminate_pid,
    write_pid,
    write_worker_registry,
)
from .tasks import TaskStore


class SupportsPidPoll(Protocol):
    pid: int

    def poll(self) -> int | None:
        ...


@dataclass
class ManagedWorker:
    role: str
    process: SupportsPidPoll
    launched_at: float


def run_supervisor(paths: TeamPaths, config: TeamConfig, *, resume_workers: bool) -> None:
    events = EventStore(paths)
    tasks = TaskStore(paths, events)
    tasks.ensure_exists()
    write_pid(paths, "supervisor", pid=os.getpid())

    workers: dict[str, ManagedWorker] = {}
    if config.startup.worker_lifecycle == "always_on":
        for role_cfg in config.roles:
            boot_worker = _spawn_worker(paths, role_cfg.name, resume_workers)
            workers[role_cfg.name] = boot_worker
            events.append(
                "restart_reason",
                role=role_cfg.name,
                task_id=None,
                cycle_id=None,
                data={
                    "reason": "initial_start",
                    "new_pid": boot_worker.process.pid,
                    "resume_workers": resume_workers,
                },
            )

    try:
        while not stop_requested(paths):
            now = datetime.now(UTC)
            role_runtime = _role_runtime(events.read_events(limit=5000))
            all_tasks = tasks.list_tasks()
            registry: dict[str, Any] = {}

            for role_cfg in config.roles:
                role = role_cfg.name
                needs_worker = _role_needs_worker(
                    all_tasks=all_tasks,
                    role=role,
                    worker_lifecycle=config.startup.worker_lifecycle,
                )
                worker: ManagedWorker | None = workers.get(role)

                if not needs_worker:
                    if worker is not None:
                        old_pid = worker.process.pid
                        _restart_worker(worker.process)
                        workers.pop(role, None)
                        events.append(
                            "restart_reason",
                            role=role,
                            task_id=None,
                            cycle_id=None,
                            data={"reason": "parked_idle", "old_pid": old_pid},
                        )
                    continue

                if worker is None:
                    new_worker = _spawn_worker(paths, role, resume_workers)
                    workers[role] = new_worker
                    worker = new_worker
                    events.append(
                        "restart_reason",
                        role=role,
                        task_id=None,
                        cycle_id=None,
                        data={
                            "reason": "spawn_for_assigned_task",
                            "new_pid": worker.process.pid,
                            "resume_workers": resume_workers,
                        },
                    )
                else:
                    process = worker.process
                    reason: str | None = None
                    if process.poll() is not None:
                        reason = "process_exited"
                    else:
                        age = time.time() - worker.launched_at
                        state = role_runtime.get(role, {})
                        hb = state.get("last_heartbeat")
                        if (
                            age > config.timeouts.start_grace_seconds
                            and hb is not None
                            and (now - hb).total_seconds() > config.timeouts.heartbeat_timeout_seconds
                        ):
                            reason = "heartbeat_timeout"

                    if reason:
                        old_pid = process.pid
                        _restart_worker(process)
                        new_worker = _spawn_worker(paths, role, resume_workers)
                        workers[role] = new_worker
                        worker = new_worker
                        events.append(
                            "restart_reason",
                            role=role,
                            task_id=None,
                            cycle_id=None,
                            data={
                                "reason": reason,
                                "old_pid": old_pid,
                                "new_pid": worker.process.pid,
                            },
                        )

                registry[role] = {
                    "pid": worker.process.pid,
                    "launched_at_epoch": int(worker.launched_at),
                }

            write_worker_registry(paths, registry)
            events.append(
                "heartbeat",
                role="supervisor",
                task_id=None,
                cycle_id=None,
                data={"status": "monitoring", "worker_count": len(workers)},
            )
            time.sleep(config.timeouts.supervisor_poll_seconds)
    finally:
        _emit_runtime_shutdown_events(events, workers)
        _shutdown_workers(workers)
        write_worker_registry(paths, {})
        remove_pid(paths, "supervisor")


def _spawn_worker(paths: TeamPaths, role: str, resume_workers: bool) -> ManagedWorker:
    log_path = paths.logs_dir / f"worker-{role}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_path.open("a", encoding="utf-8")

    pythonpath = os.environ.get("PYTHONPATH", "")
    env = os.environ.copy()
    if pythonpath:
        env["PYTHONPATH"] = pythonpath

    cmd = [
        sys.executable,
        "-u",
        "-m",
        "agent_team_harness.cli",
        "--project-root",
        str(paths.root),
        "run-worker",
        "--role",
        role,
    ]
    cmd.append("--resume" if resume_workers else "--no-resume")

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(paths.root),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
            env=env,
        )
    finally:
        log_handle.close()

    return ManagedWorker(role=role, process=proc, launched_at=time.time())


def _restart_worker(process: SupportsPidPoll) -> None:
    if process.poll() is None:
        terminate_pid(process.pid, grace_seconds=3)


def _shutdown_workers(workers: dict[str, ManagedWorker]) -> None:
    for managed in workers.values():
        proc = managed.process
        if proc.poll() is None:
            terminate_pid(proc.pid, grace_seconds=3)


def _role_needs_worker(*, all_tasks: list[dict[str, Any]], role: str, worker_lifecycle: str) -> bool:
    return role_needs_worker(all_tasks, role, worker_lifecycle)


def _emit_runtime_shutdown_events(events: EventStore, workers: dict[str, ManagedWorker]) -> None:
    for role, managed in workers.items():
        proc = managed.process
        if proc.poll() is not None:
            continue
        events.append(
            "restart_reason",
            role=role,
            task_id=None,
            cycle_id=None,
            data={"reason": "runtime_shutdown", "old_pid": proc.pid},
        )


def _role_runtime(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    runtime: dict[str, dict[str, Any]] = {}
    open_cycles: dict[str, tuple[str, datetime]] = {}

    for event in events:
        role = str(event.get("role") or "")
        if not role:
            continue
        row = runtime.setdefault(role, {"last_heartbeat": None, "open_cycle": None})
        event_type = event.get("event_type")
        timestamp_raw = event.get("timestamp")
        if not isinstance(timestamp_raw, str):
            continue
        timestamp = parse_utc(timestamp_raw)

        if event_type == "heartbeat":
            row["last_heartbeat"] = timestamp
        elif event_type == "worker_cycle_start":
            cycle_id = str(event.get("cycle_id") or "")
            if cycle_id:
                open_cycles[role] = (cycle_id, timestamp)
                row["open_cycle"] = open_cycles[role]
        elif event_type == "worker_cycle_finish":
            cycle_id = str(event.get("cycle_id") or "")
            current = open_cycles.get(role)
            if current and current[0] == cycle_id:
                open_cycles.pop(role, None)
                row["open_cycle"] = None

    return runtime
