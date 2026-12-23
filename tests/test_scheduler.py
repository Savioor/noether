from noether.queue import TaskSpec
from noether.resources import Settings
from noether.states import AgentState
from scheduler_fixtures import SchedulerTestCase


class DispatchTest(SchedulerTestCase):
    def test_priority_fifo_and_missing_provider_do_not_block_queue(self) -> None:
        """Verify priority and FIFO order while skipping an unregistered resource."""
        missing = self.create("missing", priority=10, resources={"human": {}})
        low = self.create("low")
        high = self.create("high", priority=2)
        later = self.create("later", priority=2)
        self.scheduler.tick()
        self.assertEqual(self.current(high).state, "running")
        self.assertIn("not registered", self.current(missing).reason or "")
        self.assertEqual(self.current(low).state, "queued")
        self.assertEqual(self.resources.sessions.used(), 1)
        self.settle(high)
        self.assertEqual(self.current(later).state, "running")
        self.settle(later)
        self.assertEqual(self.current(low).state, "running")

    def test_dependencies_and_one_active_task_per_experiment_reuse_session(self) -> None:
        """Verify dependency ordering and reuse of one active session per experiment."""
        self.resources.reload(Settings(sessions=2, providers=self.definitions))
        first = self.create("first")
        independent = self.queue.add(first.experiment_id, TaskSpec("independent", "Work"))
        dependent = self.queue.add(
            first.experiment_id, TaskSpec("dependent", "Work", dependencies=[first.id])
        )
        other = self.create("other")
        self.scheduler.tick()
        self.assertEqual(self.current(first).state, "running")
        self.assertEqual(self.current(other).state, "running")
        self.assertEqual(self.current(independent).state, "queued")
        pane = self.pane(first)
        self.settle(first)
        self.assertEqual(self.current(independent).state, "running")
        self.assertEqual(self.pane(independent), pane)
        self.settle(independent)
        self.assertEqual(self.current(dependent).state, "running")
        self.assertEqual(len(self.agents.prepared), 2)

    def test_partial_reservation_releases_gpu_and_session(self) -> None:
        """Ensure partial reservation failure releases allocations and allows other work."""
        self.ram.refuse = True
        unavailable = self.create(
            "unavailable", resources={"gpu": {"count": 2}, "ram": {"gb": 128}}
        )
        other = self.create("other")
        self.scheduler.tick()
        self.assertEqual(self.current(unavailable).state, "queued")
        self.assertEqual(self.current(other).state, "running")
        self.assertFalse(self.gpu.reserved)
        self.assertEqual(len(self.gpu.releases), 1)
        self.assertEqual(self.resources.sessions.used(), 1)
        attempt = self.queue.history(unavailable.id)[0]
        self.assertEqual(attempt["outcome"], "unavailable")
        self.assertTrue(all(item["released"] for item in attempt["allocations"]))

    def test_completion_requires_signal_output_and_settled_execution(self) -> None:
        """Require a completion signal, expected output and settled agent before finishing."""
        task = self.create("outputs", outputs=["result.txt"])
        self.scheduler.tick()
        self.queue.signal(task.id, 1, "complete", "done")
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "running")
        self.assertEqual(self.resources.sessions.used(), 1)
        self.agents.states[self.pane(task)] = AgentState.IDLE
        self.scheduler.tick()
        self.assertIn("Missing outputs", self.agents.prompts[-1][1])
        self.assertIsNone(self.current(task).signal)
        project = self.queue.experiment(task.experiment_id).project
        (project / "result.txt").write_text("evidence", encoding="utf-8")
        self.settle(task)
        self.assertEqual(self.current(task).state, "completed")
        self.assertEqual(self.queue.experiment_state(task.experiment_id), "completed")
        self.assertEqual(self.resources.sessions.used(), 0)
        self.queue.add(task.experiment_id, TaskSpec("follow-up", "Analyze", dependencies=[task.id]))
        self.assertEqual(self.queue.experiment_state(task.experiment_id), "queued")
        with self.assertRaisesRegex(ValueError, "active attempt"):
            self.queue.signal(task.id, 1, "complete")

    def test_idle_reminders_limit_and_resume(self) -> None:
        """Verify bounded idle reminders and resumption after a blocker."""
        self.agents.work_on_prompt = False
        task = self.create("idle")
        self.scheduler.tick()
        for _ in range(3):
            self.clock.advance()
            self.scheduler.tick()
        self.assertEqual(len(self.agents.prompts), 4)
        self.clock.advance()
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "blocked")
        self.clock.advance(300)
        self.scheduler.tick()
        self.assertEqual(len(self.agents.prompts), 4)
        self.assertEqual(self.resources.sessions.used(), 1)
        self.queue.signal(task.id, 1, "resume")
        self.scheduler.tick()
        self.clock.advance()
        self.scheduler.tick()
        self.assertEqual(len(self.agents.prompts), 5)
        self.agents.states[self.pane(task)] = AgentState.WORKING
        self.scheduler.tick()
        self.assertEqual(self.queue.attempts.get(self.current(task)).pings, 0)

    def test_blocked_agents_hold_resources_and_receive_no_pings(self) -> None:
        """Keep resources reserved for blocked agents without sending idle reminders."""
        task = self.create("approval")
        self.scheduler.tick()
        self.agents.states[self.pane(task)] = AgentState.BLOCKED
        self.clock.advance(120)
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "blocked")
        self.assertEqual(self.resources.sessions.used(), 1)
        self.assertEqual(len(self.agents.prompts), 1)
        self.agents.states[self.pane(task)] = AgentState.WORKING
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "running")
        self.queue.signal(task.id, 1, "block", "Needs researcher")
        self.agents.states[self.pane(task)] = AgentState.IDLE
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "blocked")
        self.queue.signal(task.id, 1, "resume")
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "running")

    def test_failed_dependency_requires_explicit_retry_and_rejects_stale_signal(self) -> None:
        """Require retry after failure and reject signals from previous attempts."""
        task = self.create("fail")
        child = self.queue.add(
            task.experiment_id, TaskSpec("child", "Work", dependencies=[task.id])
        )
        self.scheduler.tick()
        self.settle(task, "fail")
        self.assertEqual(self.current(task).state, "failed")
        self.assertIn("failed", self.current(child).reason or "")
        self.scheduler.tick()
        self.assertEqual(self.current(task).number, 1)
        self.queue.retry(task.id)
        self.scheduler.tick()
        self.assertEqual(self.current(task).number, 2)
        with self.assertRaisesRegex(ValueError, "active attempt"):
            self.queue.signal(task.id, 1, "complete")
        self.settle(task)
        self.assertEqual(self.current(child).state, "running")
        self.assertEqual(
            [a["outcome"] for a in self.queue.history(task.id)], ["failed", "completed"]
        )

    def test_graph_validation_and_queued_revision(self) -> None:
        """Verify dependency graph validation and revisions of queued tasks."""
        task = self.create("graph")
        child = self.queue.add(
            task.experiment_id, TaskSpec("child", "Work", dependencies=[task.id])
        )
        other = self.create("other")
        with self.assertRaisesRegex(ValueError, "acyclic"):
            self.queue.update(task.id, TaskSpec("cycle", "Work", dependencies=[child.id]))
        with self.assertRaisesRegex(ValueError, "same experiment"):
            self.queue.add(task.experiment_id, TaskSpec("cross", "Work", dependencies=[other.id]))
        self.queue.update(child.id, TaskSpec("revised", "New work", dependencies=[task.id]))
        self.assertEqual(self.current(child).spec.title, "revised")
        self.scheduler.tick()
        with self.assertRaisesRegex(ValueError, "queued"):
            self.queue.update(task.id, TaskSpec("bad", "Work"))
        with self.assertRaisesRegex(ValueError, "exactly one"):
            TaskSpec.parse(
                {"title": "bad", "prompt": "Work", "resources": {"sessions": {"count": 2}}}
            )

    def test_abandoning_a_failed_task_preserves_its_attempt_and_allows_graph_revision(self) -> None:
        """Preserve attempt history when abandoning a failed task and revising dependencies."""
        failed = self.create("failed")
        replacement = self.queue.add(
            failed.experiment_id, TaskSpec("replacement", "Work", dependencies=[failed.id])
        )
        self.scheduler.tick()
        self.settle(failed, "fail")
        self.queue.cancel(failed.id)
        self.scheduler.tick()
        self.assertIn("cancelled", self.current(replacement).reason or "")
        self.queue.update(replacement.id, TaskSpec("replacement", "Revised work"))
        self.scheduler.tick()
        self.settle(replacement)
        self.assertEqual(self.queue.experiment_state(failed.experiment_id), "completed")
        self.assertEqual(self.queue.history(failed.id)[0]["outcome"], "failed")

    def test_retry_uses_new_queue_position_and_preserves_previous_specification(self) -> None:
        """Verify retries receive a new queue position and retain the previous specification."""
        first = self.create("first")
        self.scheduler.tick()
        self.settle(first, "fail")
        other = self.create("other")
        self.queue.retry(first.id)
        self.queue.update(first.id, TaskSpec("revised", "A different approach"))
        self.scheduler.tick()
        self.assertEqual(self.current(other).state, "running")
        self.assertEqual(self.queue.history(first.id)[0]["spec"]["title"], "first")
        self.settle(other)
        self.assertEqual(self.current(first).number, 2)
        self.assertEqual(self.queue.history(first.id)[1]["spec"]["title"], "revised")
