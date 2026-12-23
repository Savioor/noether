"""Protocol for scheduler-managed research agent sessions."""

from typing import Protocol

from noether.experiment import task_prompt
from noether.queue import Experiment, Json, Queue, Task
from noether.states import AgentState


class AgentRuntime(Protocol):
    def prepare(self, experiment: Experiment) -> Json:
        """Prepare a session for an experiment and return its durable identifiers."""
        ...

    def start(self, session: Json) -> None:
        """Start execution in the supplied research agent session."""
        ...

    def status(self, session: Json) -> AgentState:
        """Return the observed execution state of a research agent session."""
        ...

    def prompt(self, session: Json, prompt: str) -> None:
        """Send the instruction text to the supplied agent session."""
        ...

    def interrupt(self, session: Json) -> None:
        """Request an interruption of the supplied session."""
        ...


def build_task_prompt(queue: Queue, task: Task) -> str:
    """Build the current task's prompt from its allocations and prerequisite results."""
    experiment = queue.experiment(task.experiment_id)
    allocations = {
        allocation.resource: allocation.handle for allocation in queue.attempts.allocations(task)
    }
    dependencies = [queue.task(identity) for identity in task.spec.dependencies]
    return task_prompt(experiment, task, allocations, dependencies)
