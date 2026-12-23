"""Transactional experiment and task queue operations."""

import sqlite3
import time
from contextlib import AbstractContextManager
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from noether.queue.attempts import AttemptStore
from noether.queue.graph import validate_dependencies, waiting_reason
from noether.queue.models import Experiment, Task, TaskSpec, derive_experiment_state
from noether.queue.rows import experiment_from_row, task_from_row
from noether.queue.schema import SCHEMA
from noether.queue.utils import Json, dumps, transaction
from noether.states import (
    ACTIVE,
    AttemptOutcome,
    AttemptPhase,
    ExperimentState,
    TaskSignal,
    TaskState,
)


class Queue:
    def __init__(self, path: Path) -> None:
        """Open or create the queue database and initialize its transactional schema."""
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)
        self.attempts = AttemptStore(self.db)
        # Keep existing direct attempt access available to queue clients.
        self.attempt = self.attempts.get
        self.set_attempt = self.attempts.update
        self.allocate_intent = self.attempts.allocate_intent
        self.handle = self.attempts.handle
        self.released = self.attempts.released
        self.allocations = self.attempts.allocations

    def close(self) -> None:
        """Close the queue's SQLite connection."""
        self.db.close()

    def transaction(self) -> AbstractContextManager[None]:
        """Return a transaction on the shared queue database."""
        return transaction(self.db)

    def experiment(self, identity: str, project: Path | None = None) -> Experiment:
        """Look up an experiment by ID or by name within the supplied project."""
        row = self.db.execute("SELECT * FROM experiments WHERE id = ?", (identity,)).fetchone()
        if row is None and project is not None:
            row = self.db.execute(
                "SELECT * FROM experiments WHERE project = ? AND name = ?",
                (str(project.resolve()), identity),
            ).fetchone()
        if row is None:
            raise ValueError(f"Unknown experiment: {identity}")
        return experiment_from_row(row)

    def register(
        self, project: Path, name: str, description: str, priority: int, spec: TaskSpec
    ) -> tuple[Experiment, Task]:
        """Atomically register an experiment and its initial task, returning both records."""
        identifier = uuid4().hex
        with self.transaction():
            self.db.execute(
                "INSERT INTO experiments VALUES (?, ?, ?, ?, ?, NULL)",
                (identifier, str(project.resolve()), name, description, priority),
            )
            task = self._insert_task(identifier, spec)
        return self.experiment(identifier), task

    def task(self, identity: str) -> Task:
        """Return the task identified by its stable ID."""
        row = self.db.execute("SELECT * FROM tasks WHERE id = ?", (identity,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown task: {identity}")
        return task_from_row(row)

    def tasks(self, experiment_id: str | None = None) -> list[Task]:
        """Return tasks in queue order, optionally filtered by experiment ID."""
        query = "SELECT * FROM tasks WHERE (? IS NULL OR experiment_id = ?) ORDER BY sequence"
        return [
            task_from_row(row) for row in self.db.execute(query, (experiment_id, experiment_id))
        ]

    def queued(self) -> list[Task]:
        """Return queued tasks in descending experiment priority and arrival order."""
        return [
            task_from_row(row)
            for row in self.db.execute(
                "SELECT t.* FROM tasks t JOIN experiments e ON t.experiment_id = e.id "
                "WHERE t.state = ? ORDER BY e.priority DESC, t.sequence",
                (TaskState.QUEUED,),
            )
        ]

    def active(self) -> list[Task]:
        """Return tasks that are dispatching, running or blocked."""
        return [
            task_from_row(row)
            for row in self.db.execute(
                "SELECT * FROM tasks WHERE state IN (?,?,?) ORDER BY sequence", ACTIVE
            )
        ]

    def _insert_task(self, experiment_id: str, spec: TaskSpec) -> Task:
        """Validate and insert a task inside a transaction, returning its record."""
        spec = TaskSpec.parse(asdict(spec))
        identity = uuid4().hex
        validate_dependencies(experiment_id, identity, spec, self.task)
        self.db.execute(
            "INSERT INTO tasks(id, experiment_id, spec) VALUES (?, ?, ?)",
            (identity, experiment_id, dumps(asdict(spec))),
        )
        return self.task(identity)

    def add(self, experiment_id: str, spec: TaskSpec) -> Task:
        """Add a validated task to an existing experiment and return it."""
        with self.transaction():
            self.experiment(experiment_id)
            return self._insert_task(experiment_id, spec)

    def update(self, identity: str, spec: TaskSpec) -> None:
        """Replace the specification of a queued task after validating its dependencies."""
        spec = TaskSpec.parse(asdict(spec))
        with self.transaction():
            task = self.task(identity)
            if task.state != TaskState.QUEUED:
                raise ValueError("Only queued tasks can be updated.")
            validate_dependencies(task.experiment_id, task.id, spec, self.task)
            self.db.execute(
                "UPDATE tasks SET spec = ?, reason = NULL WHERE id = ?",
                (dumps(asdict(spec)), identity),
            )

    def waiting(self, task: Task) -> str | None:
        """Return the task's dependency or experiment blocker, if any."""
        return waiting_reason(task, self.active(), self.task)

    def state(self, task: Task, state: TaskState, reason: str | None = None) -> None:
        """Update a task state and waiting reason if its observed attempt and state match."""
        if task.state == state and task.reason == reason:
            return
        self.db.execute(
            "UPDATE tasks SET state = ?, reason = ? WHERE id = ? AND number = ? AND state = ?",
            (state, reason, task.id, task.number, task.state),
        )

    def begin(self, task: Task) -> Task | None:
        """Claim an eligible task, create its next attempt and return the updated task."""
        with self.transaction():
            current = self.task(task.id)
            if current != task or current.state != TaskState.QUEUED or self.waiting(current):
                return None
            number = current.number + 1
            self.db.execute(
                "UPDATE tasks SET state = ?, number = ?, reason = NULL, signal = NULL, message = NULL WHERE id = ?",
                (TaskState.DISPATCHING, number, current.id),
            )
            self.attempts.create(current, number)
            return self.task(current.id)

    def history(self, identity: str) -> list[Json]:
        """Return the attempt history of a known task, including resource allocations."""
        self.task(identity)
        return self.attempts.history(identity)

    def session(self, task: Task, session: Json) -> None:
        """Persist a session on both an experiment and its current task attempt."""
        with self.transaction():
            self.db.execute(
                "UPDATE experiments SET session = ? WHERE id = ?",
                (dumps(session), task.experiment_id),
            )
            self.attempts.update(task, session=dumps(session))

    def signal(
        self, identity: str, number: int, signal: TaskSignal | str, message: str | None = None
    ) -> None:
        """Validate and record a signal for the specified active task attempt."""
        if signal not in (
            TaskSignal.COMPLETE,
            TaskSignal.FAIL,
            TaskSignal.BLOCK,
            TaskSignal.RESUME,
        ):
            raise ValueError("Unknown task signal.")
        signal = TaskSignal(signal)
        with self.transaction():
            task = self.task(identity)
            if task.number != number or task.state not in ACTIVE:
                raise ValueError("Signal does not belong to the active attempt.")
            phase = self.attempts.get(task).phase
            if (
                task.signal in (TaskSignal.CANCEL, TaskSignal.INTERRUPT)
                or phase == AttemptPhase.RELEASING
            ):
                raise ValueError("Attempt is stopping.")
            if signal != TaskSignal.RESUME and phase not in (
                AttemptPhase.PROMPTING,
                AttemptPhase.RUNNING,
            ):
                raise ValueError("Task has not been submitted to its agent.")
            if task.signal in (TaskSignal.COMPLETE, TaskSignal.FAIL) and signal != task.signal:
                raise ValueError("Attempt already has an outcome signal.")
            if signal == TaskSignal.RESUME:
                if task.state != TaskState.BLOCKED and task.signal != TaskSignal.BLOCK:
                    raise ValueError("Only a blocked task can be resumed.")
                self.db.execute(
                    "UPDATE tasks SET signal = NULL, message = NULL, state = ?, reason = NULL WHERE id = ?",
                    (TaskState.RUNNING, identity),
                )
                self.attempts.update(task, idle_since=None, pings=0)
            else:
                self.db.execute(
                    "UPDATE tasks SET signal = ?, message = ? WHERE id = ?",
                    (signal, message, identity),
                )

    def clear_signal(self, task: Task) -> bool:
        """Clear the observed signal if it still matches, returning whether it changed."""
        changed = self.db.execute(
            "UPDATE tasks SET signal = NULL, message = NULL WHERE id = ? AND number = ? AND signal IS ?",
            (task.id, task.number, task.signal),
        )
        return changed.rowcount == 1

    def cancel(self, identity: str) -> None:
        """Cancel a queued or failed task, or signal an active attempt to stop."""
        with self.transaction():
            task = self.task(identity)
            if task.state in (TaskState.QUEUED, TaskState.FAILED):
                self.state(task, TaskState.CANCELLED, "Cancelled by researcher.")
            elif task.state in ACTIVE:
                self.db.execute(
                    "UPDATE tasks SET signal = ?, message = 'Cancelled by researcher.' WHERE id = ?",
                    (TaskSignal.CANCEL, identity),
                )
            else:
                raise ValueError("Only queued, active or failed tasks can be cancelled.")

    def retry(self, identity: str) -> None:
        """Requeue a failed or cancelled task at the end of its priority group."""
        with self.transaction():
            task = self.task(identity)
            if task.state not in (TaskState.FAILED, TaskState.CANCELLED):
                raise ValueError("Only failed or cancelled tasks can be retried.")
            self.db.execute(
                "UPDATE tasks SET state = ?, reason = NULL, signal = NULL, message = NULL, "
                "sequence = (SELECT MAX(sequence) + 1 FROM tasks) WHERE id = ?",
                (TaskState.QUEUED, identity),
            )

    def interrupt(self, task: Task, reason: str) -> None:
        """Record a resource or execution interruption unless cancellation is already pending."""
        self.db.execute(
            "UPDATE tasks SET signal = ?, message = ? WHERE id = ? AND number = ? AND signal IS NOT ?",
            (TaskSignal.INTERRUPT, reason, task.id, task.number, TaskSignal.CANCEL),
        )

    def finish(self, task: Task) -> None:
        """Finalize an attempt after release and transition its task to the recorded outcome."""
        with self.transaction():
            current = self.task(task.id)
            attempt = self.attempts.get(current)
            if self.attempts.allocations(current) or attempt.next_state is None:
                raise RuntimeError(
                    "Cannot finish an attempt with active allocations or no outcome."
                )
            state = (
                TaskState.CANCELLED if current.signal == TaskSignal.CANCEL else attempt.next_state
            )
            outcome = AttemptOutcome.CANCELLED if state == TaskState.CANCELLED else attempt.outcome
            self.attempts.update(
                current,
                phase=AttemptPhase.FINISHED,
                outcome=outcome,
                next_state=state,
                finished_at=time.time(),
            )
            self.db.execute(
                "UPDATE tasks SET state = ?, reason = ?, signal = NULL, message = NULL WHERE id = ? AND number = ?",
                (state, attempt.reason, current.id, current.number),
            )
            if state == TaskState.QUEUED:
                self.db.execute(
                    "UPDATE tasks SET sequence = (SELECT MAX(sequence) + 1 FROM tasks) WHERE id = ?",
                    (current.id,),
                )

    def experiment_state(self, experiment_id: str) -> ExperimentState:
        """Derive the experiment's state from its persisted tasks."""
        return derive_experiment_state(self.tasks(experiment_id))
