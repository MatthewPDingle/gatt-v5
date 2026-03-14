#!/usr/bin/env python3
"""Task-aware gameplay verification gate for v5."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PROFILE_ALIASES = {
    "role_default": "gameplay_capture_reset",
    "gameplay_full_smoke": "gameplay_capture_reset",
    "gameplay_turn_flow": "gameplay_turn_loop",
}

PROFILE_CONFIGS = {
    "gameplay_scaffold": "scripts/qa/gameplay_smoke.bootstrap.config.json",
    "gameplay_board_render": "scripts/qa/gameplay_smoke.board_render.config.json",
    "gameplay_turn_loop": "scripts/qa/gameplay_smoke.turn_loop.config.json",
    "gameplay_capture_reset": "scripts/qa/gameplay_smoke.config.json",
}

REQUIRED_SPEC_SECTIONS = (
    "## Board Structure",
    "## Turn Flow",
    "## Movement Rules",
    "## Capture and Victory",
    "## QA Hooks",
)

REQUIRED_SPEC_SNIPPETS = (
    "window.render_game_to_text()",
    "window.advanceTime(ms)",
    "`#game-canvas`",
    "`[data-game-start]`",
    "`[data-end-turn]`",
    "`[data-turn-continue]`",
    "`[data-reset-match]`",
)

BOARD_HEADER = "01234567890123456789"
BOARD_ALLOWED_TILES = {".", "~", "#", "X"}


class GateFailure(RuntimeError):
    """Raised when gameplay verification fails."""


def log(message: str) -> None:
    print(f"[gameplay-gate] {message}")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise GateFailure(message)


def read_text(relative_path: str) -> str:
    path = ROOT / relative_path
    require(path.is_file(), f"missing required file: {relative_path}")
    return path.read_text(encoding="utf-8")


def normalize_profile(value: str | None) -> str:
    normalized = str(value or "").strip() or "role_default"
    return PROFILE_ALIASES.get(normalized, normalized)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the gameplay verification gate")
    parser.add_argument("--profile", default=None, help="Override the gameplay verification profile")
    return parser.parse_args(argv)


def selected_profile(args: argparse.Namespace) -> str:
    return normalize_profile(
        args.profile
        or os.environ.get("GAMEPLAY_VERIFICATION_PROFILE")
        or os.environ.get("GATT_TASK_VERIFICATION_PROFILE")
    )


def current_task_label() -> str:
    task_id = str(os.environ.get("GATT_TASK_ID") or "").strip() or "-"
    title = str(os.environ.get("GATT_TASK_TITLE") or "").strip() or "-"
    return f"task={task_id} title={title}"


def run_smoke(config_path: str) -> None:
    require((ROOT / config_path).is_file(), f"verification profile requires smoke config: {config_path}")
    env = os.environ.copy()
    env["GAMEPLAY_SMOKE_CONFIG"] = config_path
    command = ["bash", "scripts/qa/gameplay_smoke.sh"]
    display = " ".join(shlex.quote(part) for part in command)
    log(f"$ GAMEPLAY_SMOKE_CONFIG={config_path} {display}")
    completed = subprocess.run(command, cwd=ROOT, env=env, check=False)
    if completed.returncode != 0:
        raise GateFailure(
            f"smoke verification failed for profile with exit code {completed.returncode}: {config_path}"
        )


def _extract_board_rows(spec_text: str) -> list[str]:
    block_match = re.search(r"```text\s*(.*?)```", spec_text, flags=re.DOTALL)
    require(block_match is not None, "game slice spec is missing the board text block")
    raw_lines = [line.rstrip() for line in block_match.group(1).splitlines() if line.strip()]
    require(raw_lines, "game slice spec board block is empty")
    header = raw_lines[0].strip()
    require(header == BOARD_HEADER, f"expected board header {BOARD_HEADER!r}, found {header!r}")
    rows = raw_lines[1:]
    require(len(rows) == 12, f"expected 12 board rows, found {len(rows)}")
    parsed_rows: list[str] = []
    for index, line in enumerate(rows):
        row_match = re.match(r"^(\d{2})\s+([.~#X]{20})$", line.strip())
        require(row_match is not None, f"invalid board row format: {line!r}")
        row_index = int(row_match.group(1))
        require(row_index == index, f"board row index mismatch: expected {index:02d}, found {row_index:02d}")
        parsed_rows.append(row_match.group(2))
    return parsed_rows


def _extract_coordinate_line(spec_text: str, label: str) -> list[tuple[int, int]]:
    pattern = rf"- {re.escape(label)}:\s*(.+)"
    match = re.search(pattern, spec_text)
    require(match is not None, f"missing coordinate line for {label}")
    coords = [(int(x), int(y)) for x, y in re.findall(r"`\((\d+),(\d+)\)`", match.group(1))]
    require(coords, f"missing coordinates for {label}")
    return coords


def _validate_coordinates(board_rows: list[str], spec_text: str) -> None:
    named_sets = {
        "Blue flag": _extract_coordinate_line(spec_text, "Blue flag"),
        "Red flag": _extract_coordinate_line(spec_text, "Red flag"),
        "Blue unit spawns": _extract_coordinate_line(spec_text, "Blue unit spawns"),
        "Red unit spawns": _extract_coordinate_line(spec_text, "Red unit spawns"),
    }
    require(len(named_sets["Blue flag"]) == 1, "Blue flag must define exactly one coordinate")
    require(len(named_sets["Red flag"]) == 1, "Red flag must define exactly one coordinate")
    require(len(named_sets["Blue unit spawns"]) == 3, "Blue unit spawns must define exactly three coordinates")
    require(len(named_sets["Red unit spawns"]) == 3, "Red unit spawns must define exactly three coordinates")

    for label, coords in named_sets.items():
        for x_value, y_value in coords:
            require(0 <= x_value < 20 and 0 <= y_value < 12, f"{label} coordinate out of bounds: {(x_value, y_value)}")
            require(
                board_rows[y_value][x_value] != "X",
                f"{label} coordinate cannot be on blocked terrain: {(x_value, y_value)}",
            )


def check_gameplay_spec() -> None:
    log("running gameplay_spec checks")
    readme = read_text("README.md")
    require("docs/gameplay/v5-game-slice-spec.md" in readme, "README.md must reference docs/gameplay/v5-game-slice-spec.md")

    spec_text = read_text("docs/gameplay/v5-game-slice-spec.md")
    for snippet in REQUIRED_SPEC_SECTIONS + REQUIRED_SPEC_SNIPPETS:
        require(snippet in spec_text, f"v5 game slice spec is missing required content: {snippet}")

    board_rows = _extract_board_rows(spec_text)
    for row in board_rows:
        require(set(row).issubset(BOARD_ALLOWED_TILES), f"board row contains unsupported terrain codes: {row}")

    _validate_coordinates(board_rows, spec_text)
    log("gameplay_spec checks passed")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    profile = selected_profile(args)
    log(f"profile={profile} {current_task_label()}")

    try:
        if profile == "gameplay_spec":
            check_gameplay_spec()
            return 0

        config_path = PROFILE_CONFIGS.get(profile)
        require(
            config_path is not None,
            "unsupported gameplay verification profile: "
            f"{profile}. Supported profiles: gameplay_spec, gameplay_scaffold, "
            "gameplay_board_render, gameplay_turn_loop, gameplay_capture_reset",
        )
        run_smoke(config_path)
        return 0
    except GateFailure as exc:
        log(f"FAIL: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
