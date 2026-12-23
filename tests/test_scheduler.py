import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from noether.cli import main
from noether.queue import Experiment, Json, Queue, Task, TaskSpec
from noether.resources import Health, Resources, Settings, load_settings
from noether.scheduler import Scheduler


class Clock:
    def __init__(self) -> None:
        """Initialize a controllable clock at a fixed time."""
        self.now = 100.0

    def __call__(self) -> float:
        """Return the simulated current time."""
        return self.now

    def advance(self, seconds: float = 30) -> None:
        """Advance the simulated clock by the requested seconds."""
        self.now += seconds


class FakeProvider:
    def __init__(self) -> None:
        """Create a resource provider with controllable reservation and failure state."""
        self.enabled = True
        self.refuse = False
        self.release_fails = False
        self.state: Health = "healthy"
        self.reserved: dict[str, Json] = {}
        self.releases: list[tuple[str, Json | None]] = []

    def available(self, requirement: Json) -> str | None:
        """Simulate resource availability based on capacity and enablement."""
        return None if self.enabled and not self.reserved else "Busy"

    def reserve(self, identity: str, requirement: Json) -> Json | None:
        """Simulate a reservation and return its handle, or None when refused."""
        if self.refuse:
            return None
        handle = {"device": "test-device", "identity": identity}
        self.reserved[identity] = handle
        return handle

    def health(self, identity: str, handle: Json) -> Health:
        """Return the configured simulated allocation health."""
        return self.state

    def release(self, identity: str, handle: Json | None) -> None:
        """Simulate release, recording the request and optionally failing."""
        if self.release_fails:
            raise RuntimeError("Release unavailable")
        self.releases.append((identity, handle))
        self.reserved.pop(identity, None)


def configured_provider(config: Json) -> FakeProvider:
    """Create a fake provider from a resource configuration dictionary."""
    provider = FakeProvider()
    provider.enabled = config.get("enabled", True)
    return provider


class FakeAgents:
    def __init__(self) -> None:
        """Initialize a controllable agent runtime and action history."""
        self.states: dict[str, str] = {}
        self.prepared: list[str] = []
        self.prompts: list[tuple[str, str]] = []
        self.interruptions: list[str] = []
        self.work_on_prompt = True
        self.start_fails = False

    def prepare(self, experiment: Experiment) -> Json:
        """Create and return a simulated experiment session."""
        identity = f"pane-{len(self.prepared)}"
        self.prepared.append(experiment.id)
        self.states[identity] = "shell"
        return {"pane_id": identity, "terminal_id": f"terminal-{identity}"}

    def start(self, session: Json) -> None:
        """Start a simulated session or raise the configured launch failure."""
        if self.start_fails:
            raise RuntimeError("Agent could not start")
        self.states[session["pane_id"]] = "idle"

    def status(self, session: Json) -> str:
        """Return the current simulated state of the session."""
        return self.states.get(session["pane_id"], "gone")

    def prompt(self, session: Json, prompt: str) -> None:
        """Record a delivered prompt and optionally move the simulated agent to working."""
        identity = session["pane_id"]
        self.prompts.append((identity, prompt))
        if self.work_on_prompt:
            self.states[identity] = "working"

    def interrupt(self, session: Json) -> None:
        """Record the interruption of the simulated session."""
        self.interruptions.append(session["pane_id"])


class SchedulerTest(unittest.TestCase):
    def setUp(self) -> None:
        """Initialize an isolated persistent queue with simulated resources and agents."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.path = self.root / "queue.sqlite3"
        self.queue = Queue(self.path)
        self.addCleanup(self.queue.close)
        self.gpu = FakeProvider()
        self.ram = FakeProvider()
        self.providers = {"gpu": self.gpu, "ram": self.ram}
        self.definitions = {name: {"provider": name} for name in self.providers}
        self.settings = Settings(providers=self.definitions)
        self.resources = Resources(self.queue, self.settings, self.load_provider)
        self.agents = FakeAgents()
        self.clock = Clock()
        self.scheduler = Scheduler(self.queue, self.resources, self.agents, self.clock)

    def load_provider(self, definition: Json) -> FakeProvider:
        """Return the fake provider selected by the supplied configuration."""
        return self.providers[definition["provider"]]

    def create(
        self,
        name: str,
        *,
        priority: int = 0,
        resources: dict[str, Json] | None = None,
        outputs: list[str] | None = None,
    ) -> Task:
        """Register a test experiment with the requested initial task and return the task."""
        project = self.root / f"project-{name}"
        project.mkdir()
        _, task = self.queue.register(
            project,
            name,
            "Research question",
            priority,
            TaskSpec(name, "Do the task", resources=resources or {}, outputs=outputs or []),
        )
        return task

    def current(self, task: Task) -> Task:
        """Read a fresh task record from the queue."""
        return self.queue.task(task.id)

    def pane(self, task: Task) -> str:
        """Return the session pane identity associated with the given task."""
        session = self.queue.experiment(task.experiment_id).session
        assert session is not None
        return str(session["pane_id"])

    def settle(self, task: Task, signal: str = "complete") -> None:
        """Send a task signal and simulate its agent settling before a scheduler tick."""
        self.queue.signal(task.id, self.current(task).number, signal, "result")
        self.agents.states[self.pane(task)] = "idle"
        self.scheduler.tick()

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
        self.agents.states[self.pane(task)] = "idle"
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
        self.agents.states[self.pane(task)] = "working"
        self.scheduler.tick()
        self.assertEqual(self.queue.attempt(self.current(task)).pings, 0)

    def test_blocked_agents_hold_resources_and_receive_no_pings(self) -> None:
        """Keep resources reserved for blocked agents without sending idle reminders."""
        task = self.create("approval")
        self.scheduler.tick()
        self.agents.states[self.pane(task)] = "blocked"
        self.clock.advance(120)
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "blocked")
        self.assertEqual(self.resources.sessions.used(), 1)
        self.assertEqual(len(self.agents.prompts), 1)
        self.agents.states[self.pane(task)] = "working"
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "running")
        self.queue.signal(task.id, 1, "block", "Needs researcher")
        self.agents.states[self.pane(task)] = "idle"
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

    def test_unknown_health_holds_allocations_and_loss_interrupts_then_requeues(self) -> None:
        """Keep uncertain allocations and interrupt, release and requeue on confirmed loss."""
        task = self.create("gpu", resources={"gpu": {}})
        self.scheduler.tick()
        self.gpu.state = "unknown"
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "blocked")
        self.assertEqual(self.resources.sessions.used(), 1)
        self.assertEqual(self.agents.interruptions, [])
        self.gpu.state = "healthy"
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "running")
        self.gpu.state = "lost"
        self.gpu.enabled = False
        self.scheduler.tick()
        self.assertEqual(self.agents.interruptions, [self.pane(task)])
        self.assertTrue(self.gpu.reserved)
        self.assertEqual(self.resources.sessions.used(), 1)
        self.agents.states[self.pane(task)] = "idle"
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
        self.agents.states[self.pane(task)] = "gone"
        recovered.tick()
        self.assertEqual(reopened.task(task.id).number, 2)
        self.assertEqual(reopened.history(task.id)[0]["outcome"], "interrupted")
        self.assertTrue(reopened.history(task.id)[0]["allocations"][0]["released"])

    def test_interrupted_reservation_is_released_by_identity_after_restart(self) -> None:
        """Recover and release an interrupted reservation using its durable identity."""
        task = self.create("reservation", resources={"gpu": {}})
        dispatching = self.queue.begin(task)
        assert dispatching is not None
        intent = self.queue.allocate_intent(dispatching, "gpu", self.definitions["gpu"])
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
        self.queue.set_attempt(dispatching, phase="prompting")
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
        self.assertEqual(self.queue.attempt(self.current(task)).phase, "releasing")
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
        self.assertFalse(reopened.allocations())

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
        self.agents.states[self.pane(task)] = "idle"
        self.scheduler.tick()
        self.assertEqual(self.current(task).state, "cancelled")
        self.assertEqual(self.resources.sessions.used(), 0)

    def test_configuration_reload_registers_provider_and_changes_capacity_without_preemption(
        self,
    ) -> None:
        """Reload providers and capacity without preempting live allocations."""
        self.resources.reload(Settings())
        gpu = self.create("gpu", resources={"gpu": {}})
        other = self.create("other")
        self.scheduler.tick()
        self.assertEqual(self.current(gpu).state, "queued")
        self.resources.reload(Settings(sessions=2, providers=self.definitions))
        self.scheduler.tick()
        self.assertEqual(self.current(gpu).state, "running")
        self.resources.reload(Settings(sessions=1, providers=self.definitions))
        third = self.create("third")
        self.scheduler.tick()
        self.assertEqual(self.resources.sessions.used(), 2)
        self.assertEqual(self.current(third).state, "queued")
        self.settle(gpu)
        self.assertEqual(self.current(third).state, "queued")
        self.settle(other)
        self.assertEqual(self.current(third).state, "running")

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

    def test_provider_configuration_changes_wait_for_old_allocation(self) -> None:
        """Defer new provider configurations until previous allocations are released."""
        self.resources.reload(Settings(sessions=2, providers=self.definitions))
        first = self.create("old", resources={"gpu": {}})
        self.scheduler.tick()
        self.resources.reload(Settings(sessions=2, providers={"gpu": {"provider": "ram"}}))
        second = self.create("new", resources={"gpu": {}})
        self.scheduler.tick()
        self.assertIn("configuration change", self.current(second).reason or "")
        self.assertTrue(self.gpu.reserved)
        self.settle(first)
        self.assertFalse(self.gpu.reserved)
        self.assertTrue(self.ram.reserved)
        self.assertEqual(self.current(second).state, "running")

    def test_registered_python_provider_is_loaded_from_configuration(self) -> None:
        """Verify a configured Python provider factory is imported and instantiated."""
        (self.root / "config.toml").write_text(
            '[scheduler]\nsessions = 0\n[resources.human]\nprovider = "test_scheduler:configured_provider"\n'
            "[resources.human.config]\nenabled = false\n",
            encoding="utf-8",
        )
        settings = load_settings(self.root)
        resources = Resources(self.queue, settings)
        task = self.create("human", resources={"human": {}})
        self.assertIn("session", resources.waiting(task) or "")
        resources.reload(Settings(sessions=1, providers=settings.providers))
        self.assertEqual(resources.waiting(task), "Resource human: Busy")

    def test_cli_and_scheduler_communicate_through_shared_database(self) -> None:
        """Exercise CLI task creation and signals against the scheduler's persistent queue."""
        project = self.root / "cli-project"
        project.mkdir()
        (project / "noether.toml").write_text('[agent]\nkind = "opencode"\n', encoding="utf-8")
        home = self.root / "cli-home"
        output = io.StringIO()
        with (
            patch.dict(os.environ, {"NOETHER_HOME": str(home)}),
            patch("noether.cli.Path.cwd", return_value=project),
            patch("noether.herdr.ensure_scheduler") as ensure,
            redirect_stdout(output),
        ):
            self.assertEqual(
                main(["experiment", "run", "--name", "test", "--desc", "Research question"]), 0
            )
            ensure.assert_called_once_with(home)
            name = output.getvalue().strip()
        database = Queue(home / "queue.sqlite3")
        self.addCleanup(database.close)
        registered = database.experiment(name, project)
        first = database.tasks(registered.id)[0]
        spec = project / "task.json"
        spec.write_text(
            json.dumps({"title": "Write report", "prompt": "Report", "dependencies": [first.id]}),
            encoding="utf-8",
        )
        scheduler = Scheduler(database, Resources(database, Settings()), self.agents, self.clock)
        with (
            patch.dict(os.environ, {"NOETHER_HOME": str(home)}),
            patch("noether.cli.Path.cwd", return_value=project),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(
                    main(["task", "add", "--experiment", registered.id, "--spec", str(spec)]), 0
                )
            second = output.getvalue().strip()
            scheduler.tick()
            self.assertEqual(database.task(first.id).state, "running")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(["task", "complete", first.id, "--attempt", "2"]), 1)
            plan = project / first.spec.outputs[0]
            plan.write_text("Plan", encoding="utf-8")
            self.assertEqual(main(["task", "complete", first.id, "--attempt", "1"]), 0)
            session = database.experiment(registered.id).session
            assert session is not None
            self.agents.states[session["pane_id"]] = "idle"
            scheduler.tick()
            self.assertEqual(database.task(second).state, "running")
            self.assertEqual(main(["task", "complete", second, "--attempt", "1"]), 0)
            self.agents.states[session["pane_id"]] = "idle"
            scheduler.tick()
            self.assertEqual(database.experiment_state(registered.id), "completed")


if __name__ == "__main__":
    unittest.main()
