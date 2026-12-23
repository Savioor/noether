import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from noether.cli import main
from noether.queue import Queue
from noether.resources import Resources, Settings, load_settings
from noether.scheduler import Scheduler
from noether.states import AgentState
from scheduler_fixtures import SchedulerTestCase


class ConfigurationTest(SchedulerTestCase):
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
            '[scheduler]\nsessions = 0\n[resources.human]\nprovider = "scheduler_fixtures:configured_provider"\n'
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
            self.agents.states[session["pane_id"]] = AgentState.IDLE
            scheduler.tick()
            self.assertEqual(database.task(second).state, "running")
            self.assertEqual(main(["task", "complete", second, "--attempt", "1"]), 0)
            self.agents.states[session["pane_id"]] = AgentState.IDLE
            scheduler.tick()
            self.assertEqual(database.experiment_state(registered.id), "completed")
