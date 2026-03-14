from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TeamPaths:
    root: Path

    @property
    def config_file(self) -> Path:
        return self.root / "team.config.yaml"

    @property
    def team_dir(self) -> Path:
        return self.root / ".team"

    @property
    def planning_dir(self) -> Path:
        return self.team_dir / "planning"

    @property
    def runtime_dir(self) -> Path:
        return self.team_dir / "runtime"

    @property
    def logs_dir(self) -> Path:
        return self.runtime_dir / "logs"

    @property
    def cycles_dir(self) -> Path:
        return self.runtime_dir / "cycles"

    @property
    def landings_dir(self) -> Path:
        return self.runtime_dir / "landings"

    @property
    def team_logs_dir(self) -> Path:
        return self.team_dir / "logs"

    @property
    def worktrees_dir(self) -> Path:
        return self.root.parent / f".{self.root.name}-agent-team-worktrees"

    @property
    def pids_dir(self) -> Path:
        return self.runtime_dir / "pids"

    @property
    def request_file(self) -> Path:
        return self.planning_dir / "request.md"

    @property
    def tasks_file(self) -> Path:
        return self.planning_dir / "tasks.json"

    @property
    def tasks_lock(self) -> Path:
        return self.planning_dir / "tasks.lock"

    @property
    def event_log(self) -> Path:
        return self.runtime_dir / "events.jsonl"

    @property
    def event_lock(self) -> Path:
        return self.runtime_dir / "events.lock"

    @property
    def stop_signal(self) -> Path:
        return self.runtime_dir / "stop.signal"

    @property
    def worker_pids_file(self) -> Path:
        return self.runtime_dir / "worker_pids.json"

    @property
    def worktrees_file(self) -> Path:
        return self.runtime_dir / "worktrees.json"

    @property
    def state_db_file(self) -> Path:
        return self.runtime_dir / "state.sqlite3"

    @property
    def worktrees_lock(self) -> Path:
        return self.runtime_dir / "worktrees.lock"

    @property
    def viewer_web_dir(self) -> Path:
        return self.team_dir / "viewer-web"

    @property
    def viewer_web_html(self) -> Path:
        return self.viewer_web_dir / "activity_viewer.html"

    def cycle_dir(self, *, role: str, cycle_id: str) -> Path:
        normalized_role = role.strip() or "unknown-role"
        normalized_cycle = cycle_id.strip() or "cycle-unknown"
        return self.cycles_dir / normalized_role / normalized_cycle


def resolve_project_root(project_root: str | None) -> TeamPaths:
    root = Path(project_root or ".").expanduser().resolve()
    return TeamPaths(root=root)


def ensure_base_dirs(paths: TeamPaths) -> None:
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.team_dir.mkdir(parents=True, exist_ok=True)
    paths.planning_dir.mkdir(parents=True, exist_ok=True)
    paths.runtime_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    paths.cycles_dir.mkdir(parents=True, exist_ok=True)
    paths.landings_dir.mkdir(parents=True, exist_ok=True)
    paths.team_logs_dir.mkdir(parents=True, exist_ok=True)
    paths.pids_dir.mkdir(parents=True, exist_ok=True)
    paths.viewer_web_dir.mkdir(parents=True, exist_ok=True)
    paths.worktrees_dir.mkdir(parents=True, exist_ok=True)


def is_initialized(paths: TeamPaths) -> bool:
    return paths.config_file.exists() and paths.tasks_file.exists() and paths.event_log.exists()
