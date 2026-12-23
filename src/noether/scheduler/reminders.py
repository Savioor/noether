"""Monitor idle agents and send bounded task reminders."""

from collections.abc import Callable

from noether.queue import Attempt, Json, Queue, Task
from noether.resources import Resources
from noether.scheduler.runtime import AgentRuntime, build_task_prompt
from noether.states import TaskSignal, TaskState

MAX_PINGS = 3


class IdleReminders:
    def __init__(
        self, queue: Queue, resources: Resources, agents: AgentRuntime, clock: Callable[[], float]
    ) -> None:
        """Use the scheduler's shared queue, resources, agent runtime and clock."""
        self.queue = queue
        self.resources = resources
        self.agents = agents
        self.clock = clock

    def ping(self, task: Task, attempt: Attempt) -> None:
        """Send bounded reminders to an idle agent or mark its task blocked."""
        task = self.queue.task(task.id)
        if task.signal is not None or task.state != TaskState.RUNNING:
            return
        now = self.clock()
        if attempt.idle_since is None:
            self.queue.attempts.update(task, idle_since=now)
        elif now - attempt.idle_since >= self.resources.settings.idle_seconds:
            if attempt.pings >= MAX_PINGS:
                try:
                    self.queue.signal(
                        task.id,
                        task.number,
                        TaskSignal.BLOCK,
                        "Agent did not respond to three idle reminders.",
                    )
                except ValueError:
                    # A concurrent CLI signal takes precedence over a reminder.
                    if self.queue.task(task.id).signal is None:
                        raise
                    return
                self.queue.state(
                    task, TaskState.BLOCKED, "Agent did not respond to three idle reminders."
                )
            elif attempt.session is not None:
                self.send(
                    task,
                    attempt.session,
                    "The task is still active. Continue or signal its outcome.",
                )
                self.queue.attempts.update(task, idle_since=now, pings=attempt.pings + 1)

    def send(self, task: Task, session: Json, reason: str) -> None:
        """Deliver a reminder with task context and record any delivery failure."""
        try:
            self.agents.prompt(session, f"{reason}\n\n{build_task_prompt(self.queue, task)}")
        except Exception as error:
            self.queue.state(
                self.queue.task(task.id), TaskState.BLOCKED, f"Agent reminder failed: {error}"
            )
