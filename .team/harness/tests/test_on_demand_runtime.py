from __future__ import annotations

import copy
import json
import tempfile
import unittest
from unittest.mock import patch

from agent_team_harness import supervisor
from agent_team_harness.config import DEFAULT_CONFIG, load_config
from agent_team_harness.coordinator import route_injected_task
from agent_team_harness.events import EventStore
from agent_team_harness.on_demand import role_needs_worker
from agent_team_harness.paths import TeamPaths, ensure_base_dirs, resolve_project_root
from agent_team_harness.tasks import TaskStore


class FakeProcess:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._returncode: int | None = None

    def poll(self) -> int | None:
        return self._returncode

    def terminate(self) -> None:
        self._returncode = 0


class RoleNeedsWorkerTests(unittest.TestCase):
    def test_on_demand_only_needs_assigned_executable_work(self) -> None:
        tasks = [
            {"id": "unassigned", "role": "harness", "state": "todo", "assigned_role": None},
            {"id": "review", "role": "harness", "state": "review", "assigned_role": "harness"},
            {"id": "blocked", "role": "harness", "state": "blocked", "assigned_role": "harness"},
            {"id": "other-role", "role": "viewer", "state": "todo", "assigned_role": "viewer"},
        ]
        self.assertFalse(role_needs_worker(tasks, "harness", "on_demand"))

        tasks.append({"id": "todo", "role": "harness", "state": "todo", "assigned_role": "harness"})
        self.assertTrue(role_needs_worker(tasks, "harness", "on_demand"))

        tasks[-1]["state"] = "in_progress"
        self.assertTrue(role_needs_worker(tasks, "harness", "on_demand"))

        tasks[-1]["state"] = "review"
        self.assertFalse(role_needs_worker(tasks, "harness", "on_demand"))

    def test_always_on_lifecycle_ignores_task_state(self) -> None:
        self.assertTrue(role_needs_worker([], "harness", "always_on"))


class InjectedTaskRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.paths = self._init_paths(self.temp_dir.name)
        self.config = self._write_config(self.paths)
        self.events = EventStore(self.paths)
        self.task_store = TaskStore(self.paths, self.events)
        self.task_store.ensure_exists()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_feedback_followup_routes_to_idle_lane_even_with_backlog(self) -> None:
        backlog = self.task_store.create_task(
            title="existing urgent backlog",
            role="harness",
            description="preexisting queue should stay queued when operator injects follow-up work",
            actor="test",
            intake_source="manual",
            intake_reason="backlog item",
            priority="urgent",
        )
        parent = self.task_store.create_task(
            title="parent task",
            role="harness",
            description="task receiving operator feedback",
            actor="test",
        )
        followup = self.task_store.create_task(
            title="operator follow-up",
            role="harness",
            description="feedback-directed follow-up",
            actor="operator",
            intake_source="operator_feedback",
            intake_reason="operator feedback follow-up",
            priority="high",
            parent_task_id=parent["id"],
        )
        self.task_store.record_feedback(
            task_id=parent["id"],
            actor="operator",
            reason="route the feedback follow-up now",
            source="operator_feedback",
            priority="high",
            followup_task_id=followup["id"],
            followup_role="harness",
        )

        result = route_injected_task(
            self.config,
            self.task_store,
            events=self.events,
            decision_cache={},
            task_id=followup["id"],
            queue_only=False,
        )

        self.assertEqual(result["decision"], "assigned_injected_task")
        self.assertEqual(result["routed_task"]["id"], followup["id"])
        self.assertEqual(self.task_store.get_task(followup["id"]).get("assigned_role"), "harness")
        self.assertIsNone(self.task_store.get_task(backlog["id"]).get("assigned_role"))

    def test_feedback_followup_stays_queued_while_role_has_active_assignment(self) -> None:
        active = self.task_store.create_task(
            title="active assigned work",
            role="harness",
            description="lane is already busy",
            actor="test",
        )
        self.task_store.assign(
            task_id=active["id"],
            role="harness",
            actor="test",
            reason="mark lane as busy",
        )
        parent = self.task_store.create_task(
            title="parent task",
            role="harness",
            description="task receiving operator feedback",
            actor="test",
        )
        followup = self.task_store.create_task(
            title="operator follow-up",
            role="harness",
            description="feedback-directed follow-up",
            actor="operator",
            intake_source="operator_feedback",
            intake_reason="operator feedback follow-up",
            priority="high",
            parent_task_id=parent["id"],
        )
        self.task_store.record_feedback(
            task_id=parent["id"],
            actor="operator",
            reason="do not steal the active assignment",
            source="operator_feedback",
            priority="high",
            followup_task_id=followup["id"],
            followup_role="harness",
        )

        result = route_injected_task(
            self.config,
            self.task_store,
            events=self.events,
            decision_cache={},
            task_id=followup["id"],
            queue_only=False,
        )

        self.assertEqual(result["decision"], "queued_injected_task")
        self.assertIsNone(self.task_store.get_task(followup["id"]).get("assigned_role"))
        self.assertEqual(self.task_store.get_task(active["id"]).get("assigned_role"), "harness")

    def _init_paths(self, root: str) -> TeamPaths:
        paths = resolve_project_root(root)
        ensure_base_dirs(paths)
        paths.event_log.touch(exist_ok=True)
        paths.worker_pids_file.write_text("{}\n", encoding="utf-8")
        return paths

    def _write_config(self, paths: TeamPaths):
        raw = copy.deepcopy(DEFAULT_CONFIG)
        raw["roles"] = [{"name": "harness", "test_gate": "true"}]
        raw["startup"]["worker_lifecycle"] = "on_demand"
        raw["worker_execution"]["mode"] = "test_gate_only"
        paths.config_file.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        return load_config(paths)


class SupervisorOnDemandLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.paths = self._init_paths(self.temp_dir.name)
        self.config = self._write_config(self.paths)
        self.events = EventStore(self.paths)
        self.task_store = TaskStore(self.paths, self.events)
        self.task_store.ensure_exists()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_idle_lane_stays_parked_until_task_is_assigned(self) -> None:
        self.task_store.create_task(
            title="queued work",
            role="harness",
            description="unassigned todo should not launch a worker",
            actor="test",
        )

        stop_checks = iter([False, True])

        with (
            patch.object(supervisor, "_spawn_worker", side_effect=AssertionError("worker should stay parked")),
            patch.object(supervisor, "stop_requested", side_effect=lambda _paths: next(stop_checks)),
            patch.object(supervisor.time, "sleep", side_effect=lambda _seconds: None),
        ):
            supervisor.run_supervisor(self.paths, self.config, resume_workers=True)

        self.assertEqual(self.paths.worker_pids_file.read_text(encoding="utf-8").strip(), "{}")
        restart_reasons = self._restart_reasons()
        self.assertEqual(restart_reasons, [])

    def test_supervisor_parks_worker_after_task_leaves_executable_state(self) -> None:
        task = self.task_store.create_task(
            title="active work",
            role="harness",
            description="assigned in-progress work should spawn once, then park on review",
            actor="test",
        )
        self.task_store.assign(
            task_id=task["id"],
            role="harness",
            actor="test",
            reason="assign executable work",
        )
        self.task_store.transition(
            task_id=task["id"],
            to_state="in_progress",
            actor="test",
            reason="simulate claimed task",
            evidence=None,
            override_no_review=False,
        )

        fake_process = FakeProcess(pid=4321)
        stop_checks = iter([False, False, True])
        sleep_calls = {"count": 0}
        spawn_calls: list[str] = []
        parked_pids: list[int] = []

        def fake_spawn(paths: TeamPaths, role: str, resume_workers: bool) -> supervisor.ManagedWorker:
            del paths, resume_workers
            spawn_calls.append(role)
            return supervisor.ManagedWorker(role=role, process=fake_process, launched_at=0.0)

        def fake_restart(process: FakeProcess) -> None:
            parked_pids.append(process.pid)
            process.terminate()

        def fake_sleep(_seconds: float) -> None:
            sleep_calls["count"] += 1
            if sleep_calls["count"] == 1:
                self.task_store.transition(
                    task_id=task["id"],
                    to_state="review",
                    actor="test",
                    reason="simulate completed cycle",
                    evidence="test evidence",
                    override_no_review=False,
                )

        with (
            patch.object(supervisor, "_spawn_worker", side_effect=fake_spawn),
            patch.object(supervisor, "_restart_worker", side_effect=fake_restart),
            patch.object(supervisor, "stop_requested", side_effect=lambda _paths: next(stop_checks)),
            patch.object(supervisor.time, "sleep", side_effect=fake_sleep),
        ):
            supervisor.run_supervisor(self.paths, self.config, resume_workers=True)

        self.assertEqual(spawn_calls, ["harness"])
        self.assertEqual(parked_pids, [4321])
        self.assertEqual(self.paths.worker_pids_file.read_text(encoding="utf-8").strip(), "{}")
        self.assertEqual(
            self._restart_reasons(),
            ["spawn_for_assigned_task", "parked_idle"],
        )

    def _restart_reasons(self) -> list[str]:
        return [
            str(event.get("data", {}).get("reason") or "")
            for event in self.events.read_events()
            if event.get("event_type") == "restart_reason" and event.get("role") == "harness"
        ]

    def _init_paths(self, root: str) -> TeamPaths:
        paths = resolve_project_root(root)
        ensure_base_dirs(paths)
        paths.event_log.touch(exist_ok=True)
        paths.worker_pids_file.write_text("{}\n", encoding="utf-8")
        return paths

    def _write_config(self, paths: TeamPaths):
        raw = copy.deepcopy(DEFAULT_CONFIG)
        raw["roles"] = [{"name": "harness", "test_gate": "true"}]
        raw["startup"]["worker_lifecycle"] = "on_demand"
        raw["worker_execution"]["mode"] = "test_gate_only"
        paths.config_file.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        return load_config(paths)


if __name__ == "__main__":
    unittest.main()
