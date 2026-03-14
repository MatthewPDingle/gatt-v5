from __future__ import annotations

import codecs
import json
import os
import selectors
import shutil
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from .config import RoleConfig, TeamConfig
from .events import EventStore, utc_now
from .on_demand import current_assigned_task, is_executable_task_state, task_claim_required
from .paths import TeamPaths
from .reviews import is_agent_review_task
from .runtime_utils import remove_pid, stop_requested, write_pid
from .tasks import TaskStore, task_parent_task_id, task_verification_profile
from .worktrees import TaskWorkspace, prepare_task_workspace, reconcile_task_worktrees

OUTPUT_TAIL_MAX_CHARS = 2000
STREAM_CHUNK_BYTES = 4096
STREAM_POLL_SECONDS = 0.2
PROGRESS_CHECKIN_PREFIX = "GATT_CHECKIN "
TASK_SIGNAL_PREFIX = "GATT_SIGNAL "
PROGRESS_CHECKIN_KINDS = frozenset({"start", "progress", "milestone", "risk", "decision", "final"})
TASK_SIGNAL_SEVERITIES = frozenset({"info", "watch", "warning", "critical"})
TASK_SIGNAL_ACTIONS = frozenset({"continue", "review_soon", "stop_and_block"})
TASK_SIGNAL_NAMES = frozenset({"needs_decision", "stuck", "loop_risk", "blocked_external"})


@dataclass(frozen=True)
class CommandResult:
    status: str
    returncode: int
    duration_seconds: int
    output_tail: str
    artifacts: dict[str, Any] | None = None
    signal: dict[str, Any] | None = None


@dataclass
class StreamProtocolState:
    line_buffer: str = ""
    stop_signal: dict[str, Any] | None = None


@dataclass(frozen=True)
class CycleArtifacts:
    cycle_dir: Path
    manifest_path: Path
    live_log_path: Path

    def payload(self, *, paths: TeamPaths) -> dict[str, str]:
        return {
            "cycle_dir": _display_path(paths, self.cycle_dir),
            "cycle_manifest_path": _display_path(paths, self.manifest_path),
            "live_log_path": _display_path(paths, self.live_log_path),
        }


def _build_task_runtime_context(task: dict[str, Any]) -> dict[str, Any]:
    parent_task_id = task_parent_task_id(task)
    context = {
        "id": str(task.get("id") or ""),
        "title": str(task.get("title") or ""),
        "role": str(task.get("role") or ""),
        "state": str(task.get("state") or ""),
        "assigned_role": str(task.get("assigned_role") or ""),
        "kind": str(task.get("kind") or ""),
        "description": str(task.get("description") or ""),
        "verification_profile": task_verification_profile(task),
        "parent_task_id": parent_task_id,
    }
    intake = task.get("intake")
    if isinstance(intake, dict):
        context["intake"] = dict(intake)
    return context


def _task_runtime_env(*, phase: str, task_context: dict[str, Any], task_context_path: Path) -> dict[str, str]:
    env = {
        "GATT_TASK_PHASE": phase,
        "GATT_TASK_ID": str(task_context.get("id") or ""),
        "GATT_TASK_ROLE": str(task_context.get("role") or ""),
        "GATT_TASK_TITLE": str(task_context.get("title") or ""),
        "GATT_TASK_KIND": str(task_context.get("kind") or ""),
        "GATT_TASK_VERIFICATION_PROFILE": str(task_context.get("verification_profile") or "role_default"),
        "GATT_TASK_CONTEXT_PATH": str(task_context_path),
    }
    parent_task_id = task_context.get("parent_task_id")
    if parent_task_id not in (None, ""):
        env["GATT_TASK_PARENT_ID"] = str(parent_task_id)
    return env


def run_worker(paths: TeamPaths, config: TeamConfig, *, role: str, resume: bool) -> None:
    role_cfg = _role_config(config, role)
    events = EventStore(paths)
    tasks = TaskStore(paths, events)
    tasks.ensure_exists()
    write_pid(paths, f"worker_{role}", pid=os.getpid())
    launched_at = time.monotonic()

    if not resume:
        events.append(
            "restart_reason",
            role=role,
            task_id=None,
            cycle_id=None,
            data={"reason": "startup_no_resume"},
        )

    try:
        while not stop_requested(paths):
            task = _current_task_for_role(tasks, role)
            if task is None:
                if _should_exit_idle_on_demand(config, task_state=None, launched_at=launched_at):
                    break
                events.append(
                    "heartbeat",
                    role=role,
                    task_id=None,
                    cycle_id=None,
                    data={"status": "idle"},
                )
                time.sleep(config.timeouts.heartbeat_seconds)
                continue

            task_id = str(task["id"])
            state = str(task["state"])

            if state in {"canceled", "done"}:
                if _should_exit_idle_on_demand(config, task_state=state, launched_at=launched_at):
                    break
                time.sleep(1)
                continue

            if state == "review":
                if _should_exit_idle_on_demand(config, task_state=state, launched_at=launched_at):
                    break
                events.append(
                    "heartbeat",
                    role=role,
                    task_id=task_id,
                    cycle_id=None,
                    data={"status": "awaiting_review"},
                )
                time.sleep(config.timeouts.heartbeat_seconds)
                continue

            if state == "blocked":
                if _should_exit_idle_on_demand(config, task_state=state, launched_at=launched_at):
                    break
                events.append(
                    "heartbeat",
                    role=role,
                    task_id=task_id,
                    cycle_id=None,
                    data={"status": "blocked"},
                )
                time.sleep(config.timeouts.heartbeat_seconds)
                continue

            if task_claim_required(task, role):
                tasks.transition(
                    task_id=task_id,
                    to_state="in_progress",
                    actor=role,
                    reason="worker started task",
                    evidence=None,
                    override_no_review=False,
                )
                events.append(
                    "task_claimed",
                    role=role,
                    task_id=task_id,
                    cycle_id=None,
                    data={
                        "actor": role,
                        "claim_type": "worker_start",
                        "assigned_role": role,
                        "from_state": "todo",
                        "to_state": "in_progress",
                    },
                )
                task = tasks.get_task(task_id)
                state = str(task["state"])

            cycle_id = f"cycle-{uuid.uuid4().hex[:12]}"
            workspace = prepare_task_workspace(paths, task=task, role=role)
            workspace_payload = workspace.payload(paths=paths)
            cycle_artifacts = _create_cycle_artifacts(paths=paths, role=role, cycle_id=cycle_id)
            task_context = _build_task_runtime_context(task)
            task_context_path = _write_task_context_artifact(
                cycle_artifacts=cycle_artifacts,
                task_context=task_context,
            )
            cycle_manifest = _init_cycle_manifest(
                paths=paths,
                cycle_artifacts=cycle_artifacts,
                role=role,
                task_id=task_id,
                cycle_id=cycle_id,
                worker_mode=config.worker_execution.mode,
                test_gate=role_cfg.test_gate,
                workspace=workspace,
                task_context=task_context,
                task_context_path=task_context_path,
            )
            events.append(
                "worker_cycle_start",
                role=role,
                task_id=task_id,
                cycle_id=cycle_id,
                data={
                    "worker_mode": config.worker_execution.mode,
                    "test_gate": role_cfg.test_gate,
                    "workspace": workspace_payload,
                    "artifacts": cycle_artifacts.payload(paths=paths),
                },
            )

            work_result: CommandResult | None = None
            if config.worker_execution.mode == "codex_then_test_gate":
                codex_prompt = _build_codex_prompt(paths=paths, workspace=workspace, role=role, task=task)
                try:
                    codex_command = _resolve_codex_command(
                        template=config.worker_execution.codex_command,
                        project_root=workspace.root,
                        canonical_project_root=paths.root,
                        role=role,
                        task_id=task_id,
                    )
                    work_result = _run_codex_work_command(
                        command=codex_command,
                        prompt=codex_prompt,
                        cwd=workspace.root,
                        cycle_id=cycle_id,
                        role=role,
                        task_id=task_id,
                        events=events,
                        task_store=tasks,
                        heartbeat_seconds=config.timeouts.heartbeat_seconds,
                        timeout_seconds=config.timeouts.cycle_seconds,
                        paths=paths,
                        phase="work",
                        cycle_artifacts=cycle_artifacts,
                        task_context=task_context,
                        task_context_path=task_context_path,
                    )
                except Exception as exc:
                    codex_command = config.worker_execution.codex_command
                    work_result = CommandResult(
                        status="error",
                        returncode=126,
                        duration_seconds=0,
                        output_tail=str(exc),
                        artifacts=_error_artifacts_payload(
                            paths=paths,
                            cycle_artifacts=cycle_artifacts,
                            phase="work",
                        ),
                    )
                work_data = {
                    "command": codex_command,
                    "status": work_result.status,
                    "returncode": work_result.returncode,
                    "duration_seconds": work_result.duration_seconds,
                    "output_tail": work_result.output_tail,
                    "workspace": workspace_payload,
                }
                if work_result.signal:
                    work_data["signal"] = work_result.signal
                _attach_artifacts(work_data, work_result.artifacts)
                _record_cycle_command(
                    cycle_artifacts=cycle_artifacts,
                    cycle_manifest=cycle_manifest,
                    phase="work",
                    command=codex_command,
                    result=work_result,
                )
                events.append(
                    "work_result",
                    role=role,
                    task_id=task_id,
                    cycle_id=cycle_id,
                    data=work_data,
                )
                tasks.set_last_result(task_id=task_id, result_type="work", result=work_data)

                latest = tasks.get_task(task_id)
                latest_state = str(latest.get("state"))

                if latest_state == "canceled":
                    _finish_cycle(
                        paths=paths,
                        events=events,
                        cycle_artifacts=cycle_artifacts,
                        cycle_manifest=cycle_manifest,
                        role=role,
                        task_id=task_id,
                        cycle_id=cycle_id,
                        status="canceled_mid_cycle",
                        task_state=latest_state,
                    )
                    time.sleep(1)
                    continue

                if work_result.status != "pass":
                    predicted_task_state = "blocked" if latest_state == "in_progress" else latest_state
                    _write_cycle_manifest_finish(
                        cycle_artifacts=cycle_artifacts,
                        cycle_manifest=cycle_manifest,
                        status=f"work_{work_result.status}",
                        task_state=predicted_task_state,
                    )
                    if latest_state == "in_progress":
                        block_reason = f"codex work failed ({work_result.status})"
                        if work_result.status == "signal_stop":
                            block_reason = _signal_block_reason(
                                signal_payload=work_result.signal,
                                fallback="worker signaled stop during codex work",
                            )
                        tasks.transition(
                            task_id=task_id,
                            to_state="blocked",
                            actor=role,
                            reason=block_reason,
                            evidence=None,
                            override_no_review=False,
                        )

                    push_data = {
                        "status": "not_attempted",
                        "reason": (
                            "task blocked by worker signal"
                            if work_result.status == "signal_stop"
                            else "task blocked by failed codex work cycle"
                        ),
                    }
                    events.append(
                        "push_result",
                        role=role,
                        task_id=task_id,
                        cycle_id=cycle_id,
                        data=push_data,
                    )
                    tasks.set_last_result(task_id=task_id, result_type="push", result=push_data)
                    _finish_cycle(
                        paths=paths,
                        events=events,
                        cycle_artifacts=cycle_artifacts,
                        cycle_manifest=cycle_manifest,
                        role=role,
                        task_id=task_id,
                        cycle_id=cycle_id,
                        status=f"work_{work_result.status}",
                        task_state=str(tasks.get_task(task_id).get("state") or latest_state),
                    )
                    if _should_exit_idle_on_demand(
                        config,
                        task_state=str(tasks.get_task(task_id).get("state") or latest_state),
                        launched_at=launched_at,
                    ):
                        break
                    time.sleep(1)
                    continue

            test_result = _run_gate_command(
                command=role_cfg.test_gate,
                cwd=workspace.root,
                cycle_id=cycle_id,
                role=role,
                task_id=task_id,
                events=events,
                task_store=tasks,
                heartbeat_seconds=config.timeouts.heartbeat_seconds,
                timeout_seconds=config.timeouts.cycle_seconds,
                paths=paths,
                phase="test",
                cycle_artifacts=cycle_artifacts,
                task_context=task_context,
                task_context_path=task_context_path,
            )

            test_data = {
                "command": role_cfg.test_gate,
                "status": test_result.status,
                "returncode": test_result.returncode,
                "duration_seconds": test_result.duration_seconds,
                "output_tail": test_result.output_tail,
                "workspace": workspace_payload,
            }
            if test_result.signal:
                test_data["signal"] = test_result.signal
            if work_result is not None:
                test_data["work_duration_seconds"] = work_result.duration_seconds
            _attach_artifacts(test_data, test_result.artifacts)
            _record_cycle_command(
                cycle_artifacts=cycle_artifacts,
                cycle_manifest=cycle_manifest,
                phase="test",
                command=role_cfg.test_gate,
                result=test_result,
            )
            events.append(
                "test_result",
                role=role,
                task_id=task_id,
                cycle_id=cycle_id,
                data=test_data,
            )
            tasks.set_last_result(task_id=task_id, result_type="test", result=test_data)

            latest = tasks.get_task(task_id)
            latest_state = str(latest.get("state") or "")

            if latest_state == "canceled":
                _finish_cycle(
                    paths=paths,
                    events=events,
                    cycle_artifacts=cycle_artifacts,
                    cycle_manifest=cycle_manifest,
                    role=role,
                    task_id=task_id,
                    cycle_id=cycle_id,
                    status="canceled_mid_cycle",
                    task_state=latest_state,
                )
                time.sleep(1)
                continue

            if test_result.status == "pass":
                evidence = (
                    f"test gate pass in {cycle_id}; returncode={test_result.returncode}; "
                    f"duration={test_result.duration_seconds}s"
                )
                if work_result is not None:
                    evidence = evidence + f"; codex_work_duration={work_result.duration_seconds}s"
                evidence = evidence + f"; artifacts={cycle_artifacts.payload(paths=paths)['cycle_manifest_path']}"
                predicted_task_state = "review" if latest_state == "in_progress" else latest_state
                _write_cycle_manifest_finish(
                    cycle_artifacts=cycle_artifacts,
                    cycle_manifest=cycle_manifest,
                    status="ok",
                    task_state=predicted_task_state,
                )

                if latest_state == "in_progress":
                    tasks.transition(
                        task_id=task_id,
                        to_state="review",
                        actor=role,
                        reason="worker completed cycle; ready for review",
                        evidence=evidence,
                        override_no_review=False,
                    )

                push_data = {
                    "status": "skipped",
                    "reason": "no push command configured in MVP",
                }
                events.append(
                    "push_result",
                    role=role,
                    task_id=task_id,
                    cycle_id=cycle_id,
                    data=push_data,
                )
                tasks.set_last_result(task_id=task_id, result_type="push", result=push_data)
                finish_status = "ok"
            elif test_result.status == "aborted_canceled":
                finish_status = "aborted_canceled"
            else:
                predicted_task_state = "blocked" if latest_state == "in_progress" else latest_state
                _write_cycle_manifest_finish(
                    cycle_artifacts=cycle_artifacts,
                    cycle_manifest=cycle_manifest,
                    status=test_result.status,
                    task_state=predicted_task_state,
                )
                if latest_state == "in_progress":
                    block_reason = f"test gate failed ({test_result.status})"
                    if test_result.status == "signal_stop":
                        block_reason = _signal_block_reason(
                            signal_payload=test_result.signal,
                            fallback="worker signaled stop during test gate",
                        )
                    tasks.transition(
                        task_id=task_id,
                        to_state="blocked",
                        actor=role,
                        reason=block_reason,
                        evidence=None,
                        override_no_review=False,
                    )

                push_data = {
                    "status": "not_attempted",
                    "reason": (
                        "task blocked by worker signal"
                        if test_result.status == "signal_stop"
                        else "task blocked by failed test gate"
                    ),
                }
                events.append(
                    "push_result",
                    role=role,
                    task_id=task_id,
                    cycle_id=cycle_id,
                    data=push_data,
                )
                tasks.set_last_result(task_id=task_id, result_type="push", result=push_data)
                finish_status = test_result.status

            _finish_cycle(
                paths=paths,
                events=events,
                cycle_artifacts=cycle_artifacts,
                cycle_manifest=cycle_manifest,
                role=role,
                task_id=task_id,
                cycle_id=cycle_id,
                status=finish_status,
                task_state=str(tasks.get_task(task_id).get("state") or latest_state),
            )
            reconcile_task_worktrees(paths, tasks.list_tasks())
            if _should_exit_idle_on_demand(
                config,
                task_state=str(tasks.get_task(task_id).get("state") or latest_state),
                launched_at=launched_at,
            ):
                break
            time.sleep(1)
    finally:
        remove_pid(paths, f"worker_{role}")


def _current_task_for_role(task_store: TaskStore, role: str) -> dict | None:
    return current_assigned_task(task_store.tasks_by_role(role), role)


def _role_config(config: TeamConfig, role: str) -> RoleConfig:
    for role_cfg in config.roles:
        if role_cfg.name == role:
            return role_cfg
    raise ValueError(f"Unknown role {role!r}")


def _run_codex_work_command(
    *,
    command: str,
    prompt: str,
    cwd: Path,
    cycle_id: str,
    role: str,
    task_id: str,
    events: EventStore,
    task_store: TaskStore,
    heartbeat_seconds: int,
    timeout_seconds: int,
    paths: TeamPaths,
    phase: str,
    cycle_artifacts: CycleArtifacts,
    task_context: dict[str, Any],
    task_context_path: Path,
) -> CommandResult:
    return _run_shell_command(
        command=command,
        stdin_text=prompt,
        cwd=cwd,
        cycle_id=cycle_id,
        role=role,
        task_id=task_id,
        events=events,
        task_store=task_store,
        heartbeat_seconds=heartbeat_seconds,
        timeout_seconds=timeout_seconds,
        heartbeat_status="executing_codex_work",
        paths=paths,
        phase=phase,
        cycle_artifacts=cycle_artifacts,
        task_context=task_context,
        task_context_path=task_context_path,
    )


def _run_gate_command(
    *,
    command: str,
    cwd: Path,
    cycle_id: str,
    role: str,
    task_id: str,
    events: EventStore,
    task_store: TaskStore,
    heartbeat_seconds: int,
    timeout_seconds: int,
    paths: TeamPaths,
    phase: str,
    cycle_artifacts: CycleArtifacts,
    task_context: dict[str, Any],
    task_context_path: Path,
) -> CommandResult:
    return _run_shell_command(
        command=command,
        stdin_text=None,
        cwd=cwd,
        cycle_id=cycle_id,
        role=role,
        task_id=task_id,
        events=events,
        task_store=task_store,
        heartbeat_seconds=heartbeat_seconds,
        timeout_seconds=timeout_seconds,
        heartbeat_status="executing_test_gate",
        paths=paths,
        phase=phase,
        cycle_artifacts=cycle_artifacts,
        task_context=task_context,
        task_context_path=task_context_path,
    )


def _run_shell_command(
    *,
    command: str,
    stdin_text: str | None,
    cwd: Path,
    cycle_id: str,
    role: str,
    task_id: str,
    events: EventStore,
    task_store: TaskStore,
    heartbeat_seconds: int,
    timeout_seconds: int,
    heartbeat_status: str,
    paths: TeamPaths,
    phase: str,
    cycle_artifacts: CycleArtifacts,
    task_context: dict[str, Any],
    task_context_path: Path,
) -> CommandResult:
    started = time.time()
    started_monotonic = time.monotonic()
    started_at = utc_now()
    protocol_state = StreamProtocolState()
    env = os.environ.copy()
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.update(_task_runtime_env(phase=phase, task_context=task_context, task_context_path=task_context_path))
    command_artifacts = _prepare_command_artifacts(
        cycle_artifacts=cycle_artifacts,
        phase=phase,
        stdin_text=stdin_text,
    )
    artifacts_payload = _command_artifacts_payload(
        paths=paths,
        cycle_artifacts=cycle_artifacts,
        phase=phase,
        command_artifacts=command_artifacts,
    )
    argv = _shell_command_argv(command)
    metadata = {
        "schema_version": "worker-command.v1",
        "phase": phase,
        "role": role,
        "task_id": task_id,
        "cycle_id": cycle_id,
        "command": command,
        "argv": argv,
        "cwd": str(cwd),
        "heartbeat_status": heartbeat_status,
        "started_at": started_at,
        "finished_at": None,
        "duration_seconds": None,
        "status": "running",
        "returncode": None,
        "output_tail": "",
        "artifacts": artifacts_payload,
        "task_context": task_context,
        "task_context_path": _display_path(paths, task_context_path),
    }
    _write_json(command_artifacts["metadata_path"], metadata)
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE if stdin_text is not None else None,
            text=False,
            preexec_fn=os.setsid,
            env=env,
        )
    except Exception as exc:
        return _complete_command_result(
            metadata_path=command_artifacts["metadata_path"],
            metadata=metadata,
            status="error",
            returncode=126,
            duration_seconds=0,
            output_tail=str(exc),
            artifacts=artifacts_payload,
            extra_metadata={"spawn_error": str(exc)},
        )

    live_log_path = cycle_artifacts.live_log_path
    live_log_path.parent.mkdir(parents=True, exist_ok=True)
    live_output = live_log_path.open("a", encoding="utf-8")
    transcript_output = command_artifacts["transcript_path"].open("w", encoding="utf-8")

    if stdin_text is not None and proc.stdin is not None:
        try:
            proc.stdin.write(stdin_text.encode("utf-8"))
            proc.stdin.close()
        except Exception as exc:
            _terminate_proc_group(proc.pid)
            output = _collect_output(proc)
            if output:
                _write_live_output(output, live_output=live_output, transcript_output=transcript_output)
            duration = int(time.time() - started)
            try:
                live_output.close()
            except Exception:
                pass
            try:
                transcript_output.close()
            except Exception:
                pass
            return _complete_command_result(
                metadata_path=command_artifacts["metadata_path"],
                metadata=metadata,
                status="error",
                returncode=125,
                duration_seconds=duration,
                output_tail=output[-OUTPUT_TAIL_MAX_CHARS:],
                artifacts=artifacts_payload,
                extra_metadata={"stdin_error": str(exc)},
            )

    last_heartbeat = 0.0
    last_output_at = started_monotonic
    status: str | None = None
    output_tail = ""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    selector = selectors.DefaultSelector()
    stdout = proc.stdout
    if stdout is not None:
        os.set_blocking(stdout.fileno(), False)
        selector.register(stdout, selectors.EVENT_READ)

    try:
        while True:
            now = time.monotonic()
            silent_seconds = int(max(0.0, now - last_output_at))
            if now - last_heartbeat >= heartbeat_seconds:
                events.append(
                    "heartbeat",
                    role=role,
                    task_id=task_id,
                    cycle_id=cycle_id,
                    data={
                        "status": heartbeat_status,
                        "command": command,
                        "silent_seconds": silent_seconds,
                        "progress_timeout_seconds": timeout_seconds,
                    },
                )
                last_heartbeat = now

            if status is None and stop_requested(paths):
                _terminate_proc_group(proc.pid)
                status = "aborted_stop"

            latest = task_store.get_task(task_id)
            if status is None and latest.get("state") == "canceled":
                _terminate_proc_group(proc.pid)
                status = "aborted_canceled"

            output_tail, saw_output = _stream_process_output(
                selector=selector,
                decoder=decoder,
                output_tail=output_tail,
                live_output=live_output,
                transcript_output=transcript_output,
                protocol_state=protocol_state,
                role=role,
                task_id=task_id,
                cycle_id=cycle_id,
                phase=phase,
                events=events,
                task_store=task_store,
            )
            if saw_output:
                last_output_at = time.monotonic()
                silent_seconds = 0

            if status is None and protocol_state.stop_signal is not None:
                _terminate_proc_group(proc.pid)
                status = "signal_stop"

            if status is None and (time.monotonic() - last_output_at) > timeout_seconds:
                _terminate_proc_group(proc.pid)
                status = "timeout"

            rc = proc.poll()
            if rc is not None and status is None:
                status = "pass" if rc == 0 else "fail"

            if rc is not None and not selector.get_map():
                break

            if rc is None and not selector.get_map():
                time.sleep(STREAM_POLL_SECONDS)

        output_tail = _finalize_output_stream(
            decoder=decoder,
            output_tail=output_tail,
            live_output=live_output,
            transcript_output=transcript_output,
        )
        _flush_protocol_lines(
            protocol_state=protocol_state,
            role=role,
            task_id=task_id,
            cycle_id=cycle_id,
            phase=phase,
            events=events,
            task_store=task_store,
        )
        try:
            rc = proc.wait(timeout=1)
        except Exception:
            rc = proc.returncode if proc.returncode is not None else 124
        duration = int(time.time() - started)
        return _complete_command_result(
            metadata_path=command_artifacts["metadata_path"],
            metadata=metadata,
            status=status or "error",
            returncode=rc,
            duration_seconds=duration,
            output_tail=output_tail[-OUTPUT_TAIL_MAX_CHARS:],
            artifacts=artifacts_payload,
            extra_metadata={
                "progress_timeout_seconds": timeout_seconds,
                "timeout_mode": "output_stall",
                "silent_seconds": int(max(0.0, time.monotonic() - last_output_at)),
            },
            signal=protocol_state.stop_signal if status == "signal_stop" else None,
        )
    except Exception as exc:
        _terminate_proc_group(proc.pid)
        output = _collect_output(proc)
        if output:
            _write_live_output(output, live_output=live_output, transcript_output=transcript_output)
        output_tail = _append_output_tail(output_tail, output)
        duration = int(time.time() - started)
        return _complete_command_result(
            metadata_path=command_artifacts["metadata_path"],
            metadata=metadata,
            status="error",
            returncode=125,
            duration_seconds=duration,
            output_tail=output_tail[-OUTPUT_TAIL_MAX_CHARS:],
            artifacts=artifacts_payload,
            extra_metadata={"exception": str(exc)},
        )
    finally:
        try:
            selector.close()
        except Exception:
            pass
        try:
            live_output.close()
        except Exception:
            pass
        try:
            transcript_output.close()
        except Exception:
            pass


def _create_cycle_artifacts(*, paths: TeamPaths, role: str, cycle_id: str) -> CycleArtifacts:
    cycle_dir = paths.cycle_dir(role=role, cycle_id=cycle_id)
    cycle_dir.mkdir(parents=True, exist_ok=True)
    return CycleArtifacts(
        cycle_dir=cycle_dir,
        manifest_path=cycle_dir / "cycle.json",
        live_log_path=paths.logs_dir / f"worker-{role}.log",
    )


def _init_cycle_manifest(
    *,
    paths: TeamPaths,
    cycle_artifacts: CycleArtifacts,
    role: str,
    task_id: str,
    cycle_id: str,
    worker_mode: str,
    test_gate: str,
    workspace: TaskWorkspace,
    task_context: dict[str, Any],
    task_context_path: Path,
) -> dict[str, Any]:
    manifest = {
        "schema_version": "worker-cycle.v1",
        "role": role,
        "task_id": task_id,
        "cycle_id": cycle_id,
        "worker_mode": worker_mode,
        "test_gate": test_gate,
        "started_at": utc_now(),
        "finished_at": None,
        "status": "running",
        "task_state": None,
        "task_context": task_context,
        "task_context_path": _display_path(paths, task_context_path),
        "workspace": workspace.payload(paths=paths),
        "artifacts": cycle_artifacts.payload(paths=paths),
        "commands": {},
    }
    _write_json(cycle_artifacts.manifest_path, manifest)
    return manifest


def _write_task_context_artifact(*, cycle_artifacts: CycleArtifacts, task_context: dict[str, Any]) -> Path:
    path = cycle_artifacts.cycle_dir / "task-context.json"
    _write_json(path, task_context)
    return path


def _record_cycle_command(
    *,
    cycle_artifacts: CycleArtifacts,
    cycle_manifest: dict[str, Any],
    phase: str,
    command: str,
    result: CommandResult,
) -> None:
    cycle_manifest.setdefault("commands", {})
    cycle_manifest["commands"][phase] = {
        "command": command,
        "status": result.status,
        "returncode": result.returncode,
        "duration_seconds": result.duration_seconds,
        "output_tail": result.output_tail,
        "artifacts": result.artifacts,
    }
    _write_json(cycle_artifacts.manifest_path, cycle_manifest)


def _finish_cycle(
    *,
    paths: TeamPaths,
    events: EventStore,
    cycle_artifacts: CycleArtifacts,
    cycle_manifest: dict[str, Any],
    role: str,
    task_id: str,
    cycle_id: str,
    status: str,
    task_state: str,
) -> None:
    _write_cycle_manifest_finish(
        cycle_artifacts=cycle_artifacts,
        cycle_manifest=cycle_manifest,
        status=status,
        task_state=task_state,
    )
    events.append(
        "worker_cycle_finish",
        role=role,
        task_id=task_id,
        cycle_id=cycle_id,
        data={
            "status": status,
            "task_state": task_state,
            "artifacts": cycle_artifacts.payload(paths=paths),
        },
    )


def _write_cycle_manifest_finish(
    *,
    cycle_artifacts: CycleArtifacts,
    cycle_manifest: dict[str, Any],
    status: str,
    task_state: str,
) -> None:
    cycle_manifest["status"] = status
    cycle_manifest["task_state"] = task_state
    cycle_manifest["finished_at"] = utc_now()
    _write_json(cycle_artifacts.manifest_path, cycle_manifest)


def _should_exit_idle_on_demand(
    config: TeamConfig,
    *,
    task_state: str | None,
    launched_at: float,
) -> bool:
    if config.startup.worker_lifecycle != "on_demand":
        return False
    if task_state is None:
        return (time.monotonic() - launched_at) >= config.timeouts.start_grace_seconds
    return not is_executable_task_state(task_state)


def _prepare_command_artifacts(
    *,
    cycle_artifacts: CycleArtifacts,
    phase: str,
    stdin_text: str | None,
) -> dict[str, Any]:
    cycle_artifacts.cycle_dir.mkdir(parents=True, exist_ok=True)
    transcript_path = cycle_artifacts.cycle_dir / f"{phase}.log"
    metadata_path = cycle_artifacts.cycle_dir / f"{phase}.json"
    transcript_path.write_text("", encoding="utf-8")
    stdin_path: Path | None = None
    if stdin_text is not None:
        stdin_path = cycle_artifacts.cycle_dir / f"{phase}.stdin.txt"
        stdin_path.write_text(stdin_text, encoding="utf-8")
    return {
        "phase": phase,
        "transcript_path": transcript_path,
        "metadata_path": metadata_path,
        "stdin_path": stdin_path,
    }


def _command_artifacts_payload(
    *,
    paths: TeamPaths,
    cycle_artifacts: CycleArtifacts,
    phase: str,
    command_artifacts: dict[str, Any],
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "phase": phase,
        "cycle_dir": _display_path(paths, cycle_artifacts.cycle_dir),
        "cycle_manifest_path": _display_path(paths, cycle_artifacts.manifest_path),
        "live_log_path": _display_path(paths, cycle_artifacts.live_log_path),
        "transcript_path": _display_path(paths, command_artifacts["transcript_path"]),
        "metadata_path": _display_path(paths, command_artifacts["metadata_path"]),
        "stdin_path": None,
    }
    stdin_path = command_artifacts.get("stdin_path")
    if isinstance(stdin_path, Path):
        payload["stdin_path"] = _display_path(paths, stdin_path)
    return payload


def _complete_command_result(
    *,
    metadata_path: Path,
    metadata: dict[str, Any],
    status: str,
    returncode: int,
    duration_seconds: int,
    output_tail: str,
    artifacts: dict[str, Any] | None,
    extra_metadata: dict[str, Any] | None = None,
    signal: dict[str, Any] | None = None,
) -> CommandResult:
    final_tail = output_tail[-OUTPUT_TAIL_MAX_CHARS:]
    metadata["finished_at"] = utc_now()
    metadata["status"] = status
    metadata["returncode"] = returncode
    metadata["duration_seconds"] = duration_seconds
    metadata["output_tail"] = final_tail
    if extra_metadata:
        metadata.update(extra_metadata)
    _write_json(metadata_path, metadata)
    return CommandResult(
        status=status,
        returncode=returncode,
        duration_seconds=duration_seconds,
        output_tail=final_tail,
        artifacts=artifacts,
        signal=signal,
    )


def _attach_artifacts(data: dict[str, Any], artifacts: dict[str, Any] | None) -> None:
    if artifacts:
        data["artifacts"] = artifacts


def _error_artifacts_payload(
    *,
    paths: TeamPaths,
    cycle_artifacts: CycleArtifacts,
    phase: str,
) -> dict[str, Any]:
    return {
        "phase": phase,
        "cycle_dir": _display_path(paths, cycle_artifacts.cycle_dir),
        "cycle_manifest_path": _display_path(paths, cycle_artifacts.manifest_path),
        "live_log_path": _display_path(paths, cycle_artifacts.live_log_path),
    }


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _display_path(paths: TeamPaths, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(paths.root))
    except ValueError:
        return str(path.resolve())


def _terminate_proc_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    time.sleep(0.3)
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        return


def _collect_output(proc: subprocess.Popen[bytes]) -> str:
    output = b""
    try:
        if proc.stdout is not None:
            output = proc.stdout.read() or b""
    except Exception:
        output = b""

    try:
        proc.wait(timeout=1)
    except Exception:
        pass
    return output.decode("utf-8", errors="replace")


def _shell_command_argv(command: str) -> list[str]:
    shell = shutil.which("bash")
    if shell is not None:
        argv = [shell, "-lc", command]
    else:
        shell = shutil.which("sh") or "/bin/sh"
        argv = [shell, "-c", command]

    if shutil.which("stdbuf") is not None:
        return ["stdbuf", "-oL", "-eL", *argv]
    return argv


def _stream_process_output(
    *,
    selector: selectors.BaseSelector,
    decoder: codecs.IncrementalDecoder,
    output_tail: str,
    live_output: TextIO,
    transcript_output: TextIO,
    protocol_state: StreamProtocolState,
    role: str,
    task_id: str,
    cycle_id: str,
    phase: str,
    events: EventStore,
    task_store: TaskStore,
) -> tuple[str, bool]:
    if not selector.get_map():
        return output_tail, False

    saw_output = False

    for key, _ in selector.select(timeout=STREAM_POLL_SECONDS):
        stream = key.fileobj
        stream_fd = stream if isinstance(stream, int) else stream.fileno()
        try:
            chunk = os.read(stream_fd, STREAM_CHUNK_BYTES)
        except BlockingIOError:
            continue

        if not chunk:
            selector.unregister(stream)
            close_stream = getattr(stream, "close", None)
            if callable(close_stream):
                try:
                    close_stream()
                except Exception:
                    pass
            continue

        text = decoder.decode(chunk)
        if text:
            saw_output = True
            _write_live_output(text, live_output=live_output, transcript_output=transcript_output)
            _consume_protocol_lines(
                text=text,
                protocol_state=protocol_state,
                role=role,
                task_id=task_id,
                cycle_id=cycle_id,
                phase=phase,
                events=events,
                task_store=task_store,
            )
            output_tail = _append_output_tail(output_tail, text)

    return output_tail, saw_output


def _finalize_output_stream(
    *,
    decoder: codecs.IncrementalDecoder,
    output_tail: str,
    live_output: TextIO,
    transcript_output: TextIO,
) -> str:
    tail = decoder.decode(b"", final=True)
    if not tail:
        return output_tail
    _write_live_output(tail, live_output=live_output, transcript_output=transcript_output)
    return _append_output_tail(output_tail, tail)


def _consume_protocol_lines(
    *,
    text: str,
    protocol_state: StreamProtocolState,
    role: str,
    task_id: str,
    cycle_id: str,
    phase: str,
    events: EventStore,
    task_store: TaskStore,
) -> None:
    protocol_state.line_buffer += text
    while True:
        newline = protocol_state.line_buffer.find("\n")
        if newline < 0:
            break
        raw_line = protocol_state.line_buffer[:newline]
        protocol_state.line_buffer = protocol_state.line_buffer[newline + 1 :]
        _handle_protocol_line(
            line=raw_line.rstrip("\r"),
            protocol_state=protocol_state,
            role=role,
            task_id=task_id,
            cycle_id=cycle_id,
            phase=phase,
            events=events,
            task_store=task_store,
        )


def _flush_protocol_lines(
    *,
    protocol_state: StreamProtocolState,
    role: str,
    task_id: str,
    cycle_id: str,
    phase: str,
    events: EventStore,
    task_store: TaskStore,
) -> None:
    remainder = protocol_state.line_buffer.strip()
    protocol_state.line_buffer = ""
    if not remainder:
        return
    _handle_protocol_line(
        line=remainder,
        protocol_state=protocol_state,
        role=role,
        task_id=task_id,
        cycle_id=cycle_id,
        phase=phase,
        events=events,
        task_store=task_store,
    )


def _handle_protocol_line(
    *,
    line: str,
    protocol_state: StreamProtocolState,
    role: str,
    task_id: str,
    cycle_id: str,
    phase: str,
    events: EventStore,
    task_store: TaskStore,
) -> None:
    marker = _parse_protocol_marker(line)
    if marker is None:
        return
    marker_type, payload = marker
    if marker_type == "progress_checkin":
        checkin = _normalize_progress_checkin(payload, phase=phase)
        if checkin is None:
            return
        task_store.record_progress_checkin(task_id=task_id, checkin=checkin)
        events.append(
            "progress_checkin",
            role=role,
            task_id=task_id,
            cycle_id=cycle_id,
            data=checkin,
        )
        return

    signal_payload = _normalize_task_signal(payload, phase=phase)
    if signal_payload is None:
        return
    task_store.record_task_signal(task_id=task_id, signal=signal_payload)
    events.append(
        "task_signal",
        role=role,
        task_id=task_id,
        cycle_id=cycle_id,
        data=signal_payload,
    )
    if signal_payload.get("recommended_action") == "stop_and_block":
        protocol_state.stop_signal = signal_payload


def _parse_protocol_marker(line: str) -> tuple[str, dict[str, Any]] | None:
    raw = line.strip()
    if raw.startswith(PROGRESS_CHECKIN_PREFIX):
        payload = raw[len(PROGRESS_CHECKIN_PREFIX) :].strip()
        parsed = _parse_marker_payload(payload)
        if parsed is None:
            return None
        return "progress_checkin", parsed
    if raw.startswith(TASK_SIGNAL_PREFIX):
        payload = raw[len(TASK_SIGNAL_PREFIX) :].strip()
        parsed = _parse_marker_payload(payload)
        if parsed is None:
            return None
        return "task_signal", parsed
    return None


def _parse_marker_payload(payload: str) -> dict[str, Any] | None:
    if not payload:
        return None
    try:
        parsed = json.loads(payload)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _normalize_progress_checkin(payload: dict[str, Any], *, phase: str) -> dict[str, Any] | None:
    summary = _clean_protocol_text(payload.get("summary"))
    if summary is None:
        return None
    kind = str(payload.get("kind") or "progress").strip().lower()
    if kind not in PROGRESS_CHECKIN_KINDS:
        kind = "progress"
    checkin: dict[str, Any] = {
        "timestamp": utc_now(),
        "kind": kind,
        "summary": summary,
        "phase": phase,
        "source": "stdout_marker",
    }
    next_step = _clean_protocol_text(payload.get("next_step"))
    if next_step is not None:
        checkin["next_step"] = next_step
    detail = _clean_protocol_text(payload.get("detail"), limit=280)
    if detail is not None:
        checkin["detail"] = detail
    confidence = _clean_protocol_text(payload.get("confidence"), limit=16)
    if confidence in {"low", "medium", "high"}:
        checkin["confidence"] = confidence
    percent = _coerce_protocol_percent(payload.get("percent"))
    if percent is not None:
        checkin["percent"] = percent
    files = _normalize_protocol_files(payload.get("files"))
    if files:
        checkin["files"] = files
    return checkin


def _normalize_task_signal(payload: dict[str, Any], *, phase: str) -> dict[str, Any] | None:
    summary = _clean_protocol_text(payload.get("summary"))
    if summary is None:
        return None
    signal_name = str(payload.get("signal") or "needs_decision").strip().lower()
    if signal_name not in TASK_SIGNAL_NAMES:
        signal_name = "needs_decision"
    severity = str(payload.get("severity") or "warning").strip().lower()
    if severity not in TASK_SIGNAL_SEVERITIES:
        severity = "warning"
    recommended_action = str(payload.get("recommended_action") or "review_soon").strip().lower()
    if recommended_action not in TASK_SIGNAL_ACTIONS:
        recommended_action = "review_soon"
    signal_payload: dict[str, Any] = {
        "timestamp": utc_now(),
        "signal": signal_name,
        "severity": severity,
        "summary": summary,
        "recommended_action": recommended_action,
        "phase": phase,
        "source": "stdout_marker",
    }
    detail = _clean_protocol_text(payload.get("detail"), limit=280)
    if detail is not None:
        signal_payload["detail"] = detail
    next_step = _clean_protocol_text(payload.get("next_step"))
    if next_step is not None:
        signal_payload["next_step"] = next_step
    return signal_payload


def _clean_protocol_text(value: Any, *, limit: int = 160) -> str | None:
    if value in (None, ""):
        return None
    text = " ".join(str(value).split()).strip()
    if not text:
        return None
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _normalize_protocol_files(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    files: list[str] = []
    seen: set[str] = set()
    for raw in value:
        normalized = _clean_protocol_text(raw, limit=120)
        if normalized is None or normalized in seen:
            continue
        seen.add(normalized)
        files.append(normalized)
        if len(files) >= 8:
            break
    return files


def _coerce_protocol_percent(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        percent = int(value)
    except (TypeError, ValueError):
        return None
    return max(0, min(100, percent))


def _signal_block_reason(*, signal_payload: dict[str, Any] | None, fallback: str) -> str:
    if not isinstance(signal_payload, dict):
        return fallback
    signal_name = _clean_protocol_text(signal_payload.get("signal"), limit=32) or "needs_decision"
    summary = _clean_protocol_text(signal_payload.get("summary"), limit=160)
    if summary is None:
        return fallback
    return f"{signal_name}: {summary}"


def _append_output_tail(output_tail: str, text: str) -> str:
    combined = output_tail + text
    if len(combined) <= OUTPUT_TAIL_MAX_CHARS:
        return combined
    return combined[-OUTPUT_TAIL_MAX_CHARS:]


def _write_live_output(text: str, *, live_output: TextIO, transcript_output: TextIO) -> None:
    for handle in (live_output, transcript_output):
        try:
            handle.write(text)
            handle.flush()
        except ValueError:
            continue

    if not sys.stdout.isatty():
        return

    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except (BrokenPipeError, ValueError):
        return


def _resolve_codex_command(
    *,
    template: str,
    project_root: Path,
    canonical_project_root: Path,
    role: str,
    task_id: str,
) -> str:
    values = {
        "project_root": str(project_root),
        "workspace_root": str(project_root),
        "canonical_project_root": str(canonical_project_root),
        "role": role,
        "task_id": task_id,
    }
    try:
        resolved = template.format(**values).strip()
    except KeyError as exc:
        missing = str(exc).strip("'")
        raise ValueError(f"Invalid codex_command template; missing {{{missing}}}") from exc
    if not resolved:
        raise ValueError("Resolved codex command is empty")
    return resolved


def _build_codex_prompt(*, paths: TeamPaths, workspace: TaskWorkspace, role: str, task: dict) -> str:
    task_id = str(task.get("id") or "")
    title = str(task.get("title") or "").strip()
    description = str(task.get("description") or "").strip()
    verification_profile = task_verification_profile(task)
    request_context = ""
    if paths.request_file.exists():
        request_context = paths.request_file.read_text(encoding="utf-8").strip()
    if not request_context:
        request_context = "(project request file is empty)"

    lines = [
        "You are a Codex worker running inside an autonomous multi-agent harness.",
        f"Role: {role}",
        f"Task ID: {task_id}",
        f"Task Title: {title or '(untitled)'}",
        "Task Description:",
        description or "(no description provided)",
        "",
        "Execution requirements:",
        f"- Work directly in the current project workspace: {workspace.root}",
        "- Implement code and documentation changes required for this task.",
        "- Run checks that are appropriate for the task before finishing.",
        f"- The task verification profile for this cycle is `{verification_profile}`; make the task pass that targeted verification path.",
        "- Make reasonable assumptions if details are missing and document them.",
        "- Emit structured progress check-ins to stdout as single-line JSON markers using this exact prefix: "
        'GATT_CHECKIN {"summary":"...", "next_step":"...", "kind":"progress"}',
        "- Emit a check-in when you start, after each meaningful milestone, and before final summary.",
        "- If you detect a decision point, loop risk, or blocked external dependency, emit a single-line signal marker: "
        'GATT_SIGNAL {"signal":"needs_decision","severity":"warning","summary":"...", "recommended_action":"stop_and_block"}',
        "- Use recommended_action=stop_and_block for stuck/looping situations that should end the current cycle for operator review.",
        "- End with a concise summary of files changed and checks run.",
        "",
        "Workspace context:",
        f"- Execution workspace: {workspace.root}",
        f"- Workspace mode: {workspace.kind}",
        f"- Canonical project root: {paths.root}",
        "",
        "Project scope context:",
        request_context,
    ]
    if is_agent_review_task(task):
        lines.extend(
            [
                "",
                "Reviewer-specific requirements:",
                "- This task is a reviewer follow-up for a parent task that is already in review.",
                "- Review the parent task evidence in the task description before making a decision.",
                "- Do not silently leave the review unresolved.",
                '- Record the decision explicitly with: ./teamctl task review '
                f'{task_id} --decision <approve|rework|block> --summary "..." --actor {role}',
                "- Use approve only when the task should become done as-is.",
                "- Use rework when the originating role should continue on the same parent task.",
                "- Use block when the parent task should stop pending intervention.",
            ]
        )
    return "\n".join(lines) + "\n"
