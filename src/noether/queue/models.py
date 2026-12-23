"""Domain records for the durable task queue."""

from dataclasses import dataclass, field
from pathlib import Path

from noether.queue.utils import Json, dumps
from noether.states import (
    ACTIVE,
    AttemptOutcome,
    AttemptPhase,
    ExperimentState,
    TaskSignal,
    TaskState,
)


@dataclass(frozen=True)
class TaskSpec:
    """Instructions, requirements and expected results for a schedulable task.

    Dependencies contain prerequisite task IDs within the same experiment.
    Resources map provider names to requirement objects and include one session slot.
    Outputs are paths relative to the research repository.
    """

    title: str
    prompt: str
    dependencies: list[str] = field(default_factory=list)
    resources: dict[str, Json] = field(default_factory=dict)
    outputs: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Validate and normalize the mandatory session requirement once at construction."""
        session = {"count": 1}
        if dumps(self.resources.get("sessions", session)) != dumps(session):
            raise ValueError("Every task requires exactly one session slot.")
        object.__setattr__(self, "resources", {"sessions": session, **self.resources})

    def requirements(self) -> dict[str, Json]:
        """Return a copy of the already normalized resource requirements."""
        return self.resources.copy()

    @classmethod
    def parse(cls, value: Json) -> "TaskSpec":
        """Validate a JSON task specification and return its typed representation."""
        if not isinstance(value, dict):
            raise ValueError("Task specification must be a JSON object.")
        unknown = value.keys() - {"title", "prompt", "dependencies", "resources", "outputs"}
        if unknown:
            raise ValueError(f"Unknown task fields: {', '.join(sorted(unknown))}")
        title, prompt = value.get("title"), value.get("prompt")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Task title is required.")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Task prompt is required.")
        dependencies = value.get("dependencies", [])
        outputs = value.get("outputs", [])
        resources = value.get("resources", {})
        for name, items in (("dependencies", dependencies), ("outputs", outputs)):
            if not isinstance(items, list) or any(
                not isinstance(item, str) or not item for item in items
            ):
                raise ValueError(f"Task {name} must be a list of nonempty strings.")
        if not isinstance(resources, dict) or any(
            not isinstance(key, str) or not key or not isinstance(request, dict)
            for key, request in resources.items()
        ):
            raise ValueError("Task resources must map provider names to request objects.")
        if any(Path(output).is_absolute() or ".." in Path(output).parts for output in outputs):
            raise ValueError("Task outputs must be relative to the research repository.")
        return cls(title, prompt, list(dict.fromkeys(dependencies)), resources, outputs)


@dataclass(frozen=True)
class Experiment:
    """Durable research question and scheduling priority for one research repository.

    Higher priority values dispatch first.
    Session holds the reusable research agent's runtime identifiers, when available.
    """

    id: str
    project: Path
    name: str
    description: str
    priority: int
    session: Json | None


@dataclass(frozen=True)
class Task:
    """A stable task identity, current specification and lifecycle state.

    Number is the active or most recent attempt number, initially zero.
    Reason explains a waiting condition or the latest outcome.
    Signal and message carry an attempt-scoped agent or researcher request.
    """

    id: str
    experiment_id: str
    spec: TaskSpec
    state: TaskState
    reason: str | None
    number: int
    signal: TaskSignal | None
    message: str | None


@dataclass(frozen=True)
class Attempt:
    """Execution of a task with a numbered lifecycle, session and eventual outcome.

    Next state is the task state to apply after releasing allocations.
    Idle since records when waiting began and pings counts unanswered reminders.
    Stop sent records whether the agent has already received an interruption.
    """

    task_id: str
    number: int
    phase: AttemptPhase
    session: Json | None
    outcome: AttemptOutcome | None
    next_state: TaskState | None
    reason: str | None
    idle_since: float | None
    pings: int
    stop_sent: bool


@dataclass(frozen=True)
class Allocation:
    """A durable reservation of a resource for a task attempt.

    Resource is the registered provider name and ID identifies this attempt's reservation.
    Definition snapshots the provider configuration used to acquire and release it.
    Handle is the provider's serializable reservation result, absent until confirmed.
    """

    id: str
    resource: str
    definition: Json
    handle: Json | None


def derive_experiment_state(tasks: list[Task]) -> ExperimentState:
    """Derive an experiment's current state from its task states."""
    states = {task.state for task in tasks}
    if states & set(ACTIVE):
        return ExperimentState.RUNNING
    if states == {TaskState.CANCELLED}:
        return ExperimentState.CANCELLED
    if states <= {TaskState.COMPLETED, TaskState.CANCELLED}:
        return ExperimentState.COMPLETED
    return ExperimentState.FAILED if TaskState.FAILED in states else ExperimentState.QUEUED
