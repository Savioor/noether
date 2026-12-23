import tempfile
import unittest
from pathlib import Path

from noether.queue import Experiment, Json, Queue, Task, TaskSpec
from noether.resources import Health, Resources, Settings
from noether.scheduler import Scheduler
from noether.states import AgentState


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
        self.state: Health = Health.HEALTHY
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
        self.states: dict[str, AgentState] = {}
        self.prepared: list[str] = []
        self.prompts: list[tuple[str, str]] = []
        self.interruptions: list[str] = []
        self.work_on_prompt = True
        self.start_fails = False

    def prepare(self, experiment: Experiment) -> Json:
        """Create and return a simulated experiment session."""
        identity = f"pane-{len(self.prepared)}"
        self.prepared.append(experiment.id)
        self.states[identity] = AgentState.SHELL
        return {"pane_id": identity, "terminal_id": f"terminal-{identity}"}

    def start(self, session: Json) -> None:
        """Start a simulated session or raise the configured launch failure."""
        if self.start_fails:
            raise RuntimeError("Agent could not start")
        self.states[session["pane_id"]] = AgentState.IDLE

    def status(self, session: Json) -> AgentState:
        """Return the current simulated state of the session."""
        return self.states.get(session["pane_id"], AgentState.GONE)

    def prompt(self, session: Json, prompt: str) -> None:
        """Record a delivered prompt and optionally move the simulated agent to working."""
        identity = session["pane_id"]
        self.prompts.append((identity, prompt))
        if self.work_on_prompt:
            self.states[identity] = AgentState.WORKING

    def interrupt(self, session: Json) -> None:
        """Record the interruption of the simulated session."""
        self.interruptions.append(session["pane_id"])


class SchedulerTestCase(unittest.TestCase):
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
        self.agents.states[self.pane(task)] = AgentState.IDLE
        self.scheduler.tick()
