from __future__ import annotations

import json
import shutil

from .bootstrap_contract import BOOTSTRAP_PLACEHOLDER_TASK_KIND, DEFAULT_REQUEST_TEMPLATE
from .config import TeamConfig, write_default_config
from .events import EventStore
from .paths import TeamPaths, ensure_base_dirs
from .state_db import ensure_state_db, replace_tasks_state
from .tasks import TaskStore
from .web_viewer import ensure_web_viewer_assets

DEFAULT_REQUEST = DEFAULT_REQUEST_TEMPLATE


def init_harness(paths: TeamPaths, *, force: bool = False) -> list[str]:
    ensure_base_dirs(paths)

    touched: list[str] = []

    write_default_config(paths, force=force)
    touched.append(str(paths.config_file))

    if force or not paths.request_file.exists():
        paths.request_file.write_text(DEFAULT_REQUEST, encoding="utf-8")
        touched.append(str(paths.request_file))

    if force or not paths.tasks_file.exists():
        default_doc = {
            "meta": {"next_task_number": 1},
            "tasks": [],
        }
        paths.tasks_file.write_text(json.dumps(default_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        touched.append(str(paths.tasks_file))

    if force or not paths.event_log.exists():
        paths.event_log.write_text("", encoding="utf-8")
        touched.append(str(paths.event_log))

    if force or not paths.worker_pids_file.exists():
        paths.worker_pids_file.write_text("{}\n", encoding="utf-8")
        touched.append(str(paths.worker_pids_file))

    if force or not paths.worktrees_file.exists():
        paths.worktrees_file.write_text("{}\n", encoding="utf-8")
        touched.append(str(paths.worktrees_file))

    team_gitignore = paths.team_dir / ".gitignore"
    gitignore_contents = "runtime/\nlogs/\n"
    if force or not team_gitignore.exists():
        team_gitignore.write_text(gitignore_contents, encoding="utf-8")
        touched.append(str(team_gitignore))

    ensure_web_viewer_assets(paths, force=force)
    touched.append(str(paths.viewer_web_html))

    TaskStore(paths, EventStore(paths)).ensure_exists()
    ensure_state_db(paths)
    touched.append(str(paths.state_db_file))
    return touched


def reset_runtime_state(paths: TeamPaths) -> None:
    if paths.runtime_dir.exists():
        shutil.rmtree(paths.runtime_dir)
    if paths.worktrees_dir.exists():
        shutil.rmtree(paths.worktrees_dir)
    paths.runtime_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    paths.cycles_dir.mkdir(parents=True, exist_ok=True)
    paths.pids_dir.mkdir(parents=True, exist_ok=True)
    paths.worktrees_dir.mkdir(parents=True, exist_ok=True)
    paths.event_log.write_text("", encoding="utf-8")
    paths.worker_pids_file.write_text("{}\n", encoding="utf-8")
    paths.worktrees_file.write_text("{}\n", encoding="utf-8")
    ensure_state_db(paths)


def seed_starter_work(
    paths: TeamPaths,
    config: TeamConfig,
    *,
    force: bool = False,
    create_starter_tasks: bool = False,
) -> list[str]:
    seeded: list[str] = []
    if force or not paths.request_file.exists() or not paths.request_file.read_text(encoding="utf-8").strip():
        paths.request_file.write_text(DEFAULT_REQUEST, encoding="utf-8")
        seeded.append(str(paths.request_file))

    if not create_starter_tasks:
        return seeded

    events = EventStore(paths)
    tasks = TaskStore(paths, events)
    existing = tasks.list_tasks()
    if existing and not force:
        return seeded

    if force and existing:
        replace_tasks_state(paths, doc={"meta": {"next_task_number": 1}, "tasks": []})

    for role in config.roles:
        task = tasks.create_task(
            title=f"Bootstrap {role.name} lane readiness",
            role=role.name,
            description=(
                f"Validate runtime loop for role '{role.name}', execute gate '{role.test_gate}', "
                "and report blockers if environment assumptions fail. "
                "Bootstrap placeholder only; replace after scope confirmation."
            ),
            actor="seed",
            kind=BOOTSTRAP_PLACEHOLDER_TASK_KIND,
            intake_source="bootstrap_placeholder",
            intake_reason="bootstrap placeholder task created during seed flow",
            priority="normal",
        )
        seeded.append(task["id"])

    return seeded
