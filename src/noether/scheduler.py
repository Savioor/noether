"""Single-process dispatch and recovery of durable task attempts."""

import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from filelock import FileLock, Timeout

from noether.experiment import task_prompt, update_launch
from noether.herdr import AgentRuntime as HerdrRuntime
from noether.queue import Attempt, Experiment, Json, Queue, Task
from noether.resources import Resources, Settings, load_settings

IDLE = ("idle", "done")
STOPPED = ("shell", "gone")
MAX_PINGS = 3


class AgentRuntime(Protocol):
    def prepare(self, experiment: Experiment) -> Json:
        """Prepare a session for an experiment and return its durable identifiers."""
        ...

    def start(self, session: Json) -> None:
        """Start execution in the supplied research agent session."""
        ...

    def status(self, session: Json) -> str:
        """Return the observed execution state of a research agent session."""
        ...

    def prompt(self, session: Json, prompt: str) -> None:
        """Send the instruction text to the supplied agent session."""
        ...

    def interrupt(self, session: Json) -> None:
        """Request an interruption of the supplied session."""
        ...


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
                self.queue.state(task, "queued", reason)
                continue
            current = self.queue.begin(task)
            if current is not None:
                self._dispatch(current)

    def _status(self, session: Json | None) -> str:
        """Resolve an agent session state, preserving uncertainty after observation failures."""
        if session is None:
            return "gone"
        try:
            return self.agents.status(session)
        except Exception:
            # An unreachable server or a failed observation is not evidence of a stopped agent.
            return "unknown"

    def _session_waiting(self, task: Task) -> str | None:
        """Return a blocker if an experiment's reusable session is unavailable."""
        session = self.queue.experiment(task.experiment_id).session
        state = self._status(session)
        return None if state in (*IDLE, *STOPPED) else f"Experiment agent is {state}."

    def _dispatch(self, task: Task) -> None:
        """Reserve resources and start or reuse the agent for a claimed task."""
        reason = self.resources.reserve(task)
        if reason:
            self._finish(task, "unavailable", "queued", reason)
            return
        current = self.queue.task(task.id)
        if current.signal == "cancel":
            self._finish(current, "cancelled", "cancelled", current.message)
            return
        experiment = self.queue.experiment(task.experiment_id)
        try:
            session = experiment.session
            state = self._status(session)
            if session is None or state == "gone":
                session = self.agents.prepare(experiment)
                state = "shell"
            self.queue.session(task, session)
            self.queue.set_attempt(task, phase="starting")
            if state == "shell":
                self.agents.start(session)
            self._start_when_ready(self.queue.task(task.id), session)
        except Exception as error:
            attempt = self.queue.attempt(task)
            reason = f"Agent launch failed: {error}"
            if self._status(attempt.session) in STOPPED:
                self._finish(task, "failed", "failed", reason)
            else:
                self.queue.set_attempt(task, reason=reason)
                self.queue.state(self.queue.task(task.id), "blocked", reason)
            update_launch(experiment, "failed", error=reason)

    def _start_when_ready(self, task: Task, session: Json) -> None:
        """Deliver a task prompt when its agent is idle and mark execution active."""
        if task.signal == "cancel":
            self._stop(task, self.queue.attempt(task), self._status(session))
            return
        state = self._status(session)
        if state in STOPPED:
            self._finish(task, "failed", "failed", "Agent stopped before receiving its task.")
            return
        if state not in IDLE:
            self.queue.state(task, "blocked", f"Waiting for the agent to become ready ({state}).")
            return
        experiment = self.queue.experiment(task.experiment_id)
        self.queue.set_attempt(task, phase="prompting")
        try:
            self.agents.prompt(session, self._prompt(task))
        except Exception as error:
            self.queue.state(task, "blocked", f"Prompt delivery uncertain: {error}")
            return
        self.queue.set_attempt(task, phase="running", idle_since=self.clock(), reason=None)
        self.queue.state(task, "running")
        update_launch(experiment, "prompted", session=session)

    def _prompt(self, task: Task) -> str:
        """Build the current task's prompt from its allocations and prerequisite results."""
        experiment = self.queue.experiment(task.experiment_id)
        allocations = {
            allocation.resource: allocation.handle for allocation in self.queue.allocations(task)
        }
        dependencies = [self.queue.task(identity) for identity in task.spec.dependencies]
        return task_prompt(experiment, task, allocations, dependencies)

    def _reconcile(self, task: Task) -> None:
        """Recover an attempt's pending allocation, release or execution phase."""
        attempt = self.queue.attempt(task)
        if attempt.phase == "releasing":
            self._release(task)
            return
        if attempt.phase == "allocating":
            # A restarted scheduler cannot assume a partially reserved attempt was dispatched.
            self._finish(task, "interrupted", "queued", "Dispatch interrupted before execution.")
            return

        self._reconcile_execution(task, attempt)

    def _reconcile_execution(self, task: Task, attempt: Attempt) -> None:
        """Process current signals, agent state and allocation health for an attempt."""
        state = self._status(attempt.session)
        if task.signal in ("cancel", "interrupt"):
            self._stop(task, attempt, state)
            return
        if task.signal in ("complete", "fail") and state in (*IDLE, *STOPPED):
            self._outcome(task, attempt, state)
            return
        if state in STOPPED:
            self._lost_agent(task, attempt)
            return
        health, reason = self.resources.health(task)
        if health == "lost":
            self.queue.interrupt(task, reason or "Resource allocation lost.")
            self._stop(self.queue.task(task.id), attempt, state)
            return
        if health == "unknown":
            self.queue.state(task, "blocked", reason)
            return
        self._reconcile_agent(task, attempt, state)

    def _lost_agent(self, task: Task, attempt: Attempt) -> None:
        """Finalize or requeue an attempt when its research agent session is lost."""
        if attempt.phase == "starting" and attempt.reason:
            self._finish(task, "failed", "failed", attempt.reason)
        else:
            self._finish(task, "interrupted", "queued", "Research agent session was lost.")

    def _reconcile_agent(self, task: Task, attempt: Attempt, state: str) -> None:
        """Reconcile agent activity, blockers and idle reminders with the task state."""
        if attempt.phase == "starting":
            if attempt.session is not None:
                self._start_when_ready(task, attempt.session)
            return
        if attempt.phase == "prompting":
            # The prompt may already have been delivered. Adopt the attempt and use idle reminders.
            self.queue.set_attempt(task, phase="running", idle_since=self.clock())
        if task.signal == "block":
            self.queue.state(task, "blocked", task.message or "Agent reported a blocker.")
        elif state in ("blocked", "unknown"):
            self.queue.state(task, "blocked", f"Herdr agent is {state}.")
        elif state == "working":
            self.queue.state(task, "running")
            if attempt.idle_since is not None or attempt.pings:
                self.queue.set_attempt(task, idle_since=None, pings=0)
        elif state in IDLE:
            self.queue.state(task, "running")
            if task.signal is None:
                self._ping(self.queue.task(task.id), self.queue.attempt(task))

    def _outcome(self, task: Task, attempt: Attempt, state: str) -> None:
        """Validate the signalled task outcome against execution state and expected outputs."""
        if task.signal == "fail":
            self._finish(task, "failed", "failed", task.message or "Agent reported failure.")
            return
        experiment = self.queue.experiment(task.experiment_id)
        missing = [path for path in task.spec.outputs if not (experiment.project / path).exists()]
        if not missing:
            self._finish(task, "completed", "completed", task.message)
        elif state in STOPPED:
            self._finish(
                task, "interrupted", "queued", f"Expected outputs missing: {', '.join(missing)}"
            )
        elif attempt.session is not None:
            if not self.queue.clear_signal(task):
                return
            self.queue.state(task, "running", f"Expected outputs missing: {', '.join(missing)}")
            self.queue.set_attempt(task, idle_since=self.clock(), pings=0)
            self._send_reminder(
                task,
                attempt.session,
                f"Completion rejected. Missing outputs: {', '.join(missing)}.",
            )

    def _ping(self, task: Task, attempt: Attempt) -> None:
        """Send bounded reminders to an idle agent or mark its task blocked."""
        task = self.queue.task(task.id)
        if task.signal is not None or task.state != "running":
            return
        now = self.clock()
        if attempt.idle_since is None:
            self.queue.set_attempt(task, idle_since=now)
        elif now - attempt.idle_since >= self.resources.settings.idle_seconds:
            if attempt.pings >= MAX_PINGS:
                try:
                    self.queue.signal(
                        task.id,
                        task.number,
                        "block",
                        "Agent did not respond to three idle reminders.",
                    )
                except ValueError:
                    # A concurrent CLI signal takes precedence over a reminder.
                    if self.queue.task(task.id).signal is None:
                        raise
                    return
                self.queue.state(task, "blocked", "Agent did not respond to three idle reminders.")
            elif attempt.session is not None:
                self._send_reminder(
                    task,
                    attempt.session,
                    "The task is still active. Continue or signal its outcome.",
                )
                self.queue.set_attempt(task, idle_since=now, pings=attempt.pings + 1)

    def _send_reminder(self, task: Task, session: Json, reason: str) -> None:
        """Deliver a reminder with task context and record any delivery failure."""
        try:
            self.agents.prompt(session, f"{reason}\n\n{self._prompt(task)}")
        except Exception as error:
            self.queue.state(self.queue.task(task.id), "blocked", f"Agent reminder failed: {error}")

    def _stop(self, task: Task, attempt: Attempt, state: str) -> None:
        """Request an interruption and finish the attempt once execution has stopped."""
        if state in (*IDLE, *STOPPED):
            if task.signal == "cancel":
                self._finish(task, "cancelled", "cancelled", task.message)
            else:
                self._finish(task, "interrupted", "queued", task.message)
        elif (
            state in ("working", "blocked")
            and attempt.session is not None
            and not attempt.stop_sent
        ):
            try:
                self.agents.interrupt(attempt.session)
                self.queue.set_attempt(task, stop_sent=1)
            except Exception as error:
                self.queue.state(task, "blocked", f"Agent interruption failed: {error}")
                return
            self.queue.state(task, "blocked", "Waiting for the agent to stop.")
        else:
            self.queue.state(task, "blocked", "Waiting for confirmation that execution stopped.")

    def _finish(self, task: Task, outcome: str, next_state: str, reason: str | None) -> None:
        """Record an attempt's outcome and initiate the release of its resources."""
        self.queue.set_attempt(
            task, phase="releasing", outcome=outcome, next_state=next_state, reason=reason
        )
        self._release(self.queue.task(task.id))

    def _release(self, task: Task) -> None:
        """Retry resource release and finalize the attempt once all allocations are released."""
        reason = self.resources.release(task)
        if reason is None:
            self.queue.finish(task)
        else:
            self.queue.state(task, "blocked", reason)


def run(home: Path) -> None:
    """Acquire the singleton scheduler lock and run using the supplied state directory."""
    home.mkdir(parents=True, exist_ok=True)
    os.environ["NOETHER_HOME"] = str(home)
    settings = load_settings(home)
    lock = FileLock(str(home / "scheduler.lock"), timeout=0)
    try:
        lock.acquire()
    except Timeout:
        raise RuntimeError("A Noether scheduler is already running.") from None
    try:
        _run(home, settings)
    finally:
        lock.release()


def _run(home: Path, settings: Settings) -> None:
    """Poll the queue, reload configuration and dispatch tasks until interrupted."""
    queue = Queue(home / "queue.sqlite3")
    try:
        resources = Resources(queue, settings)
        scheduler = Scheduler(queue, resources, HerdrRuntime())
        print(f"Noether scheduler | {home}", flush=True)
        last_status = None
        last_error = None
        while True:
            try:
                resources.reload(load_settings(home))
                last_error = None
            except (OSError, ValueError) as error:
                if str(error) != last_error:
                    print(f"Configuration reload failed: {error}", flush=True)
                    last_error = str(error)
            scheduler.tick()
            status = f"{len(queue.active())} active | {len(queue.queued())} queued | {resources.sessions.used()}/{resources.settings.sessions} sessions"
            if status != last_status:
                print(status, flush=True)
                last_status = status
            time.sleep(resources.settings.poll_seconds)
    except KeyboardInterrupt:
        print("Scheduler stopped; attempts remain recorded.", flush=True)
    finally:
        queue.close()
