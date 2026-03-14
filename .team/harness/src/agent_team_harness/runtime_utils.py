from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path
from typing import Any

from .paths import TeamPaths


def write_pid(paths: TeamPaths, name: str, pid: int) -> Path:
    paths.pids_dir.mkdir(parents=True, exist_ok=True)
    pid_file = paths.pids_dir / f"{name}.pid"
    pid_file.write_text(f"{pid}\n", encoding="utf-8")
    return pid_file


def remove_pid(paths: TeamPaths, name: str) -> None:
    pid_file = paths.pids_dir / f"{name}.pid"
    if pid_file.exists():
        pid_file.unlink()


def read_pid_file(path: Path) -> int | None:
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def pid_alive(pid: int | None) -> bool:
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def terminate_pid(pid: int, *, grace_seconds: int = 5) -> None:
    if not pid_alive(pid):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return

    deadline = time.time() + grace_seconds
    while time.time() < deadline:
        if not pid_alive(pid):
            return
        time.sleep(0.1)

    if pid_alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            return


def read_worker_registry(paths: TeamPaths) -> dict[str, Any]:
    if not paths.worker_pids_file.exists():
        return {}
    try:
        raw = json.loads(paths.worker_pids_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    if not isinstance(raw, dict):
        return {}
    return raw


def write_worker_registry(paths: TeamPaths, registry: dict[str, Any]) -> None:
    paths.worker_pids_file.write_text(json.dumps(registry, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def stop_requested(paths: TeamPaths) -> bool:
    return paths.stop_signal.exists()
