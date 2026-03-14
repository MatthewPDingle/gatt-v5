from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from .bootstrap import init_harness
from .bootstrap_contract import (
    ALLOWED_BOOTSTRAP_SOURCE_FILES,
    DISALLOWED_EXISTING_BOOTSTRAP_STATE_PATHS,
    is_ignored_bootstrap_source_path,
    unexpected_bootstrap_source_paths,
    unexpected_bootstrap_target_root_entries,
    validate_bootstrap_repo_templates,
)
from .paths import resolve_project_root


def build_bootstrap_manifest(repo_root: Path) -> list[tuple[Path, Path]]:
    repo_root = repo_root.resolve()
    validate_bootstrap_repo_templates(repo_root)
    manifest: list[tuple[Path, Path]] = []

    for relative in sorted(ALLOWED_BOOTSTRAP_SOURCE_FILES):
        source = repo_root / relative
        if not source.is_file():
            raise FileNotFoundError(f"Missing bootstrap source file: {source}")
        manifest.append((source, Path(relative)))

    harness_root = repo_root / ".team/harness/src/agent_team_harness"
    if not harness_root.is_dir():
        raise FileNotFoundError(f"Missing harness source directory: {harness_root}")

    for source in sorted(path for path in harness_root.rglob("*") if path.is_file()):
        relative_path = source.relative_to(repo_root)
        if is_ignored_bootstrap_source_path(relative_path.as_posix()):
            continue
        manifest.append((source, relative_path))

    unexpected = unexpected_bootstrap_source_paths([relative.as_posix() for _, relative in manifest])
    if unexpected:
        joined = ", ".join(unexpected)
        raise ValueError(f"Bootstrap manifest violates allowlist: {joined}")

    return manifest


def find_existing_product_artifacts(target_root: Path) -> list[str]:
    if not target_root.exists():
        return []
    entries = [path.relative_to(target_root).as_posix() for path in target_root.iterdir()]
    return unexpected_bootstrap_target_root_entries(entries)


def find_existing_bootstrap_state(target_root: Path) -> list[str]:
    if not target_root.exists():
        return []

    existing: list[str] = []
    for relative in sorted(DISALLOWED_EXISTING_BOOTSTRAP_STATE_PATHS):
        if (target_root / relative).exists():
            existing.append(relative)
    return existing


def install_bootstrap(repo_root: Path, target_root: Path) -> dict[str, list[str]]:
    repo_root = repo_root.resolve()
    target_root = target_root.resolve()

    leaked_entries = find_existing_product_artifacts(target_root)
    existing_bootstrap_state = find_existing_bootstrap_state(target_root)
    if leaked_entries or existing_bootstrap_state:
        details: list[str] = []
        if leaked_entries:
            details.append(f"scoped product artifacts: {', '.join(leaked_entries)}")
        if existing_bootstrap_state:
            details.append(f"existing harness/planning state: {', '.join(existing_bootstrap_state)}")
        raise ValueError(
            "Refusing bootstrap into a target that already contains "
            + "; ".join(details)
            + ". Start from an empty folder or remove the stale entries first."
        )

    target_root.mkdir(parents=True, exist_ok=True)

    copied: list[str] = []
    for source, relative in build_bootstrap_manifest(repo_root):
        destination = target_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        copied.append(str(destination))

    generated = init_harness(resolve_project_root(str(target_root)), force=False)
    git_generated = _ensure_bootstrap_git_repo(target_root)
    if git_generated:
        generated.extend(git_generated)
    return {
        "copied": copied,
        "generated": generated,
    }


def _ensure_bootstrap_git_repo(target_root: Path) -> list[str]:
    if shutil.which("git") is None:
        return []
    inside = subprocess.run(
        ["git", "-C", str(target_root), "rev-parse", "--is-inside-work-tree"],
        check=False,
        capture_output=True,
        text=True,
    )
    if inside.returncode == 0:
        return []

    subprocess.run(
        ["git", "-C", str(target_root), "init"],
        check=True,
        capture_output=True,
        text=True,
    )

    _ensure_local_git_identity(target_root)

    subprocess.run(
        ["git", "-C", str(target_root), "add", "-A"],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(target_root), "commit", "-m", "Initialize gatt-harness bootstrap"],
        check=True,
        capture_output=True,
        text=True,
    )
    return [str(target_root / ".git")]


def _ensure_local_git_identity(target_root: Path) -> None:
    defaults = {
        "user.name": "gatt-harness bootstrap",
        "user.email": "bootstrap@gatt.local",
    }
    for key, value in defaults.items():
        current = subprocess.run(
            ["git", "-C", str(target_root), "config", "--get", key],
            check=False,
            capture_output=True,
            text=True,
        )
        if current.returncode == 0 and current.stdout.strip():
            continue
        subprocess.run(
            ["git", "-C", str(target_root), "config", key, value],
            check=True,
            capture_output=True,
            text=True,
        )
