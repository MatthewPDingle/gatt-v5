from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .bootstrap import reset_runtime_state
from .config import TeamConfig
from .paths import TeamPaths, ensure_base_dirs
from .runtime_utils import read_worker_registry, terminate_pid, write_worker_registry

MONITOR_DETAIL_PANE_PERCENT = 44


def start_tmux_runtime(
    paths: TeamPaths,
    config: TeamConfig,
    *,
    resume_coordinator: bool,
    resume_workers: bool,
    fresh: bool,
    attach: bool,
    with_monitor: bool,
    monitor_web_port: int | None,
) -> str | None:
    _require_tmux()

    session = config.session_name
    if _has_session(session):
        raise RuntimeError(f"tmux session already exists: {session}")

    ensure_base_dirs(paths)
    if fresh or config.startup.reset_runtime_on_start:
        reset_runtime_state(paths)
    else:
        paths.event_log.touch(exist_ok=True)
        paths.worker_pids_file.touch(exist_ok=True)

    if paths.stop_signal.exists():
        paths.stop_signal.unlink()

    (paths.logs_dir / "coordinator.log").touch(exist_ok=True)
    (paths.logs_dir / "supervisor.log").touch(exist_ok=True)
    (paths.logs_dir / "viewer.log").touch(exist_ok=True)
    for role in config.roles:
        (paths.logs_dir / f"worker-{role.name}.log").touch(exist_ok=True)

    coordinator_cmd = _runtime_command(
        paths,
        "run-coordinator " + ("--resume" if resume_coordinator else "--no-resume"),
        log_file=paths.logs_dir / "coordinator.log",
    )
    supervisor_cmd = _runtime_command(
        paths,
        "run-supervisor " + ("--resume-workers" if resume_workers else "--no-resume-workers"),
        log_file=paths.logs_dir / "supervisor.log",
    )
    viewer_cmd = _runtime_command(
        paths,
        (
            "viewer " "--follow " f"--refresh-seconds {config.viewer.refresh_seconds}"
        ),
        log_file=paths.logs_dir / "viewer.log",
    )

    _run_tmux(["new-session", "-d", "-s", session, "-n", "coordinator", coordinator_cmd])
    _run_tmux(["new-window", "-t", session, "-n", "supervisor", supervisor_cmd])
    _run_tmux(["new-window", "-t", session, "-n", "viewer", viewer_cmd])

    for role in config.roles:
        lane_cmd = _role_lane_command(paths, role=role.name)
        _run_tmux(["new-window", "-t", session, "-n", f"lane-{role.name}", lane_cmd])

    _run_tmux(["select-window", "-t", f"{session}:0"])

    monitor_session: str | None = None
    if with_monitor:
        web_port = monitor_web_port if monitor_web_port is not None else config.startup.monitor_web_port
        monitor_session = _start_monitor_session(paths, config, web_port=web_port)

    if attach:
        subprocess.run(["tmux", "attach-session", "-t", session], check=False)

    return monitor_session


def stop_tmux_runtime(paths: TeamPaths, config: TeamConfig) -> None:
    _require_tmux()
    session = config.session_name
    monitor_session = _monitor_session_name(config)

    paths.stop_signal.write_text("stop\n", encoding="utf-8")

    worker_registry = read_worker_registry(paths)
    for payload in worker_registry.values():
        if not isinstance(payload, dict):
            continue
        pid_raw = payload.get("pid")
        if isinstance(pid_raw, int):
            pid_int = pid_raw
        elif isinstance(pid_raw, str) and pid_raw.strip():
            try:
                pid_int = int(pid_raw)
            except ValueError:
                continue
        else:
            continue
        terminate_pid(pid_int, grace_seconds=3)

    for pid_file in paths.pids_dir.glob("*.pid"):
        raw = pid_file.read_text(encoding="utf-8").strip()
        try:
            pid_int = int(raw)
        except ValueError:
            continue
        terminate_pid(pid_int, grace_seconds=3)

    time.sleep(0.5)

    if _has_session(session):
        _run_tmux(["kill-session", "-t", session])
    if _has_session(monitor_session):
        _run_tmux(["kill-session", "-t", monitor_session])

    write_worker_registry(paths, {})


def _start_monitor_session(paths: TeamPaths, config: TeamConfig, *, web_port: int) -> str:
    if web_port < 1 or web_port > 65535:
        raise ValueError("monitor web port must be between 1 and 65535")

    session = _monitor_session_name(config)
    if _has_session(session):
        _run_tmux(["kill-session", "-t", session])

    overview_cmd = _monitor_view_command(
        paths,
        refresh_seconds=config.viewer.refresh_seconds,
    )
    _run_tmux(["new-session", "-d", "-s", session, "-n", "overview", overview_cmd])

    coordinator_summary_cmd = _monitor_view_command(
        paths,
        refresh_seconds=config.viewer.refresh_seconds,
        roles=["coordinator", "supervisor"],
    )
    coordinator_logs_cmd = _log_tail_command(
        paths,
        log_paths=[paths.logs_dir / "coordinator.log", paths.logs_dir / "supervisor.log"],
        lines=80,
    )
    _new_monitor_window(
        session,
        name="coord-supervisor",
        summary_cmd=coordinator_summary_cmd,
        detail_cmd=coordinator_logs_cmd,
    )

    for role in config.roles:
        role_summary_cmd = _monitor_view_command(
            paths,
            refresh_seconds=config.viewer.refresh_seconds,
            roles=[role.name],
        )
        role_logs_cmd = _role_lane_command(paths, role=role.name)
        _new_monitor_window(
            session,
            name=role.name,
            summary_cmd=role_summary_cmd,
            detail_cmd=role_logs_cmd,
        )

    web_cmd = _runtime_foreground_command(
        paths,
        f"viewer-web --port {web_port} --refresh-seconds {config.viewer.refresh_seconds}",
    )
    _run_tmux(["new-window", "-t", session, "-n", "viewer-web", web_cmd])
    _run_tmux(["select-window", "-t", f"{session}:0"])
    return session


def _runtime_command(paths: TeamPaths, cli_args: str, *, log_file: Path) -> str:
    base = _runtime_foreground_command(paths, cli_args)
    return f"{base} >> {shlex.quote(str(log_file))} 2>&1"


def _runtime_foreground_command(paths: TeamPaths, cli_args: str) -> str:
    root = shlex.quote(str(paths.root))
    pythonpath = os.environ.get("PYTHONPATH", "")
    if pythonpath:
        env_prefix = f"PYTHONPATH={shlex.quote(pythonpath)} "
    else:
        env_prefix = ""

    py = shlex.quote(sys.executable)
    cmd = (
        f"cd {root} && {env_prefix}{py} -u -m agent_team_harness.cli "
        f"--project-root {root} {cli_args}"
    )
    return f"bash -lc {shlex.quote(cmd)}"


def _monitor_view_command(paths: TeamPaths, *, refresh_seconds: int, roles: list[str] | None = None) -> str:
    role_args = ""
    for role in roles or []:
        role_args += f" --role {shlex.quote(role)}"
    return _runtime_foreground_command(
        paths,
        f"monitor-view --refresh-seconds {refresh_seconds}{role_args}",
    )


def _new_monitor_window(session: str, *, name: str, summary_cmd: str, detail_cmd: str) -> None:
    _run_tmux(["new-window", "-t", session, "-n", name, summary_cmd])
    target = f"{session}:{name}.0"
    _run_tmux(["split-window", "-t", target, "-v", "-l", f"{MONITOR_DETAIL_PANE_PERCENT}%", detail_cmd])


def _role_lane_command(paths: TeamPaths, *, role: str) -> str:
    return _log_tail_command(paths, log_paths=[paths.logs_dir / f"worker-{role}.log"], lines=120)


def _log_tail_command(paths: TeamPaths, *, log_paths: list[Path], lines: int) -> str:
    root = shlex.quote(str(paths.root))
    if not log_paths:
        raise ValueError("log_paths must not be empty")
    touch_args = " ".join(shlex.quote(str(path)) for path in log_paths)
    tail_args = " ".join(shlex.quote(str(path)) for path in log_paths)
    cmd = f"cd {root} && touch {touch_args} && tail -n {int(lines)} -F {tail_args}"
    return f"bash -lc {shlex.quote(cmd)}"


def _monitor_session_name(config: TeamConfig) -> str:
    return f"{config.session_name}-monitor"


def _require_tmux() -> None:
    if shutil.which("tmux") is None:
        raise RuntimeError("tmux is required but not installed")


def _has_session(session: str) -> bool:
    proc = subprocess.run(
        ["tmux", "has-session", "-t", session],
        check=False,
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0


def _run_tmux(args: list[str]) -> None:
    proc = subprocess.run(["tmux", *args], check=False, capture_output=True, text=True)
    if proc.returncode != 0:
        stderr = proc.stderr.strip()
        raise RuntimeError(f"tmux command failed: {' '.join(args)} :: {stderr}")
