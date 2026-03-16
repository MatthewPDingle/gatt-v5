from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .bootstrap import init_harness, seed_starter_work
from .config import load_config
from .coordinator import route_injected_task, run_coordinator
from .doctor import run_doctor
from .events import EventStore
from .paths import resolve_project_root
from .reviews import apply_review_decision
from .supervisor import run_supervisor
from .tasks import TaskStore
from .tmux_runtime import start_tmux_runtime, stop_tmux_runtime
from .viewer import run_monitor_view, run_viewer
from .web_viewer import generate_web_activity_files, run_web_viewer
from .worker import run_worker
from .worktrees import reconcile_task_worktrees


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="teamctl", description="Agent Team Harness V2")
    parser.add_argument(
        "--project-root",
        default=".",
        help="Target project root containing .team and team.config.yaml (default: current directory)",
    )

    subparsers = parser.add_subparsers(dest="command")

    init_parser = subparsers.add_parser("init", help="Initialize harness files and directories")
    init_parser.add_argument("target", nargs="?", default=None, help="Optional target directory to initialize")
    init_parser.add_argument("--force", action="store_true", help="Overwrite default scaffold files")

    seed_parser = subparsers.add_parser("seed", help="Create starter request and initial task queue")
    seed_parser.add_argument("--force", action="store_true", help="Replace existing starter tasks/request")
    seed_parser.add_argument(
        "--with-starter-tasks",
        action="store_true",
        help="Also create default per-role bootstrap tasks (off by default)",
    )

    subparsers.add_parser("doctor", help="Validate environment and configuration")

    start_parser = subparsers.add_parser("start", help="Start tmux runtime (coordinator/supervisor/viewer/lanes)")
    start_parser.add_argument("--attach", action="store_true", help="Attach to tmux session after start")
    start_parser.add_argument("--fresh", action="store_true", help="Reset runtime state before starting")
    start_parser.add_argument(
        "--resume-coordinator",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Override config startup resume_coordinator",
    )
    start_parser.add_argument(
        "--resume-workers",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Override config startup resume_workers",
    )
    start_parser.add_argument(
        "--monitor",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Start companion monitor tmux session (defaults to config startup.monitor_session_enabled)",
    )
    start_parser.add_argument(
        "--monitor-web-port",
        type=int,
        default=None,
        help="Override monitor web viewer port (defaults to config startup.monitor_web_port)",
    )

    subparsers.add_parser("stop", help="Stop tmux runtime and managed processes")

    viewer_parser = subparsers.add_parser("viewer", help="Render activity viewer")
    viewer_parser.add_argument("--once", action="store_true", help="Render one snapshot and exit")
    viewer_parser.add_argument("--follow", action="store_true", help="Continuously refresh")
    viewer_parser.add_argument("--json", action="store_true", help="Emit JSON snapshot")
    viewer_parser.add_argument("--refresh-seconds", type=int, default=None, help="Refresh interval for follow mode")

    monitor_view_parser = subparsers.add_parser("monitor-view", help=argparse.SUPPRESS)
    monitor_view_parser.add_argument("--role", action="append", default=[], help=argparse.SUPPRESS)
    monitor_view_parser.add_argument("--once", action="store_true", help=argparse.SUPPRESS)
    monitor_view_parser.add_argument("--refresh-seconds", type=int, default=None, help=argparse.SUPPRESS)

    viewer_web_parser = subparsers.add_parser("viewer-web", help="Run web Activity Viewer (V1-style page)")
    viewer_web_parser.add_argument("--port", type=int, default=8765, help="HTTP port (default: 8765)")
    viewer_web_parser.add_argument(
        "--refresh-seconds",
        type=int,
        default=5,
        help="How often activity files are regenerated (default: 5)",
    )
    viewer_web_parser.add_argument(
        "--generate-only",
        action="store_true",
        help="Generate .team/logs/activity files and exit (no HTTP server)",
    )

    task_parser = subparsers.add_parser("task", help="Task queue operations")
    task_sub = task_parser.add_subparsers(dest="task_command")

    task_create = task_sub.add_parser("create", help="Create a task")
    task_create.add_argument("--title", required=True)
    task_create.add_argument("--role", required=True)
    task_create.add_argument("--description", default="")
    task_create.add_argument("--actor", default="operator")
    task_create.add_argument("--source", default="manual")
    task_create.add_argument("--summary", default=None, help="Structured intake reason for the task")
    task_create.add_argument("--priority", default="normal")
    task_create.add_argument("--parent-task", default=None)
    task_create.add_argument("--roadmap-ref", action="append", default=[])
    task_create.add_argument("--verification-profile", default=None)

    task_list = task_sub.add_parser("list", help="List tasks")
    task_list.add_argument("--state", default=None)
    task_list.add_argument("--json", action="store_true")

    task_inject = task_sub.add_parser(
        "inject",
        help="Create a structured follow-up task and route it safely if the lane is idle",
    )
    task_inject.add_argument("--title", required=True)
    task_inject.add_argument("--role", required=True)
    task_inject.add_argument("--summary", required=True, help="Why this task is being injected now")
    task_inject.add_argument("--description", default="")
    task_inject.add_argument("--source", default="operator_feedback")
    task_inject.add_argument("--priority", default="high")
    task_inject.add_argument("--parent-task", default=None)
    task_inject.add_argument("--roadmap-ref", action="append", default=[])
    task_inject.add_argument("--verification-profile", default=None)
    task_inject.add_argument("--actor", default="operator")
    task_inject.add_argument(
        "--queue-only",
        action="store_true",
        help="Create the task but do not route it immediately even if the lane is idle",
    )

    task_feedback = task_sub.add_parser(
        "feedback",
        help="Capture operator feedback on an existing task and create a linked follow-up task",
    )
    task_feedback.add_argument("task_id")
    task_feedback.add_argument("--title", required=True)
    task_feedback.add_argument("--role", default=None, help="Follow-up role (defaults to the source task role)")
    task_feedback.add_argument("--summary", required=True, help="Operator feedback summary")
    task_feedback.add_argument("--description", default="")
    task_feedback.add_argument("--priority", default="high")
    task_feedback.add_argument("--roadmap-ref", action="append", default=[])
    task_feedback.add_argument("--verification-profile", default=None)
    task_feedback.add_argument("--actor", default="operator")
    task_feedback.add_argument(
        "--route-now",
        action="store_true",
        help="Route the follow-up immediately if the target lane is idle",
    )
    task_feedback.add_argument(
        "--queue-only",
        action="store_true",
        help="Create the follow-up task but leave it queued and unassigned",
    )

    task_transition = task_sub.add_parser("transition", help="Transition task state")
    task_transition.add_argument("task_id")
    task_transition.add_argument("to_state")
    task_transition.add_argument("--reason", default="")
    task_transition.add_argument("--evidence", default=None)
    task_transition.add_argument("--actor", default="operator")
    task_transition.add_argument("--override-no-review", action="store_true")
    task_transition.add_argument(
        "--skip-landing",
        action="store_true",
        help="When moving a task to done, bypass landing and mark it done directly after manual landing resolution.",
    )

    task_assign = task_sub.add_parser("assign", help="Assign task to role")
    task_assign.add_argument("task_id")
    task_assign.add_argument("role")
    task_assign.add_argument("--reason", default="manual assignment")
    task_assign.add_argument("--actor", default="operator")

    task_reassign = task_sub.add_parser("reassign", help="Reassign task to a different role")
    task_reassign.add_argument("task_id")
    task_reassign.add_argument("role")
    task_reassign.add_argument("--reason", default="manual reassignment")
    task_reassign.add_argument("--actor", default="operator")

    task_cancel = task_sub.add_parser("cancel", help="Cancel a task")
    task_cancel.add_argument("task_id")
    task_cancel.add_argument("--reason", required=True)
    task_cancel.add_argument("--actor", default="operator")

    task_recover = task_sub.add_parser("recover", help="Recover a blocked or stale task back to todo")
    task_recover.add_argument("task_id")
    task_recover.add_argument("--reason", required=True)
    task_recover.add_argument("--role", default=None, help="Role to assign after recovery (defaults to prior or declared role)")
    task_recover.add_argument("--actor", default="operator")
    task_recover.add_argument(
        "--unassign",
        action="store_true",
        help="Leave the recovered task unassigned instead of routing it immediately",
    )

    task_set_verification = task_sub.add_parser(
        "set-verification",
        help="Set or reset the verification profile for an existing task",
    )
    task_set_verification.add_argument("task_id")
    task_set_verification.add_argument("--profile", required=True)
    task_set_verification.add_argument("--actor", default="operator")

    task_review = task_sub.add_parser("review", help="Apply an agent review decision to a linked parent task")
    task_review.add_argument("task_id", help="Reviewer follow-up task id")
    task_review.add_argument("--decision", required=True, choices=["approve", "rework", "block"])
    task_review.add_argument("--summary", required=True)
    task_review.add_argument("--actor", default="reviewer")

    run_coord = subparsers.add_parser("run-coordinator", help=argparse.SUPPRESS)
    run_coord.add_argument(
        "--resume",
        action=argparse.BooleanOptionalAction,
        default=True,
    )

    run_super = subparsers.add_parser("run-supervisor", help=argparse.SUPPRESS)
    run_super.add_argument(
        "--resume-workers",
        action=argparse.BooleanOptionalAction,
        default=True,
    )

    run_worker_parser = subparsers.add_parser("run-worker", help=argparse.SUPPRESS)
    run_worker_parser.add_argument("--role", required=True)
    run_worker_parser.add_argument(
        "--resume",
        action=argparse.BooleanOptionalAction,
        default=True,
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    normalized_argv = _normalize_global_args(argv if argv is not None else sys.argv[1:])
    parser = build_parser()
    args = parser.parse_args(normalized_argv)

    if args.command is None:
        parser.print_help()
        return 1

    try:
        return _dispatch(args)
    except KeyboardInterrupt:
        print("Interrupted")
        return 130
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


def _dispatch(args: argparse.Namespace) -> int:
    if args.command == "init":
        target = args.target if args.target else args.project_root
        paths = resolve_project_root(target)
        touched = init_harness(paths, force=args.force)
        print(f"Initialized harness in {paths.root}")
        for item in touched:
            print(f"  - {item}")
        return 0

    paths = resolve_project_root(args.project_root)

    if args.command == "seed":
        init_harness(paths, force=False)
        config = load_config(paths)
        seeded = seed_starter_work(
            paths,
            config,
            force=args.force,
            create_starter_tasks=bool(args.with_starter_tasks),
        )
        if not seeded:
            if args.with_starter_tasks:
                print("Seed skipped: request/tasks already exist. Use --force to reseed.")
            else:
                print("Seed complete: no starter tasks created. Define scope with ./teamctl task create ...")
            return 0
        if args.with_starter_tasks:
            print("Seeded starter artifacts:")
        else:
            print("Seeded request template:")
        for item in seeded:
            print(f"  - {item}")
        if args.with_starter_tasks:
            print("Starter tasks are bootstrap placeholders only. Replace them after scope confirmation.")
        else:
            print("No starter tasks were created. This is intentional for interview-first workflow.")
        return 0

    if args.command == "doctor":
        ok, checks = run_doctor(paths)
        for check in checks:
            status = "PASS" if check.ok else "FAIL"
            print(f"[{status}] {check.name}: {check.details}")
            if not check.ok:
                print(f"       fix: {check.fix}")
        return 0 if ok else 2

    if args.command == "start":
        config = load_config(paths)
        resume_coordinator = (
            config.startup.resume_coordinator if args.resume_coordinator is None else bool(args.resume_coordinator)
        )
        resume_workers = config.startup.resume_workers if args.resume_workers is None else bool(args.resume_workers)
        with_monitor = config.startup.monitor_session_enabled if args.monitor is None else bool(args.monitor)
        monitor_web_port = config.startup.monitor_web_port if args.monitor_web_port is None else int(args.monitor_web_port)
        monitor_session = start_tmux_runtime(
            paths,
            config,
            resume_coordinator=resume_coordinator,
            resume_workers=resume_workers,
            fresh=args.fresh,
            attach=args.attach,
            with_monitor=with_monitor,
            monitor_web_port=monitor_web_port,
        )
        viewer_url = f"http://localhost:{monitor_web_port}/.team/viewer-web/activity_viewer.html"
        lines = [
            f"Started tmux session '{config.session_name}'",
            "- coordinator window",
            "- supervisor window",
            "- viewer window",
            f"- {len(config.roles)} role lane window(s)",
            "- lane windows tail .team/runtime/logs/worker-<role>.log for live combined worker stdout/stderr",
            f"- worker cycles isolate edits in per-task worktrees under {paths.worktrees_dir}",
            f"Attach runtime: tmux attach -t {config.session_name}",
        ]
        if monitor_session:
            lines.extend(
                [
                    f"Started monitor session '{monitor_session}'",
                    "- overview window (project health, focus lanes, recent activity)",
                    "- coord-supervisor window (system summary + live logs)",
                    f"- {len(config.roles)} role activity windows (summary + live role logs)",
                    f"- viewer-web window (port {monitor_web_port})",
                    f"Attach monitor: tmux attach -t {monitor_session}",
                    f"Activity Viewer: {viewer_url}",
                ]
            )
        else:
            lines.extend(
                [
                    f"Run web viewer manually: ./teamctl viewer-web --port {monitor_web_port}",
                    f"Activity Viewer: {viewer_url}",
                ]
            )
        lines.extend(
            [
                "Task list: ./teamctl task list",
                'Feedback: ./teamctl task feedback <task-id> --title "..." --summary "..."',
                "Direction can also be sent in the active Codex/operator chat.",
            ]
        )
        print("\n".join(lines))
        return 0

    if args.command == "stop":
        config = load_config(paths)
        stop_tmux_runtime(paths, config)
        print(f"Stopped tmux session '{config.session_name}' and requested graceful shutdown")
        return 0

    if args.command == "viewer":
        config = load_config(paths)
        refresh = args.refresh_seconds if args.refresh_seconds is not None else config.viewer.refresh_seconds
        follow = args.follow or not args.once
        run_viewer(paths, config, follow=follow, once=args.once, refresh_seconds=refresh, as_json=args.json)
        return 0

    if args.command == "monitor-view":
        config = load_config(paths)
        refresh = args.refresh_seconds if args.refresh_seconds is not None else config.viewer.refresh_seconds
        run_monitor_view(
            paths,
            config,
            roles=list(args.role or []),
            once=bool(args.once),
            refresh_seconds=refresh,
        )
        return 0

    if args.command == "viewer-web":
        config = load_config(paths)
        if args.generate_only:
            csv_path, summary_path = generate_web_activity_files(paths, config)
            snapshot_path = paths.team_logs_dir / "activity_snapshot.json"
            print(f"Wrote {csv_path}")
            print(f"Wrote {summary_path}")
            print(f"Wrote {snapshot_path}")
            print(f"Page: {paths.viewer_web_html}")
            return 0
        run_web_viewer(paths, config, port=args.port, refresh_seconds=args.refresh_seconds)
        return 0

    if args.command == "task":
        config = load_config(paths)
        _ = config  # config validity check for role references
        events = EventStore(paths)
        store = TaskStore(paths, events)
        store.ensure_exists()

        if args.task_command == "create":
            description = _read_task_description(args.description)
            task = store.create_task(
                title=args.title,
                role=args.role,
                description=description,
                actor=args.actor,
                intake_source=args.source,
                intake_reason=args.summary,
                priority=args.priority,
                parent_task_id=args.parent_task,
                roadmap_refs=list(args.roadmap_ref or []),
                verification_profile=args.verification_profile,
            )
            reconcile_task_worktrees(paths, store.list_tasks())
            print(f"Created {task['id']} role={task['role']} state={task['state']} title={task['title']}")
            return 0

        if args.task_command == "list":
            tasks = store.list_tasks(state=args.state)
            if args.json:
                print(json.dumps(tasks, indent=2, sort_keys=True))
            else:
                print("ID        STATE        ROLE         ASSIGNED     PRIORITY SOURCE             TITLE")
                for task in tasks:
                    intake_raw = task.get("intake")
                    intake: dict[str, Any] = intake_raw if isinstance(intake_raw, dict) else {}
                    priority = str(intake.get("priority") or "normal")
                    source = str(intake.get("source") or "manual")
                    print(
                        f"{task.get('id','-'):<9} {task.get('state','-'):<12} {task.get('role','-'):<12} "
                        f"{str(task.get('assigned_role') or '-'): <12} {priority:<8} {source:<18} {task.get('title','-')}"
                    )
            return 0

        if args.task_command == "inject":
            description = _read_task_description(args.description, fallback=args.summary)
            task = store.create_task(
                title=args.title,
                role=args.role,
                description=description,
                actor=args.actor,
                intake_source=args.source,
                intake_reason=args.summary,
                priority=args.priority,
                parent_task_id=args.parent_task,
                roadmap_refs=list(args.roadmap_ref or []),
                verification_profile=args.verification_profile,
            )
            route_result = route_injected_task(
                config,
                store,
                events=events,
                decision_cache={},
                task_id=task["id"],
                queue_only=bool(args.queue_only),
            )
            reconcile_task_worktrees(paths, store.list_tasks())
            latest = store.get_task(task["id"])
            routed_task = route_result.get("routed_task") if isinstance(route_result, dict) else None
            routed_task_id = routed_task.get("id") if isinstance(routed_task, dict) else None
            routed_assignment = str(latest.get("assigned_role") or "-")
            routing_decision = str(route_result.get("decision") or "queued") if isinstance(route_result, dict) else "queued"
            if routed_task_id and routed_task_id != latest["id"] and routed_assignment == "-":
                routing_decision = "queued"
            message = (
                f"Injected {latest['id']} role={latest['role']} assigned={routed_assignment} "
                f"priority={latest.get('intake', {}).get('priority', 'normal')} routing={routing_decision}"
            )
            if routed_task_id and routed_task_id != latest["id"]:
                message += f" routed_next={routed_task_id}"
            print(message)
            return 0

        if args.task_command == "feedback":
            parent = store.get_task(args.task_id)
            target_role = args.role or str(parent.get("role") or "").strip()
            description = _read_task_description(args.description, fallback=args.summary)
            followup = store.create_task(
                title=args.title,
                role=target_role,
                description=description,
                actor=args.actor,
                intake_source="operator_feedback",
                intake_reason=args.summary,
                priority=args.priority,
                parent_task_id=args.task_id,
                roadmap_refs=list(args.roadmap_ref or []),
                verification_profile=args.verification_profile,
            )
            store.record_feedback(
                task_id=args.task_id,
                actor=args.actor,
                reason=args.summary,
                source="operator_feedback",
                priority=args.priority,
                followup_task_id=followup["id"],
                followup_role=target_role,
            )
            route_result = route_injected_task(
                config,
                store,
                events=events,
                decision_cache={},
                task_id=followup["id"],
                queue_only=bool(getattr(args, "queue_only", False)) or not bool(getattr(args, "route_now", False)),
            )
            reconcile_task_worktrees(paths, store.list_tasks())
            latest = store.get_task(followup["id"])
            routed_task = route_result.get("routed_task") if isinstance(route_result, dict) else None
            routed_task_id = routed_task.get("id") if isinstance(routed_task, dict) else None
            routed_assignment = str(latest.get("assigned_role") or "-")
            routing_decision = str(route_result.get("decision") or "queued") if isinstance(route_result, dict) else "queued"
            if routed_task_id and routed_task_id != latest["id"] and routed_assignment == "-":
                routing_decision = "queued"
            message = (
                f"Captured feedback on {args.task_id}; created {latest['id']} role={latest['role']} "
                f"assigned={routed_assignment} priority={latest.get('intake', {}).get('priority', 'normal')} "
                f"routing={routing_decision}"
            )
            if routed_task_id and routed_task_id != latest["id"]:
                message += f" routed_next={routed_task_id}"
            print(message)
            return 0

        if args.task_command == "transition":
            if args.to_state == "done":
                if args.skip_landing:
                    task = store.transition(
                        task_id=args.task_id,
                        to_state="done",
                        actor=args.actor,
                        reason=args.reason,
                        evidence=args.evidence,
                        override_no_review=args.override_no_review,
                    )
                    reconcile_task_worktrees(paths, store.list_tasks())
                    print(f"Transitioned {task['id']} -> {task['state']} landing=skipped")
                else:
                    task, landing = store.complete_task(
                        task_id=args.task_id,
                        actor=args.actor,
                        reason=args.reason,
                        evidence=args.evidence,
                        override_no_review=args.override_no_review,
                    )
                    reconcile_task_worktrees(paths, store.list_tasks())
                    landing_status = landing.get("status") if isinstance(landing, dict) else None
                    print(f"Transitioned {task['id']} -> {task['state']} landing={landing_status or '-'}")
                return 0

            task = store.transition(
                task_id=args.task_id,
                to_state=args.to_state,
                actor=args.actor,
                reason=args.reason,
                evidence=args.evidence,
                override_no_review=args.override_no_review,
            )
            reconcile_task_worktrees(paths, store.list_tasks())
            print(f"Transitioned {task['id']} -> {task['state']}")
            return 0

        if args.task_command in {"assign", "reassign"}:
            task = store.assign(
                task_id=args.task_id,
                role=args.role,
                actor=args.actor,
                reason=args.reason,
            )
            reconcile_task_worktrees(paths, store.list_tasks())
            print(f"{args.task_command.title()}ed {task['id']} to role={task['assigned_role']}")
            return 0

        if args.task_command == "cancel":
            task = store.cancel(task_id=args.task_id, actor=args.actor, reason=args.reason)
            reconcile_task_worktrees(paths, store.list_tasks())
            print(f"Canceled {task['id']}")
            return 0

        if args.task_command == "recover":
            existing = store.get_task(args.task_id)
            prior_assigned_role = str(existing.get("assigned_role") or "").strip() or None
            current_state = str(existing.get("state") or "").strip().lower()

            if current_state == "blocked":
                task = store.transition(
                    task_id=args.task_id,
                    to_state="todo",
                    actor=args.actor,
                    reason=args.reason,
                    evidence=None,
                    override_no_review=False,
                )
            elif current_state == "todo":
                task = existing
                if prior_assigned_role:
                    task = store.release_assignment(
                        task_id=args.task_id,
                        actor=args.actor,
                        reason=args.reason,
                        only_if_assigned_role=prior_assigned_role,
                    )
            else:
                raise ValueError("task recover only supports blocked or todo tasks")

            assign_role = None if args.unassign else (args.role or prior_assigned_role or str(task.get("role") or "").strip())
            if assign_role:
                task = store.assign(
                    task_id=args.task_id,
                    role=assign_role,
                    actor=args.actor,
                    reason=args.reason,
                )

            reconcile_task_worktrees(paths, store.list_tasks())
            routed = str(task.get("assigned_role") or "-")
            print(f"Recovered {task['id']} -> state={task['state']} assigned={routed}")
            return 0

        if args.task_command == "set-verification":
            task = store.set_verification_profile(
                task_id=args.task_id,
                actor=args.actor,
                profile=args.profile,
            )
            profile = task.get("intake", {}).get("verification_profile") or "role_default"
            print(f"Updated {task['id']} verification_profile={profile}")
            return 0

        if args.task_command == "review":
            result = apply_review_decision(
                store,
                events,
                review_task_id=args.task_id,
                decision=args.decision,
                actor=args.actor,
                summary=args.summary,
            )
            reconcile_task_worktrees(paths, store.list_tasks())
            parent = result["parent_task"]
            review_task = result["review_task"]
            print(
                f"Reviewed {review_task['id']} decision={args.decision} "
                f"parent={parent['id']} parent_state={parent['state']}"
            )
            return 0

        raise ValueError("task subcommand is required")

    if args.command == "run-coordinator":
        config = load_config(paths)
        run_coordinator(paths, config, resume=bool(args.resume))
        return 0

    if args.command == "run-supervisor":
        config = load_config(paths)
        run_supervisor(paths, config, resume_workers=bool(args.resume_workers))
        return 0

    if args.command == "run-worker":
        config = load_config(paths)
        run_worker(paths, config, role=args.role, resume=bool(args.resume))
        return 0

    raise ValueError(f"Unsupported command: {args.command}")


def _normalize_global_args(argv: list[str]) -> list[str]:
    """Allow --project-root to appear before or after subcommand.

    argparse normally expects global options before the subcommand. This keeps
    UX stable for both:
    - teamctl --project-root /tmp/project init
    - teamctl init --project-root /tmp/project
    """
    args = list(argv)
    if not args:
        return args

    for index, token in enumerate(args):
        if token.startswith("--project-root="):
            value = token.split("=", 1)[1]
            del args[index]
            return ["--project-root", value, *args]

    if "--project-root" in args:
        index = args.index("--project-root")
        if index + 1 < len(args):
            value = args[index + 1]
            del args[index : index + 2]
            return ["--project-root", value, *args]

    return args


def _read_task_description(description: str, *, fallback: str | None = None) -> str:
    text = description
    if not text and not sys.stdin.isatty():
        try:
            text = sys.stdin.read()
        except OSError:
            # Some runners (for example pytest capture) expose a non-tty stdin
            # but disallow direct reads; in that case keep empty description.
            text = ""
    if not text and fallback is not None:
        text = fallback
    return text


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
