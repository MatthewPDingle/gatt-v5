from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

DEFAULT_REQUEST_TEMPLATE = """# Project Request

Describe what this agent team should deliver.

## Goal
- 

## Deliverables
- 

## Out Of Scope
- 

## Constraints
- 

## Acceptance Criteria
- 
"""

NEUTRAL_REQUEST_REQUIRED_HEADINGS = (
    "# Project Request",
    "## Goal",
    "## Deliverables",
    "## Out Of Scope",
    "## Constraints",
    "## Acceptance Criteria",
)

REQUIRED_BOOTSTRAP_REQUEST_SNIPPETS = (
    "Confirm doctor checks are all passing.",
    "Start onboarding interview immediately and gather full project scope.",
    "Summarize scope and ask for my explicit confirmation.",
    "Update `.team/planning/request.md` with the confirmed goal, deliverables, out-of-scope items, constraints, and acceptance criteria.",
    "Update `team.config.yaml` roles and test gates for this project.",
    "Create initial project tasks with `./teamctl task create ...`.",
    "Show `./teamctl task list`.",
    "Do **not** start autonomous runtime until I explicitly approve.",
    "do not reuse them as authoritative scope input",
)

REQUIRED_AGENTS_SNIPPETS = (
    "## First-Session Behavior (Mandatory)",
    ".team/planning/tasks.json has zero active project tasks (or only placeholder/bootstrap tasks).",
    "Run `./teamctl doctor` and report pass/fail.",
    "Update `.team/planning/request.md` with the confirmed scope.",
    "Update `team.config.yaml` roles/test gates to match the project.",
    "Show `./teamctl task list`.",
    "Ask for explicit approval before running `./teamctl start`.",
    "## Fresh-Project Guardrails",
    "do not treat them as confirmed scope",
    "Do not treat preexisting scoped request/task content as confirmed project scope.",
)

# These terms come from the stale v3/v4 artifacts that leaked into bootstrapped workspaces.
PRESELECTED_PRODUCT_SENTINELS = (
    "connect four",
    "ai ladder",
    "elo",
    "arena backend",
    "gameplay ui",
    "bot tiers",
    "match schema",
)

LEGACY_BOOTSTRAP_SOURCE_SENTINELS = (
    "gpt53-agent-team-test-v2",
)

BOOTSTRAP_PLACEHOLDER_TASK_KIND = "bootstrap_placeholder"
TERMINAL_TASK_STATES = frozenset({"done", "canceled"})

# A neutral bootstrap may install only the reusable harness runtime plus operator instructions.
ALLOWED_BOOTSTRAP_SOURCE_FILES = frozenset(
    {
        "AGENTS.md",
        "AGENT_TEAM_BOOTSTRAP_REQUEST.md",
        "teamctl",
    }
)
ALLOWED_BOOTSTRAP_SOURCE_PREFIXES = (
    ".team/harness/src/agent_team_harness/",
)
DISALLOWED_BOOTSTRAP_TARGET_ROOT_ENTRIES = frozenset(
    {
        "src",
        "test",
        "tests",
        "docs",
        "arena_backend",
        "package.json",
        "pyproject.toml",
        "requirements-dev.txt",
        "progress.md",
    }
)
DISALLOWED_EXISTING_BOOTSTRAP_STATE_PATHS = frozenset(
    {
        "AGENTS.md",
        "AGENT_TEAM_BOOTSTRAP_REQUEST.md",
        "teamctl",
        "team.config.yaml",
        ".team/harness",
        ".team/planning/project-plan.md",
        ".team/planning/request.md",
        ".team/planning/tasks.json",
        ".team/planning/tasks.lock",
    }
)
IGNORED_BOOTSTRAP_SOURCE_SEGMENTS = frozenset({"__pycache__"})
IGNORED_BOOTSTRAP_SOURCE_SUFFIXES = frozenset({".pyc", ".pyo"})
IGNORED_BOOTSTRAP_SOURCE_FILENAMES = frozenset({".DS_Store"})


def find_preselected_product_terms(text: str) -> list[str]:
    normalized = " ".join(text.lower().split())
    return [term for term in PRESELECTED_PRODUCT_SENTINELS if term in normalized]


def _normalize_template_text(text: str) -> str:
    normalized = text.lower()
    for marker in ("`", "*"):
        normalized = normalized.replace(marker, "")
    return " ".join(normalized.split())


def _missing_required_snippets(text: str, required_snippets: Iterable[str]) -> list[str]:
    normalized = _normalize_template_text(text)
    missing = []
    for snippet in required_snippets:
        if _normalize_template_text(snippet) not in normalized:
            missing.append(snippet)
    return missing


def _out_of_order_required_snippets(text: str, required_snippets: Iterable[str]) -> list[str]:
    normalized = _normalize_template_text(text)
    misplaced: list[str] = []
    last_position = -1
    for snippet in required_snippets:
        current_position = normalized.find(_normalize_template_text(snippet))
        if current_position == -1:
            continue
        if current_position < last_position:
            misplaced.append(snippet)
            continue
        last_position = current_position
    return misplaced


def is_neutral_bootstrap_request(text: str) -> bool:
    return all(heading in text for heading in NEUTRAL_REQUEST_REQUIRED_HEADINGS) and not find_preselected_product_terms(text)


def bootstrap_request_prompt_issues(text: str, *, expected_install_command: str) -> list[str]:
    issues: list[str] = []
    missing = _missing_required_snippets(text, REQUIRED_BOOTSTRAP_REQUEST_SNIPPETS)
    if missing:
        issues.append("missing request guidance: " + "; ".join(missing))
    out_of_order = _out_of_order_required_snippets(text, REQUIRED_BOOTSTRAP_REQUEST_SNIPPETS)
    if out_of_order:
        issues.append("out-of-order request guidance: " + "; ".join(out_of_order))

    normalized = _normalize_template_text(text)
    if _normalize_template_text(expected_install_command) not in normalized:
        issues.append(f"missing local bootstrap command: {expected_install_command}")

    legacy_sources = [term for term in LEGACY_BOOTSTRAP_SOURCE_SENTINELS if term in normalized]
    if legacy_sources:
        issues.append("legacy bootstrap source references present: " + ", ".join(sorted(legacy_sources)))

    scoped_terms = find_preselected_product_terms(text)
    if scoped_terms:
        issues.append("scoped product terms present: " + ", ".join(sorted(scoped_terms)))

    return issues


def agents_prompt_issues(text: str) -> list[str]:
    issues: list[str] = []
    missing = _missing_required_snippets(text, REQUIRED_AGENTS_SNIPPETS)
    if missing:
        issues.append("missing AGENTS guidance: " + "; ".join(missing))
    out_of_order = _out_of_order_required_snippets(text, REQUIRED_AGENTS_SNIPPETS)
    if out_of_order:
        issues.append("out-of-order AGENTS guidance: " + "; ".join(out_of_order))

    scoped_terms = find_preselected_product_terms(text)
    if scoped_terms:
        issues.append("scoped product terms present: " + ", ".join(sorted(scoped_terms)))

    return issues


def validate_bootstrap_repo_templates(repo_root: Path) -> None:
    repo_root = repo_root.resolve()
    request_path = repo_root / "AGENT_TEAM_BOOTSTRAP_REQUEST.md"
    agents_path = repo_root / "AGENTS.md"

    request_text = request_path.read_text(encoding="utf-8")
    expected_command = f"`{repo_root / 'scripts' / 'bootstrap_project.sh'} .`"
    request_issues = bootstrap_request_prompt_issues(request_text, expected_install_command=expected_command)
    if request_issues:
        raise ValueError(f"Bootstrap request template is not neutral: {'; '.join(request_issues)}")

    agents_text = agents_path.read_text(encoding="utf-8")
    agents_issues = agents_prompt_issues(agents_text)
    if agents_issues:
        raise ValueError(f"AGENTS.md bootstrap guidance is not neutral: {'; '.join(agents_issues)}")


def normalize_bootstrap_source_path(path: str) -> str:
    normalized = PurePosixPath(path.strip()).as_posix()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized.startswith("/"):
        normalized = normalized[1:]
    return normalized


def is_ignored_bootstrap_source_path(path: str) -> bool:
    normalized = normalize_bootstrap_source_path(path)
    pure_path = PurePosixPath(normalized)
    if pure_path.name in IGNORED_BOOTSTRAP_SOURCE_FILENAMES:
        return True
    if pure_path.suffix in IGNORED_BOOTSTRAP_SOURCE_SUFFIXES:
        return True
    return any(part in IGNORED_BOOTSTRAP_SOURCE_SEGMENTS for part in pure_path.parts)


def is_allowed_bootstrap_source_path(path: str) -> bool:
    normalized = normalize_bootstrap_source_path(path)
    if normalized in ALLOWED_BOOTSTRAP_SOURCE_FILES:
        return True
    return any(normalized.startswith(prefix) for prefix in ALLOWED_BOOTSTRAP_SOURCE_PREFIXES)


def unexpected_bootstrap_source_paths(paths: Iterable[str]) -> list[str]:
    unexpected = {
        normalize_bootstrap_source_path(path)
        for path in paths
        if not is_ignored_bootstrap_source_path(path) and not is_allowed_bootstrap_source_path(path)
    }
    return sorted(unexpected)


def unexpected_bootstrap_target_root_entries(paths: Iterable[str]) -> list[str]:
    unexpected = set()
    for path in paths:
        normalized = normalize_bootstrap_source_path(path)
        if not normalized:
            continue
        top_level = PurePosixPath(normalized).parts[0]
        if top_level in DISALLOWED_BOOTSTRAP_TARGET_ROOT_ENTRIES:
            unexpected.add(top_level)
    return sorted(unexpected)


def is_bootstrap_placeholder_task(task: Mapping[str, Any]) -> bool:
    kind = task.get("kind")
    if kind == BOOTSTRAP_PLACEHOLDER_TASK_KIND:
        return True
    title = str(task.get("title", "")).strip().lower()
    return title.startswith("bootstrap ") and "lane readiness" in title


def active_project_tasks(tasks: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    active: list[dict[str, Any]] = []
    for task in tasks:
        state = str(task.get("state", "")).strip().lower()
        if state in TERMINAL_TASK_STATES or is_bootstrap_placeholder_task(task):
            continue
        active.append(dict(task))
    return active
