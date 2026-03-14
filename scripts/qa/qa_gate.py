#!/usr/bin/env python3
"""Run the cross-project v5 QA gate."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class GateFailure(RuntimeError):
    """Raised when a QA gate check fails."""


def log(message: str) -> None:
    print(f"[qa] {message}")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise GateFailure(message)


def read_text(relative_path: str) -> str:
    path = ROOT / relative_path
    require(path.is_file(), f"missing required file: {relative_path}")
    return path.read_text(encoding="utf-8")


def run_command(command: list[str], *, env: dict[str, str] | None = None) -> None:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    display = " ".join(shlex.quote(part) for part in command)
    log(f"$ {display}")
    completed = subprocess.run(command, cwd=ROOT, env=merged_env, check=False)
    if completed.returncode != 0:
        raise GateFailure(f"command failed with exit code {completed.returncode}: {display}")


def load_config() -> dict:
    raw = read_text("team.config.yaml")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise GateFailure(f"team.config.yaml must remain JSON-compatible for the QA gate: {exc}") from exc


def check_bootstrap_contract() -> None:
    log("checking bootstrap and harness contract")
    readme = read_text("README.md")
    for snippet in [
        "combined repo with three layers",
        "Bootstrap installs only the reusable harness/viewer scaffolding and neutral planning files.",
        "Runtime stays stopped until the operator explicitly approves `./teamctl start`.",
    ]:
        require(snippet in readme, f"README.md is missing bootstrap guidance: {snippet}")

    config = load_config()
    require(config.get("startup", {}).get("worker_lifecycle") == "on_demand", "team.config.yaml must keep startup.worker_lifecycle=on_demand")
    require(
        config.get("worker_execution", {}).get("mode") == "codex_then_test_gate",
        "team.config.yaml must keep worker_execution.mode=codex_then_test_gate",
    )

    roles = {role.get("name") for role in config.get("roles", []) if isinstance(role, dict)}
    require(
        {"harness", "viewer", "gameplay", "qa"}.issubset(roles),
        "team.config.yaml must define harness, viewer, gameplay, and qa roles",
    )

    run_command(["./teamctl", "doctor"])
    run_command(["python3", "-m", "compileall", ".team/harness/src"])
    run_command(
        ["python3", "-m", "unittest", "discover", "-s", ".team/harness/tests", "-p", "test_*.py"],
        env={"PYTHONPATH": ".team/harness/src"},
    )


def check_viewer_touchpoints() -> None:
    log("checking viewer touchpoints")
    viewer_html = read_text(".team/viewer-web/activity_viewer.html")
    for snippet in [
        'aria-label="Live lane health table"',
        'aria-label="Attention lanes table"',
        'aria-label="Blocked work table"',
        'aria-label="Operator activity feed"',
        'aria-label="Recent activity feed"',
        'aria-label="Role task progress table"',
        '"/.team/logs/activity_snapshot.json"',
        '"/.team/logs/activity_summary.md"',
        '"/.team/logs/activity_events.csv"',
        "parked on-demand lanes",
    ]:
        require(snippet in viewer_html, f"Activity Viewer is missing required QA touchpoint: {snippet}")


def check_asset_flow() -> None:
    log("checking gameplay asset flow")
    inventory = read_text("docs/gameplay/capture-the-flag-asset-inventory.md")
    for snippet in [
        "Recommended Import Subset",
        "Rebuild Command",
        "python3 scripts/gameplay/catalog_capture_the_flag_assets.py",
        "/home/therealpananon/capture-the-flag",
    ]:
        require(snippet in inventory, f"asset inventory doc is missing required guidance: {snippet}")

    manifest = json.loads(read_text("docs/gameplay/capture-the-flag-asset-manifest.json"))
    coverage = manifest.get("selection_summary", {}).get("selected_map_coverage", {})
    require(coverage.get("coverage_percent") == 100.0, "asset manifest must keep 100% selected map coverage")
    require(
        coverage.get("selected_unique_raw_code_count") == coverage.get("all_shareware_unique_raw_code_count"),
        "asset manifest selected-map coverage must match all-shareware coverage",
    )
    require(manifest.get("catalog_counts", {}).get("import_recommended") == 6, "asset manifest must keep six recommended imports")

    with tempfile.TemporaryDirectory(prefix="qa-asset-manifest-", dir=ROOT) as temp_dir:
        output_path = Path(temp_dir) / "manifest.json"
        run_command(
            [
                "python3",
                "scripts/gameplay/catalog_capture_the_flag_assets.py",
                "--legacy-root",
                "/home/therealpananon/capture-the-flag",
                "--output",
                str(output_path),
            ]
        )
        rebuilt = json.loads(output_path.read_text(encoding="utf-8"))
        require(rebuilt == manifest, "checked-in asset manifest does not match regenerated output")


def check_gameplay_smoke_contract() -> None:
    log("checking gameplay smoke contract")
    require((ROOT / "scripts/qa/gameplay_gate.sh").is_file(), "missing gameplay gate wrapper: scripts/qa/gameplay_gate.sh")
    require((ROOT / "scripts/qa/gameplay_gate.py").is_file(), "missing gameplay gate selector: scripts/qa/gameplay_gate.py")
    require((ROOT / "scripts/qa/gameplay_smoke.sh").is_file(), "missing gameplay smoke runner: scripts/qa/gameplay_smoke.sh")
    require((ROOT / "scripts/qa/gameplay_smoke.spec.cjs").is_file(), "missing gameplay smoke script: scripts/qa/gameplay_smoke.spec.cjs")

    contract = read_text("docs/qa/gameplay_smoke_contract.md")
    for snippet in [
        "GATT_TASK_VERIFICATION_PROFILE",
        "window.render_game_to_text()",
        "window.advanceTime(ms)",
        "scripts/qa/gameplay_smoke.config.json",
        "GAMEPLAY_SMOKE_CONFIG=scripts/qa/fixtures/gameplay-smoke/config.json",
    ]:
        require(snippet in contract, f"gameplay smoke contract is missing required guidance: {snippet}")

    profiles_doc = read_text("docs/qa/gameplay_verification_profiles.md")
    for snippet in [
        "gameplay_spec",
        "gameplay_scaffold",
        "gameplay_board_render",
        "gameplay_turn_loop",
        "gameplay_capture_reset",
        "./teamctl task set-verification",
    ]:
        require(snippet in profiles_doc, f"gameplay verification profiles doc is missing required guidance: {snippet}")

    run_command(
        ["bash", "scripts/qa/gameplay_smoke.sh"],
        env={"GAMEPLAY_SMOKE_CONFIG": "scripts/qa/fixtures/gameplay-smoke/config.json"},
    )


def main() -> int:
    try:
        check_bootstrap_contract()
        check_viewer_touchpoints()
        check_asset_flow()
        check_gameplay_smoke_contract()
    except GateFailure as exc:
        log(f"FAIL: {exc}")
        return 1

    log("PASS: cross-project QA gate is green")
    return 0


if __name__ == "__main__":
    sys.exit(main())
