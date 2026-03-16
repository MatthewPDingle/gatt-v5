from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .events import utc_now
from .locks import file_lock
from .paths import TeamPaths

GIT_WORKTREE_KIND = "git_worktree"
PROJECT_ROOT_KIND = "project_root"
LANDING_SUCCESS_STATUSES = frozenset({"landed", "no_changes", "not_applicable"})
IGNORED_WORKSPACE_PATH_PREFIXES = (".team/runtime/", ".team/logs/")
IGNORED_WORKSPACE_PATHS = frozenset(
    {
        ".team/planning/tasks.json",
        ".team/planning/tasks.lock",
    }
)
NON_LANDING_WORKSPACE_PATHS = frozenset({"progress.md"})


@dataclass(frozen=True)
class TaskWorkspace:
    root: Path
    kind: str
    created: bool
    reused: bool
    reason: str

    def payload(self, *, paths: TeamPaths) -> dict[str, Any]:
        return {
            "root": _display_path(paths, self.root),
            "kind": self.kind,
            "created": self.created,
            "reused": self.reused,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class LandingResult:
    status: str
    summary: str
    workspace_root: Path | None = None
    patch_path: Path | None = None
    changed_paths: tuple[str, ...] = ()
    base_revision: str | None = None

    def payload(self, *, paths: TeamPaths) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status,
            "summary": self.summary,
            "workspace_root": _display_path(paths, self.workspace_root) if self.workspace_root is not None else None,
            "patch_path": _display_path(paths, self.patch_path) if self.patch_path is not None else None,
            "changed_paths": list(self.changed_paths),
            "base_revision": self.base_revision,
            "applied_at": utc_now(),
        }
        return payload


def prepare_task_workspace(paths: TeamPaths, *, task: dict[str, Any], role: str) -> TaskWorkspace:
    task_id = str(task.get("id") or "").strip()
    normalized_role = role.strip()
    if not task_id or not normalized_role:
        return TaskWorkspace(
            root=paths.root,
            kind=PROJECT_ROOT_KIND,
            created=False,
            reused=True,
            reason="missing_task_identity",
        )

    if not _git_worktree_supported(paths.root):
        return TaskWorkspace(
            root=paths.root,
            kind=PROJECT_ROOT_KIND,
            created=False,
            reused=True,
            reason="git_worktree_unavailable",
        )

    desired_path = _task_worktree_path(paths, role=normalized_role, task_id=task_id)

    with file_lock(paths.worktrees_lock):
        registry = _load_registry(paths)
        entry = registry.get(task_id)

        if isinstance(entry, dict) and _entry_matches(
            entry, desired_path=desired_path, role=normalized_role
        ) and _worktree_healthy(desired_path):
            _refresh_entry(entry=entry, task=task, role=normalized_role)
            _save_registry(paths, registry)
            return TaskWorkspace(
                root=desired_path,
                kind=GIT_WORKTREE_KIND,
                created=False,
                reused=True,
                reason="reused_existing_worktree",
            )

        if isinstance(entry, dict):
            _cleanup_entry(paths.root, entry)
            registry.pop(task_id, None)

        if desired_path.exists():
            _remove_worktree(paths.root, desired_path)

        desired_path.parent.mkdir(parents=True, exist_ok=True)
        _run_git(paths.root, "worktree", "prune", check=False)
        _run_git(paths.root, "worktree", "add", "--detach", str(desired_path), "HEAD")
        base_revision = _git_head_revision(paths.root)
        root_overlay_paths = _overlay_dirty_root(paths.root, desired_path)

        created_at = utc_now()
        registry[task_id] = {
            "task_id": task_id,
            "role": normalized_role,
            "declared_role": str(task.get("role") or "").strip(),
            "state": str(task.get("state") or "").strip(),
            "assigned_role": str(task.get("assigned_role") or "").strip() or None,
            "path": str(desired_path),
            "workspace_kind": GIT_WORKTREE_KIND,
            "base_revision": base_revision,
            "root_overlay_paths": root_overlay_paths,
            "created_at": created_at,
            "updated_at": created_at,
        }
        _save_registry(paths, registry)

    return TaskWorkspace(
        root=desired_path,
        kind=GIT_WORKTREE_KIND,
        created=True,
        reused=False,
        reason="created_new_worktree",
    )


def reconcile_task_worktrees(paths: TeamPaths, tasks: list[dict[str, Any]]) -> int:
    task_index = {
        str(task.get("id") or ""): task for task in tasks if isinstance(task, dict) and str(task.get("id") or "").strip()
    }
    cleaned = 0

    with file_lock(paths.worktrees_lock):
        registry = _load_registry(paths)
        changed = False

        for task_id, entry in list(registry.items()):
            if not isinstance(entry, dict):
                registry.pop(task_id, None)
                changed = True
                continue

            task = task_index.get(task_id)
            if task is None:
                _cleanup_entry(paths.root, entry)
                registry.pop(task_id, None)
                cleaned += 1
                changed = True
                continue

            workspace_kind = str(entry.get("workspace_kind") or "")
            if workspace_kind != GIT_WORKTREE_KIND:
                registry.pop(task_id, None)
                changed = True
                continue

            path = Path(str(entry.get("path") or _task_worktree_path(paths, role=str(entry.get("role") or ""), task_id=task_id)))
            if not _should_keep_workspace(task, entry) or not _worktree_healthy(path):
                _cleanup_entry(paths.root, entry)
                registry.pop(task_id, None)
                cleaned += 1
                changed = True
                continue

            before = json.dumps(entry, sort_keys=True)
            _refresh_entry(entry=entry, task=task, role=str(entry.get("role") or ""))
            if json.dumps(entry, sort_keys=True) != before:
                changed = True

        if changed:
            _save_registry(paths, registry)

    return cleaned


def task_workspace_root(paths: TeamPaths, task_id: str) -> Path | None:
    normalized_task_id = str(task_id or "").strip()
    if not normalized_task_id:
        return None
    with file_lock(paths.worktrees_lock, shared=True):
        registry = _load_registry(paths)
    entry = registry.get(normalized_task_id)
    if not isinstance(entry, dict):
        return None
    raw_path = str(entry.get("path") or "").strip()
    if not raw_path:
        return None
    return Path(raw_path)


def land_task_workspace(paths: TeamPaths, *, task: dict[str, Any], actor: str) -> LandingResult:
    del actor
    task_id = str(task.get("id") or "").strip()
    if not task_id:
        return LandingResult(status="error", summary="task id missing")

    with file_lock(paths.worktrees_lock, shared=True):
        registry = _load_registry(paths)
    entry = registry.get(task_id)
    if not isinstance(entry, dict):
        return LandingResult(status="not_applicable", summary="no isolated task workspace recorded")
    if str(entry.get("workspace_kind") or "") != GIT_WORKTREE_KIND:
        return LandingResult(status="not_applicable", summary="task used canonical project root workspace")

    workspace_root = Path(str(entry.get("path") or "")).expanduser()
    if not _worktree_healthy(workspace_root):
        return LandingResult(status="error", summary="task workspace is unavailable", workspace_root=workspace_root)

    base_revision = str(entry.get("base_revision") or "").strip() or None
    if base_revision is None:
        return LandingResult(
            status="error",
            summary="task workspace is missing base revision metadata",
            workspace_root=workspace_root,
        )

    paths.landings_dir.mkdir(parents=True, exist_ok=True)
    landing_dir = paths.landings_dir / task_id
    landing_dir.mkdir(parents=True, exist_ok=True)

    stage_paths = [path for path in _git_status_paths(workspace_root) if not _should_ignore_workspace_path(path)]
    if stage_paths:
        _run_git(workspace_root, "add", "-A", "--", *stage_paths)
    changed_paths = _changed_paths_since_base(workspace_root, base_revision)
    if not changed_paths:
        return LandingResult(
            status="no_changes",
            summary="workspace has no changes to land",
            workspace_root=workspace_root,
            changed_paths=(),
            base_revision=base_revision,
        )
    landing_paths = [path for path in changed_paths if not _should_skip_landing_path(path)]
    skipped_paths = [path for path in changed_paths if _should_skip_landing_path(path)]
    if not landing_paths:
        summary = "workspace changes only affected non-landing paths"
        if skipped_paths:
            summary += f": {', '.join(skipped_paths)}"
        return LandingResult(
            status="no_changes",
            summary=summary,
            workspace_root=workspace_root,
            changed_paths=(),
            base_revision=base_revision,
        )

    patch = _diff_patch_since_base(workspace_root, base_revision, landing_paths=landing_paths)
    if not patch.strip():
        return LandingResult(
            status="no_changes",
            summary="workspace has no material diff to land",
            workspace_root=workspace_root,
            changed_paths=tuple(landing_paths),
            base_revision=base_revision,
        )

    patch_path = landing_dir / f"{utc_now().replace(':', '').replace('-', '')}.patch"
    patch_path.write_text(patch, encoding="utf-8")
    apply_result = subprocess.run(
        ["git", "-C", str(paths.root), "apply", "--3way", str(patch_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    if apply_result.returncode != 0:
        detail = (apply_result.stderr or apply_result.stdout).strip() or "git apply failed"
        return LandingResult(
            status="conflict",
            summary=detail,
            workspace_root=workspace_root,
            patch_path=patch_path,
            changed_paths=tuple(landing_paths),
            base_revision=base_revision,
        )

    summary = f"applied landing patch with {len(landing_paths)} changed path(s)"
    if skipped_paths:
        summary += f"; skipped non-landing paths: {', '.join(skipped_paths)}"
    return LandingResult(
        status="landed",
        summary=summary,
        workspace_root=workspace_root,
        patch_path=patch_path,
        changed_paths=tuple(landing_paths),
        base_revision=base_revision,
    )


def _task_worktree_path(paths: TeamPaths, *, role: str, task_id: str) -> Path:
    safe_role = role.strip() or "unknown-role"
    safe_task_id = task_id.strip() or "TASK-UNKNOWN"
    return paths.worktrees_dir / safe_role / safe_task_id


def _should_keep_workspace(task: dict[str, Any], entry: dict[str, Any]) -> bool:
    state = str(task.get("state") or "").strip().lower()
    assigned_role = str(task.get("assigned_role") or "").strip()
    entry_role = str(entry.get("role") or "").strip()
    if state in {"done", "canceled"}:
        return False
    if not assigned_role:
        return False
    if assigned_role != entry_role:
        return False
    return state in {"todo", "in_progress", "review", "blocked"}


def _entry_matches(entry: Any, *, desired_path: Path, role: str) -> bool:
    if not isinstance(entry, dict):
        return False
    if str(entry.get("workspace_kind") or "") != GIT_WORKTREE_KIND:
        return False
    if Path(str(entry.get("path") or "")) != desired_path:
        return False
    return str(entry.get("role") or "").strip() == role


def _refresh_entry(*, entry: dict[str, Any], task: dict[str, Any], role: str) -> None:
    entry["role"] = role
    entry["declared_role"] = str(task.get("role") or "").strip()
    entry["state"] = str(task.get("state") or "").strip()
    entry["assigned_role"] = str(task.get("assigned_role") or "").strip() or None
    entry["updated_at"] = utc_now()


def _git_head_revision(root: Path) -> str:
    proc = _run_git(root, "rev-parse", "HEAD", check=True)
    return proc.stdout.strip()


def _overlay_dirty_root(root: Path, workspace_root: Path) -> list[str]:
    status = _run_git(root, "status", "--porcelain=v1", "--untracked-files=all", check=False)
    if status.returncode != 0:
        return []

    overlay_paths: list[str] = []
    copied: set[str] = set()
    deleted: set[str] = set()
    for raw_line in status.stdout.splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        state = line[:2]
        raw_path = line[3:].strip()
        if not raw_path:
            continue
        if " -> " in raw_path:
            old_path, new_path = raw_path.split(" -> ", 1)
            old_path = old_path.strip()
            if not _should_ignore_workspace_path(old_path):
                deleted.add(old_path)
            raw_path = new_path.strip()
        if _should_ignore_workspace_path(raw_path):
            continue
        if state == "??":
            copied.add(raw_path)
            continue
        if "D" in state:
            deleted.add(raw_path)
            continue
        copied.add(raw_path)

    for relative in sorted(deleted):
        target = workspace_root / relative
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.exists() or target.is_symlink():
            target.unlink(missing_ok=True)
        overlay_paths.append(relative)

    for relative in sorted(copied):
        source = root / relative
        target = workspace_root / relative
        if not source.exists() and not source.is_symlink():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_dir() and not source.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        if target.exists() and not target.is_dir():
            target.unlink()
        _copy_path(source, target)
        overlay_paths.append(relative)

    return overlay_paths


def _copy_path(source: Path, target: Path) -> None:
    if source.is_symlink():
        if target.exists() or target.is_symlink():
            target.unlink(missing_ok=True)
        target.symlink_to(os.readlink(source))
        return
    if source.is_dir():
        shutil.copytree(source, target, dirs_exist_ok=True)
        return
    shutil.copy2(source, target)


def _changed_paths_since_base(workspace_root: Path, base_revision: str) -> list[str]:
    proc = _run_git(workspace_root, "diff", "--cached", "--name-only", base_revision, check=False)
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip() and not _should_ignore_workspace_path(line.strip())]


def _diff_patch_since_base(workspace_root: Path, base_revision: str, *, landing_paths: list[str] | None = None) -> str:
    args = ["diff", "--binary", "--cached", base_revision]
    if landing_paths:
        args.extend(["--", *landing_paths])
    proc = _run_git(workspace_root, *args, check=False)
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or proc.stdout.strip()
        raise RuntimeError(f"git diff failed: {stderr}")
    return proc.stdout


def _git_status_paths(root: Path) -> list[str]:
    proc = _run_git(root, "status", "--porcelain=v1", "--untracked-files=all", check=False)
    if proc.returncode != 0:
        return []
    changed: list[str] = []
    seen: set[str] = set()
    for raw_line in proc.stdout.splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        raw_path = line[3:].strip()
        if not raw_path:
            continue
        if " -> " in raw_path:
            old_path, new_path = raw_path.split(" -> ", 1)
            for candidate in (old_path.strip(), new_path.strip()):
                if candidate and candidate not in seen:
                    seen.add(candidate)
                    changed.append(candidate)
            continue
        if raw_path not in seen:
            seen.add(raw_path)
            changed.append(raw_path)
    return changed


def _should_ignore_workspace_path(relative_path: str) -> bool:
    normalized = relative_path.strip().replace("\\", "/")
    if not normalized:
        return True
    if normalized in IGNORED_WORKSPACE_PATHS:
        return True
    return any(normalized.startswith(prefix) for prefix in IGNORED_WORKSPACE_PATH_PREFIXES)


def _should_skip_landing_path(relative_path: str) -> bool:
    normalized = relative_path.strip().replace("\\", "/")
    if not normalized:
        return True
    return normalized in NON_LANDING_WORKSPACE_PATHS


def _git_worktree_supported(root: Path) -> bool:
    if shutil.which("git") is None:
        return False
    checks = (
        ("rev-parse", "--is-inside-work-tree"),
        ("rev-parse", "--verify", "HEAD"),
        ("worktree", "list"),
    )
    return all(_run_git(root, *args, check=False).returncode == 0 for args in checks)


def _worktree_healthy(path: Path) -> bool:
    if not path.exists():
        return False
    result = _run_git(path, "rev-parse", "--is-inside-work-tree", check=False)
    return result.returncode == 0


def _cleanup_entry(root: Path, entry: dict[str, Any]) -> None:
    raw_path = str(entry.get("path") or "").strip()
    if not raw_path:
        return
    path = Path(raw_path).expanduser()
    _remove_worktree(root, path)


def _remove_worktree(root: Path, path: Path) -> None:
    if path.exists():
        _run_git(root, "worktree", "remove", "--force", str(path), check=False)
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
    _run_git(root, "worktree", "prune", check=False)


def _load_registry(paths: TeamPaths) -> dict[str, Any]:
    if not paths.worktrees_file.exists():
        return {}
    try:
        loaded = json.loads(paths.worktrees_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    if not isinstance(loaded, dict):
        return {}
    return loaded


def _save_registry(paths: TeamPaths, registry: dict[str, Any]) -> None:
    paths.worktrees_file.parent.mkdir(parents=True, exist_ok=True)
    paths.worktrees_file.write_text(json.dumps(registry, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _run_git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if check and proc.returncode != 0:
        stderr = proc.stderr.strip() or proc.stdout.strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {stderr}")
    return proc


def _display_path(paths: TeamPaths, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(paths.root))
    except ValueError:
        return str(path.resolve())
