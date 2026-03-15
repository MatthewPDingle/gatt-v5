from __future__ import annotations

import os
import platform
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .config import load_config
from .events import EventStore
from .paths import TeamPaths, ensure_base_dirs
from .tasks import TaskStore
from .worktrees import IGNORED_WORKSPACE_PATH_PREFIXES, IGNORED_WORKSPACE_PATHS


@dataclass(frozen=True)
class DoctorCheck:
    name: str
    ok: bool
    details: str
    fix: str


def run_doctor(paths: TeamPaths) -> tuple[bool, list[DoctorCheck]]:
    checks: list[DoctorCheck] = []
    cfg = None
    linked_task_workspace = _is_linked_git_worktree(paths)

    py_ok = tuple(map(int, platform.python_version_tuple()[:2])) >= (3, 11)
    checks.append(
        DoctorCheck(
            name="python_version",
            ok=py_ok,
            details=f"Detected Python {platform.python_version()}",
            fix="Install Python 3.11+ and re-run doctor.",
        )
    )

    tmux_ok = shutil.which("tmux") is not None
    checks.append(
        DoctorCheck(
            name="tmux_installed",
            ok=tmux_ok,
            details="tmux command available" if tmux_ok else "tmux command not found",
            fix="Install tmux (for example: sudo apt-get install tmux).",
        )
    )

    if linked_task_workspace:
        initialized = paths.config_file.exists() and (
            (paths.team_dir / "harness" / "src" / "agent_team_harness").is_dir() or (paths.root / "teamctl").is_file()
        )
        initialized_detail = (
            "Linked task workspace found; canonical planning/event state lives in the main repo"
            if initialized
            else "Missing config or teamctl entrypoint in linked task workspace"
        )
    else:
        initialized = paths.config_file.exists() and paths.tasks_file.exists() and paths.event_log.exists()
        initialized_detail = "Required harness files found" if initialized else "Missing config/tasks/events files"
    checks.append(
        DoctorCheck(
            name="harness_initialized",
            ok=initialized,
            details=initialized_detail,
            fix="Run: teamctl init --project-root <target>",
        )
    )

    config_ok = False
    config_detail = "config not checked"
    if paths.config_file.exists():
        try:
            cfg = load_config(paths)
            config_ok = True
            config_detail = f"Loaded config with {len(cfg.roles)} role(s), session={cfg.session_name}"
        except Exception as exc:  # pragma: no cover - exercised in integration style
            config_detail = f"Config parse error: {exc}"
    checks.append(
        DoctorCheck(
            name="config_valid",
            ok=config_ok,
            details=config_detail,
            fix="Fix team.config.yaml (JSON-compatible YAML required) or regenerate with: teamctl init --force",
        )
    )

    codex_ok = True
    codex_detail = "codex command not required"
    if config_ok and cfg is not None and cfg.worker_execution.mode == "codex_then_test_gate":
        executable = _command_executable(cfg.worker_execution.codex_command)
        codex_ok = executable is not None and shutil.which(executable) is not None
        if codex_ok:
            codex_detail = f"Resolved worker codex command executable: {executable}"
        else:
            codex_detail = f"Unable to resolve worker codex command executable from: {cfg.worker_execution.codex_command}"
    checks.append(
        DoctorCheck(
            name="codex_command_available",
            ok=codex_ok,
            details=codex_detail,
            fix="Install the Codex CLI or update worker_execution.codex_command to a resolvable executable.",
        )
    )

    worktree_ok = True
    worktree_detail = "git worktree isolation not required"
    if config_ok and cfg is not None and cfg.worker_execution.mode == "codex_then_test_gate":
        worktree_ok, worktree_detail = _git_worktree_ready(paths)
    checks.append(
        DoctorCheck(
            name="git_worktree_ready",
            ok=worktree_ok,
            details=worktree_detail,
            fix="Initialize a git repo with a committed HEAD and ensure the worktree parent directory is writable.",
        )
    )

    landing_ok = True
    landing_detail = "landing cleanliness not required"
    if linked_task_workspace:
        landing_detail = "linked task workspace allows task-local edits; landing cleanliness is enforced in the main repo"
    elif config_ok and cfg is not None and cfg.worker_execution.mode == "codex_then_test_gate":
        landing_ok, landing_detail = _landing_cleanliness(paths)
    checks.append(
        DoctorCheck(
            name="landing_ready",
            ok=landing_ok,
            details=landing_detail,
            fix="Commit or stash overlapping root changes before starting autonomous Codex work.",
        )
    )

    planning_ok = False
    planning_detail = "planning store not checked"
    if linked_task_workspace:
        planning_ok = True
        planning_detail = "linked task workspace uses the canonical planning store; local task planning files are not required"
    else:
        try:
            ensure_base_dirs(paths)
            events = EventStore(paths)
            task_store = TaskStore(paths, events)
            task_store.ensure_exists()
            _ = task_store.list_tasks()
            planning_ok = True
            planning_detail = "task store is readable and writable"
        except Exception as exc:  # pragma: no cover
            planning_detail = f"tasks store error: {exc}"
    checks.append(
        DoctorCheck(
            name="planning_store",
            ok=planning_ok,
            details=planning_detail,
            fix="Check permissions for .team/planning and repair tasks.json.",
        )
    )

    runtime_ok = False
    runtime_detail = "runtime not checked"
    try:
        paths.runtime_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=paths.runtime_dir, delete=False) as handle:
            handle.write(b"ok")
            tmp_name = handle.name
        os.unlink(tmp_name)
        runtime_ok = True
        runtime_detail = f"runtime directory writable: {paths.runtime_dir}"
    except Exception as exc:  # pragma: no cover
        runtime_detail = f"runtime write check failed: {exc}"

    checks.append(
        DoctorCheck(
            name="runtime_writable",
            ok=runtime_ok,
            details=runtime_detail,
            fix="Fix filesystem permissions for .team/runtime.",
        )
    )

    overall_ok = all(check.ok for check in checks)
    return overall_ok, checks


def _command_executable(command: str) -> str | None:
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    for token in tokens:
        normalized = token.strip()
        if not normalized:
            continue
        if "=" in normalized and not normalized.startswith(("/", ".")):
            continue
        return normalized
    return None


def _is_linked_git_worktree(paths: TeamPaths) -> bool:
    if shutil.which("git") is None:
        return False
    git_dir = _resolve_git_path(paths.root, "--git-dir")
    common_dir = _resolve_git_path(paths.root, "--git-common-dir")
    if git_dir is None or common_dir is None:
        return False
    return git_dir != common_dir


def _resolve_git_path(root: Path, flag: str) -> Path | None:
    proc = subprocess.run(
        ["git", "-C", str(root), "rev-parse", flag],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    raw_value = proc.stdout.strip()
    if not raw_value:
        return None
    path = Path(raw_value)
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def _git_worktree_ready(paths: TeamPaths) -> tuple[bool, str]:
    if shutil.which("git") is None:
        return False, "git command not found"
    if not os.access(paths.worktrees_dir.parent, os.W_OK):
        return False, f"worktree parent is not writable: {paths.worktrees_dir.parent}"
    checks = (
        ("rev-parse", "--is-inside-work-tree"),
        ("rev-parse", "--verify", "HEAD"),
        ("worktree", "list"),
    )
    for args in checks:
        proc = subprocess.run(
            ["git", "-C", str(paths.root), *args],
            check=False,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            stderr = proc.stderr.strip() or proc.stdout.strip() or f"git {' '.join(args)} failed"
            return False, stderr
    return True, "git worktree isolation is ready"


def _landing_cleanliness(paths: TeamPaths) -> tuple[bool, str]:
    if shutil.which("git") is None:
        return True, "git command not available; cleanliness not applicable"
    inside = subprocess.run(
        ["git", "-C", str(paths.root), "rev-parse", "--is-inside-work-tree"],
        check=False,
        capture_output=True,
        text=True,
    )
    if inside.returncode != 0:
        return True, "git landing checks not applicable outside a git repo"
    status = subprocess.run(
        ["git", "-C", str(paths.root), "status", "--porcelain=v1", "--untracked-files=all"],
        check=False,
        capture_output=True,
        text=True,
    )
    if status.returncode != 0:
        stderr = status.stderr.strip() or status.stdout.strip() or "unable to inspect git status"
        return False, stderr
    dirty_paths: list[str] = []
    for raw_line in status.stdout.splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue
        path = _status_line_path(line)
        if not path:
            continue
        if _is_harness_managed_path(path):
            continue
        dirty_paths.append(path)
    if not dirty_paths:
        return True, "canonical repo is clean for autonomous landing"
    sample = ", ".join(dirty_paths[:3])
    suffix = "" if len(dirty_paths) <= 3 else f" (+{len(dirty_paths) - 3} more)"
    return False, f"canonical repo has dirty paths: {sample}{suffix}"


def _is_harness_managed_path(path: str) -> bool:
    normalized = path.strip().replace("\\", "/")
    if not normalized:
        return True
    if normalized in IGNORED_WORKSPACE_PATHS:
        return True
    return any(normalized.startswith(prefix) for prefix in IGNORED_WORKSPACE_PATH_PREFIXES)


def _status_line_path(line: str) -> str:
    raw_path = line[3:].strip()
    if not raw_path:
        return ""
    if " -> " in raw_path:
        _, new_path = raw_path.split(" -> ", 1)
        return new_path.strip()
    return raw_path
