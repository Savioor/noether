"""Synchronous task dispatch and reconciliation of active attempts."""

import time
from collections.abc import Callable

from noether.experiment import update_launch
from noether.queue import Attempt, Json, Queue, Task
from noether.resources import Resources
from noether.scheduler.reminders import IdleReminders
from noether.scheduler.runtime import AgentRuntime, build_task_prompt
from noether.states import (
    AgentState,
    AttemptOutcome,
    AttemptPhase,
    Health,
    LaunchStatus,
    TaskSignal,
    TaskState,
)

IDLE = (AgentState.IDLE, AgentState.DONE)
STOPPED = (AgentState.SHELL, AgentState.GONE)


class Scheduler:
    def __init__(
        self,
        queue: Queue,
        resources: Resources,
        agents: AgentRuntime,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Initialize the scheduler with its queue, resource pool, agent runtime and clock."""
        self.queue = queue
        self.resources = resources
        self.agents = agents
        self.clock = clock
        self.reminders = IdleReminders(queue, resources, agents, clock)

    def tick(self) -> None:
        """Reconcile active attempts and synchronously dispatch eligible queued tasks."""
        for task in self.queue.active():
            self._reconcile(task)
        for task in self.queue.queued():
            reason = (
                self.queue.waiting(task)
                or self.resources.waiting(task)
                or self._session_waiting(task)
            )
            if reason:
                self.queue.state(task, TaskState.QUEUED, reason)
                continue
            current = self.queue.begin(task)
            if current is not None:
                self._dispatch(current)

    def _status(self, session: Json | None) -> AgentState:
        """Resolve an agent session state, preserving uncertainty after observation failures."""
        if session is None:
            return AgentState.GONE
        try:
            return AgentState(self.agents.status(session))
        except Exception:
            # An unreachable server or a failed observation is not evidence of a stopped agent.
            return AgentState.UNKNOWN

    def _session_waiting(self, task: Task) -> str | None:
        """Return a blocker if an experiment's reusable session is unavailable."""
        session = self.queue.experiment(task.experiment_id).session
        state = self._status(session)
        return None if state in (*IDLE, *STOPPED) else f"Experiment agent is {state}."

    def _dispatch(self, task: Task) -> None:
        """Reserve resources and start or reuse the agent for a claimed task."""
        reason = self.resources.reserve(task)
        if reason:
            self._finish(task, AttemptOutcome.UNAVAILABLE, TaskState.QUEUED, reason)
            return
        current = self.queue.task(task.id)
        if current.signal == TaskSignal.CANCEL:
            self._finish(current, AttemptOutcome.CANCELLED, TaskState.CANCELLED, current.message)
            return
        experiment = self.queue.experiment(task.experiment_id)
        try:
            session = experiment.session
            state = self._status(session)
            if session is None or state == AgentState.GONE:
                session = self.agents.prepare(experiment)
                state = AgentState.SHELL
            self.queue.session(task, session)
            self.queue.attempts.update(task, phase=AttemptPhase.STARTING)
            if state == AgentState.SHELL:
                self.agents.start(session)
            self._start_when_ready(self.queue.task(task.id), session)
        except Exception as error:
            attempt = self.queue.attempts.get(task)
            reason = f"Agent launch failed: {error}"
            if self._status(attempt.session) in STOPPED:
                self._finish(task, AttemptOutcome.FAILED, TaskState.FAILED, reason)
            else:
                self.queue.attempts.update(task, reason=reason)
                self.queue.state(self.queue.task(task.id), TaskState.BLOCKED, reason)
            update_launch(experiment, LaunchStatus.FAILED, error=reason)

    def _start_when_ready(self, task: Task, session: Json) -> None:
        """Deliver a task prompt when its agent is idle and mark execution active."""
        if task.signal == TaskSignal.CANCEL:
            self._stop(task, self.queue.attempts.get(task), self._status(session))
            return
        state = self._status(session)
        if state in STOPPED:
            self._finish(
                task,
                AttemptOutcome.FAILED,
                TaskState.FAILED,
                "Agent stopped before receiving its task.",
            )
            return
        if state not in IDLE:
            self.queue.state(
                task, TaskState.BLOCKED, f"Waiting for the agent to become ready ({state})."
            )
            return
        experiment = self.queue.experiment(task.experiment_id)
        self.queue.attempts.update(task, phase=AttemptPhase.PROMPTING)
        try:
            self.agents.prompt(session, build_task_prompt(self.queue, task))
        except Exception as error:
            self.queue.state(task, TaskState.BLOCKED, f"Prompt delivery uncertain: {error}")
            return
        self.queue.attempts.update(
            task, phase=AttemptPhase.RUNNING, idle_since=self.clock(), reason=None
        )
        self.queue.state(task, TaskState.RUNNING)
        update_launch(experiment, LaunchStatus.PROMPTED, session=session)

    def _reconcile(self, task: Task) -> None:
        """Recover an attempt's pending allocation, release or execution phase."""
        attempt = self.queue.attempts.get(task)
        if attempt.phase == AttemptPhase.RELEASING:
            self._release(task)
            return
        if attempt.phase == AttemptPhase.ALLOCATING:
            # A restarted scheduler cannot assume a partially reserved attempt was dispatched.
            self._finish(
                task,
                AttemptOutcome.INTERRUPTED,
                TaskState.QUEUED,
                "Dispatch interrupted before execution.",
            )
            return

        self._reconcile_execution(task, attempt)

    def _reconcile_execution(self, task: Task, attempt: Attempt) -> None:
        """Process current signals, agent state and allocation health for an attempt."""
        state = self._status(attempt.session)
        if task.signal in (TaskSignal.CANCEL, TaskSignal.INTERRUPT):
            self._stop(task, attempt, state)
            return
        if task.signal in (TaskSignal.COMPLETE, TaskSignal.FAIL) and state in (*IDLE, *STOPPED):
            self._outcome(task, attempt, state)
            return
        if state in STOPPED:
            self._lost_agent(task, attempt)
            return
        health, reason = self.resources.health(task)
        if health == Health.LOST:
            self.queue.interrupt(task, reason or "Resource allocation lost.")
            self._stop(self.queue.task(task.id), attempt, state)
            return
        if health == Health.UNKNOWN:
            self.queue.state(task, TaskState.BLOCKED, reason)
            return
        self._reconcile_agent(task, attempt, state)

    def _lost_agent(self, task: Task, attempt: Attempt) -> None:
        """Finalize or requeue an attempt when its research agent session is lost."""
        if attempt.phase == AttemptPhase.STARTING and attempt.reason:
            self._finish(task, AttemptOutcome.FAILED, TaskState.FAILED, attempt.reason)
        else:
            self._finish(
                task,
                AttemptOutcome.INTERRUPTED,
                TaskState.QUEUED,
                "Research agent session was lost.",
            )

    def _reconcile_agent(self, task: Task, attempt: Attempt, state: AgentState) -> None:
        """Reconcile agent activity, blockers and idle reminders with the task state."""
        if attempt.phase == AttemptPhase.STARTING:
            if attempt.session is not None:
                self._start_when_ready(task, attempt.session)
            return
        if attempt.phase == AttemptPhase.PROMPTING:
            # The prompt may already have been delivered. Adopt the attempt and use idle reminders.
            self.queue.attempts.update(task, phase=AttemptPhase.RUNNING, idle_since=self.clock())
        if task.signal == TaskSignal.BLOCK:
            self.queue.state(task, TaskState.BLOCKED, task.message or "Agent reported a blocker.")
        elif state in (AgentState.BLOCKED, AgentState.UNKNOWN):
            self.queue.state(task, TaskState.BLOCKED, f"Herdr agent is {state}.")
        elif state == AgentState.WORKING:
            self.queue.state(task, TaskState.RUNNING)
            if attempt.idle_since is not None or attempt.pings:
                self.queue.attempts.update(task, idle_since=None, pings=0)
        elif state in IDLE:
            self.queue.state(task, TaskState.RUNNING)
            if task.signal is None:
                self.reminders.ping(self.queue.task(task.id), self.queue.attempts.get(task))

    def _outcome(self, task: Task, attempt: Attempt, state: AgentState) -> None:
        """Validate the signalled task outcome against execution state and expected outputs."""
        if task.signal == TaskSignal.FAIL:
            self._finish(
                task,
                AttemptOutcome.FAILED,
                TaskState.FAILED,
                task.message or "Agent reported failure.",
            )
            return
        experiment = self.queue.experiment(task.experiment_id)
        missing = [path for path in task.spec.outputs if not (experiment.project / path).exists()]
        if not missing:
            self._finish(task, AttemptOutcome.COMPLETED, TaskState.COMPLETED, task.message)
        elif state in STOPPED:
            self._finish(
                task,
                AttemptOutcome.INTERRUPTED,
                TaskState.QUEUED,
                f"Expected outputs missing: {', '.join(missing)}",
            )
        elif attempt.session is not None:
            if not self.queue.clear_signal(task):
                return
            self.queue.state(
                task, TaskState.RUNNING, f"Expected outputs missing: {', '.join(missing)}"
            )
            self.queue.attempts.update(task, idle_since=self.clock(), pings=0)
            self.reminders.send(
                task,
                attempt.session,
                f"Completion rejected. Missing outputs: {', '.join(missing)}.",
            )

    def _stop(self, task: Task, attempt: Attempt, state: AgentState) -> None:
        """Request an interruption and finish the attempt once execution has stopped."""
        if state in (*IDLE, *STOPPED):
            if task.signal == TaskSignal.CANCEL:
                self._finish(task, AttemptOutcome.CANCELLED, TaskState.CANCELLED, task.message)
            else:
                self._finish(task, AttemptOutcome.INTERRUPTED, TaskState.QUEUED, task.message)
        elif (
            state in (AgentState.WORKING, AgentState.BLOCKED)
            and attempt.session is not None
            and not attempt.stop_sent
        ):
            try:
                self.agents.interrupt(attempt.session)
                self.queue.attempts.update(task, stop_sent=1)
            except Exception as error:
                self.queue.state(task, TaskState.BLOCKED, f"Agent interruption failed: {error}")
                return
            self.queue.state(task, TaskState.BLOCKED, "Waiting for the agent to stop.")
        else:
            self.queue.state(
                task, TaskState.BLOCKED, "Waiting for confirmation that execution stopped."
            )

    def _finish(
        self, task: Task, outcome: AttemptOutcome, next_state: TaskState, reason: str | None
    ) -> None:
        """Record an attempt's outcome and initiate the release of its resources."""
        self.queue.attempts.update(
            task,
            phase=AttemptPhase.RELEASING,
            outcome=outcome,
            next_state=next_state,
            reason=reason,
        )
        self._release(self.queue.task(task.id))

    def _release(self, task: Task) -> None:
        """Retry resource release and finalize the attempt once all allocations are released."""
        reason = self.resources.release(task)
        if reason is None:
            self.queue.finish(task)
        else:
            self.queue.state(task, TaskState.BLOCKED, reason)
