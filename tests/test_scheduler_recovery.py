from noether.queue import Queue
from noether.resources import Health, Resources
from noether.scheduler import Scheduler
from noether.states import AgentState, AttemptPhase
from scheduler_fixtures import SchedulerTestCase


class RecoveryTest(SchedulerTestCase):
    def test_unknown_health_holds_allocations_and_loss_interrupts_then_requeues(self) -> None:
        """Keep uncertain allocations and interrupt, release and requeue on confirmed loss."""
        task = self.create("gpu", resources={"gpu": {}})
        self.scheduler.tick()
        self.gpu.state = Health.UNKNOWN
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "blocked")
        self.assertEqual(self.resources.sessions.used(), 1)
        self.assertEqual(self.agents.interruptions, [])
        self.gpu.state = Health.HEALTHY
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "running")
        self.gpu.state = Health.LOST
        self.gpu.enabled = False
        self.scheduler.tick()
        self.assertEqual(self.agents.interruptions, [self.pane(task)])
        self.assertTrue(self.gpu.reserved)
        self.assertEqual(self.resources.sessions.used(), 1)
        self.agents.states[self.pane(task)] = AgentState.IDLE
        self.gpu.release_fails = True
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "blocked")
        self.assertEqual(self.resources.sessions.used(), 1)
        self.gpu.release_fails = False
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "queued")
        self.assertEqual(self.queue.history(task.id)[0]["outcome"], "interrupted")
        self.assertEqual(self.resources.sessions.used(), 0)

    def test_restart_reconciles_live_and_lost_executions(self) -> None:
        """Verify scheduler restart reconciles surviving and lost agent sessions."""
        task = self.create("restart")
        self.scheduler.tick()
        reopened = Queue(self.path)
        self.addCleanup(reopened.close)
        recovered = Scheduler(
            reopened,
            Resources(reopened, self.settings, self.load_provider),
            self.agents,
            self.clock,
        )
        recovered.tick()
        self.assertEqual(reopened.task(task.id).number, 1)
        self.assertEqual(len(self.agents.prompts), 1)
        self.agents.states[self.pane(task)] = AgentState.GONE
        recovered.tick()
        self.assertEqual(reopened.task(task.id).number, 2)
        self.assertEqual(reopened.history(task.id)[0]["outcome"], "interrupted")
        self.assertTrue(reopened.history(task.id)[0]["allocations"][0]["released"])

    def test_interrupted_reservation_is_released_by_identity_after_restart(self) -> None:
        """Recover and release an interrupted reservation using its durable identity."""
        task = self.create("reservation", resources={"gpu": {}})
        dispatching = self.queue.begin(task)
        assert dispatching is not None
        intent = self.queue.attempts.allocate_intent(dispatching, "gpu", self.definitions["gpu"])
        self.gpu.reserve(intent.id, {})
        self.gpu.enabled = False
        self.scheduler.tick()
        self.assertEqual(self.gpu.releases, [(intent.id, None)])
        self.assertFalse(self.gpu.reserved)
        self.assertEqual(self.current(task).state, "queued")
        self.assertEqual(self.queue.history(task.id)[0]["outcome"], "interrupted")

    def test_restart_after_uncertain_prompt_adopts_attempt_before_reminder(self) -> None:
        """Adopt an uncertain prompt delivery on restart before sending idle reminders."""
        task = self.create("prompt-recovery")
        dispatching = self.queue.begin(task)
        assert dispatching is not None
        self.assertIsNone(self.resources.reserve(dispatching))
        session = self.agents.prepare(self.queue.experiment(task.experiment_id))
        self.queue.session(dispatching, session)
        self.agents.start(session)
        self.queue.attempts.update(dispatching, phase=AttemptPhase.PROMPTING)
        self.scheduler.tick()
        self.assertEqual(self.current(task).number, 1)
        self.assertEqual(self.current(task).state, "running")
        self.assertEqual(self.agents.prompts, [])
        self.clock.advance()
        self.scheduler.tick()
        self.assertEqual(len(self.agents.prompts), 1)
        self.assertIn(f"Task ID: {task.id}", self.agents.prompts[0][1])
        self.assertEqual(self.resources.sessions.used(), 1)

    def test_release_retry_survives_scheduler_restart(self) -> None:
        """Verify an unfinished resource release is retried after restart."""
        task = self.create("release-recovery", resources={"gpu": {}})
        self.scheduler.tick()
        self.gpu.release_fails = True
        self.settle(task)
        self.assertEqual(self.current(task).state, "blocked")
        self.assertEqual(self.queue.attempts.get(self.current(task)).phase, "releasing")
        self.gpu.release_fails = False
        reopened = Queue(self.path)
        self.addCleanup(reopened.close)
        recovered = Scheduler(
            reopened,
            Resources(reopened, self.settings, self.load_provider),
            self.agents,
            self.clock,
        )
        recovered.tick()
        self.assertEqual(reopened.task(task.id).state, "completed")
        self.assertEqual(len(self.agents.prompts), 1)
        self.assertFalse(reopened.attempts.allocations())

    def test_agent_launch_failure_preserves_pane_and_requires_retry(self) -> None:
        """Preserve the agent pane and require explicit retry after launch failure."""
        self.agents.start_fails = True
        task = self.create("launch-failure")
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "failed")
        self.assertIn("Agent could not start", self.current(task).reason or "")
        self.assertEqual(self.resources.sessions.used(), 0)
        pane = self.pane(task)
        self.scheduler.tick()
        self.assertEqual(self.current(task).number, 1)
        self.agents.start_fails = False
        self.queue.retry(task.id)
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "running")
        self.assertEqual(self.pane(task), pane)
        self.assertEqual(len(self.agents.prepared), 1)

    def test_cancel_waits_for_running_attempt_to_stop(self) -> None:
        """Retain allocations after cancellation until the active agent stops."""
        task = self.create("cancel")
        queued = self.create("queued")
        self.scheduler.tick()
        self.queue.cancel(queued.id)
        self.assertEqual(self.current(queued).state, "cancelled")
        self.queue.cancel(task.id)
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "blocked")
        self.assertEqual(self.resources.sessions.used(), 1)
        self.agents.states[self.pane(task)] = AgentState.IDLE
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "cancelled")
        self.assertEqual(self.resources.sessions.used(), 0)
