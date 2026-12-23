"""Durable experiment, task, attempt and allocation records."""

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

Json = dict[str, Any]
ACTIVE = ("dispatching", "running", "blocked")


@dataclass(frozen=True)
class TaskSpec:
    title: str
    prompt: str
    dependencies: list[str] = field(default_factory=list)
    resources: dict[str, Json] = field(default_factory=dict)
    outputs: list[str] = field(default_factory=list)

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
        if dumps(resources.get("sessions", {"count": 1})) != dumps({"count": 1}):
            raise ValueError("Every task requires exactly one session slot.")
        if any(Path(output).is_absolute() or ".." in Path(output).parts for output in outputs):
            raise ValueError("Task outputs must be relative to the research repository.")
        return cls(title, prompt, list(dict.fromkeys(dependencies)), resources, outputs)

    def requirements(self) -> dict[str, Json]:
        """Return declared resource requirements with the mandatory session slot."""
        return {"sessions": {"count": 1}, **self.resources}


@dataclass(frozen=True)
class Experiment:
    id: str
    project: Path
    name: str
    description: str
    priority: int
    session: Json | None


@dataclass(frozen=True)
class Task:
    id: str
    experiment_id: str
    spec: TaskSpec
    state: str
    reason: str | None
    number: int
    signal: str | None
    message: str | None


@dataclass(frozen=True)
class Attempt:
    task_id: str
    number: int
    phase: str
    session: Json | None
    outcome: str | None
    next_state: str | None
    reason: str | None
    idle_since: float | None
    pings: int
    stop_sent: bool


@dataclass(frozen=True)
class Allocation:
    id: str
    resource: str
    definition: Json
    handle: Json | None


def dumps(value: object) -> str:
    """Serialize a value as stable JSON and reject nonfinite numbers."""
    return json.dumps(value, sort_keys=True, allow_nan=False)


def _json(value: str) -> Json:
    """Decode a persisted JSON object."""
    return cast(Json, json.loads(value))


def _optional_json(value: str | None) -> Json | None:
    """Decode a nullable JSON database field."""
    return _json(value) if value is not None else None


def _task(row: sqlite3.Row) -> Task:
    """Convert a database row into a typed task record."""
    return Task(
        row["id"],
        row["experiment_id"],
        TaskSpec.parse(_json(row["spec"])),
        row["state"],
        row["reason"],
        row["number"],
        row["signal"],
        row["message"],
    )


def _experiment(row: sqlite3.Row) -> Experiment:
    """Convert a database row into a typed experiment record."""
    return Experiment(
        row["id"],
        Path(row["project"]),
        row["name"],
        row["description"],
        row["priority"],
        _optional_json(row["session"]),
    )


SCHEMA = """
CREATE TABLE IF NOT EXISTS experiments (
    id TEXT PRIMARY KEY, project TEXT NOT NULL, name TEXT NOT NULL, description TEXT NOT NULL,
    priority INTEGER NOT NULL, session TEXT, UNIQUE(project, name)
);
CREATE TABLE IF NOT EXISTS tasks (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
    experiment_id TEXT NOT NULL REFERENCES experiments(id), spec TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued', reason TEXT, number INTEGER NOT NULL DEFAULT 0,
    signal TEXT, message TEXT
);
CREATE TABLE IF NOT EXISTS attempts (
    task_id TEXT NOT NULL REFERENCES tasks(id), number INTEGER NOT NULL,
    phase TEXT NOT NULL, spec TEXT NOT NULL, session TEXT, outcome TEXT, next_state TEXT, reason TEXT,
    idle_since REAL, pings INTEGER NOT NULL DEFAULT 0, stop_sent INTEGER NOT NULL DEFAULT 0,
    started_at REAL NOT NULL, finished_at REAL,
    PRIMARY KEY(task_id, number)
);
CREATE TABLE IF NOT EXISTS allocations (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL, number INTEGER NOT NULL, resource TEXT NOT NULL,
    definition TEXT NOT NULL, handle TEXT, released INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(task_id, number) REFERENCES attempts(task_id, number)
);
"""


class Queue:
    def __init__(self, path: Path) -> None:
        """Open or create the queue database and initialize its transactional schema."""
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        """Close the queue's SQLite connection."""
        self.db.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Manage a write transaction, committing success and rolling back exceptions."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.rollback()
            raise
        else:
            self.db.commit()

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
        return _experiment(row)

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
        return _task(row)

    def tasks(self, experiment_id: str | None = None) -> list[Task]:
        """Return tasks in queue order, optionally filtered by experiment ID."""
        query = "SELECT * FROM tasks WHERE (? IS NULL OR experiment_id = ?) ORDER BY sequence"
        return [_task(row) for row in self.db.execute(query, (experiment_id, experiment_id))]

    def queued(self) -> list[Task]:
        """Return queued tasks in descending experiment priority and arrival order."""
        return [
            _task(row)
            for row in self.db.execute(
                "SELECT t.* FROM tasks t JOIN experiments e ON t.experiment_id = e.id "
                "WHERE t.state = 'queued' ORDER BY e.priority DESC, t.sequence"
            )
        ]

    def active(self) -> list[Task]:
        """Return tasks that are dispatching, running or blocked."""
        return [
            _task(row)
            for row in self.db.execute(
                "SELECT * FROM tasks WHERE state IN ('dispatching','running','blocked') ORDER BY sequence"
            )
        ]

    def _dependencies(self, experiment_id: str, task_id: str, spec: TaskSpec) -> None:
        """Validate that task dependencies stay within the experiment and are acyclic."""
        remaining = list(spec.dependencies)
        seen: set[str] = set()
        while remaining:
            dependency = remaining.pop()
            if dependency == task_id:
                raise ValueError("Task dependencies must be acyclic.")
            if dependency in seen:
                continue
            seen.add(dependency)
            task = self.task(dependency)
            if task.experiment_id != experiment_id:
                raise ValueError("Dependencies must belong to the same experiment.")
            remaining.extend(task.spec.dependencies)

    def _insert_task(self, experiment_id: str, spec: TaskSpec) -> Task:
        """Validate and insert a task inside a transaction, returning its record."""
        spec = TaskSpec.parse(asdict(spec))
        identity = uuid4().hex
        self._dependencies(experiment_id, identity, spec)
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
            if task.state != "queued":
                raise ValueError("Only queued tasks can be updated.")
            self._dependencies(task.experiment_id, task.id, spec)
            self.db.execute(
                "UPDATE tasks SET spec = ?, reason = NULL WHERE id = ?",
                (dumps(asdict(spec)), identity),
            )

    def waiting(self, task: Task) -> str | None:
        """Return the task's dependency or experiment blocker, if any."""
        if any(active.experiment_id == task.experiment_id for active in self.active()):
            return "Another task of this experiment is active."
        for dependency in task.spec.dependencies:
            state = self.task(dependency).state
            if state != "completed":
                return f"Dependency {dependency} is {state}."
        return None

    def state(self, task: Task, state: str, reason: str | None = None) -> None:
        """Update a task state and waiting reason if its observed attempt and state match."""
        if task.state == state and task.reason == reason:
            return
        self.db.execute(
            "UPDATE tasks SET state = ?, reason = ? WHERE id = ? AND number = ? AND state = ?",
            (state, reason, task.id, task.number, task.state),
        )

    def begin(self, task: Task) -> Task | None:
        """Claim a still-eligible task and return the newly numbered dispatch attempt's task."""
        with self.transaction():
            current = self.task(task.id)
            if current != task or current.state != "queued" or self.waiting(current):
                return None
            number = current.number + 1
            self.db.execute(
                "UPDATE tasks SET state = 'dispatching', number = ?, reason = NULL, signal = NULL, message = NULL WHERE id = ?",
                (number, current.id),
            )
            self.db.execute(
                "INSERT INTO attempts(task_id, number, phase, spec, started_at) VALUES (?, ?, 'allocating', ?, ?)",
                (current.id, number, dumps(asdict(current.spec)), time.time()),
            )
            return self.task(current.id)

    def attempt(self, task: Task) -> Attempt:
        """Return the attempt record corresponding to the supplied task and number."""
        row = self.db.execute(
            "SELECT * FROM attempts WHERE task_id = ? AND number = ?", (task.id, task.number)
        ).fetchone()
        if row is None:
            raise ValueError("Task has no current attempt.")
        return Attempt(
            task.id,
            task.number,
            row["phase"],
            _optional_json(row["session"]),
            row["outcome"],
            row["next_state"],
            row["reason"],
            row["idle_since"],
            row["pings"],
            bool(row["stop_sent"]),
        )

    def history(self, identity: str) -> list[Json]:
        """Return an identified task's ordered attempt history with resource allocations."""
        self.task(identity)
        attempts = []
        for row in self.db.execute(
            "SELECT * FROM attempts WHERE task_id = ? ORDER BY number", (identity,)
        ):
            attempt = dict(row)
            attempt["spec"] = _json(row["spec"])
            attempt["session"] = _optional_json(row["session"])
            attempt["allocations"] = [
                {
                    "id": item["id"],
                    "resource": item["resource"],
                    "handle": _optional_json(item["handle"]),
                    "released": bool(item["released"]),
                }
                for item in self.db.execute(
                    "SELECT * FROM allocations WHERE task_id = ? AND number = ?",
                    (identity, row["number"]),
                )
            ]
            attempts.append(attempt)
        return attempts

    def set_attempt(self, task: Task, **fields: str | int | float | None) -> None:
        """Update allowed fields of the supplied task's attempt."""
        allowed = {
            "phase",
            "session",
            "outcome",
            "next_state",
            "reason",
            "idle_since",
            "pings",
            "stop_sent",
            "finished_at",
        }
        if not fields or not fields.keys() <= allowed:
            raise ValueError("Invalid attempt update.")
        keys = ", ".join(f"{key} = ?" for key in fields)
        self.db.execute(
            f"UPDATE attempts SET {keys} WHERE task_id = ? AND number = ?",
            (*fields.values(), task.id, task.number),
        )

    def session(self, task: Task, session: Json) -> None:
        """Persist a session on both an experiment and its current task attempt."""
        with self.transaction():
            self.db.execute(
                "UPDATE experiments SET session = ? WHERE id = ?",
                (dumps(session), task.experiment_id),
            )
            self.set_attempt(task, session=dumps(session))

    def signal(self, identity: str, number: int, signal: str, message: str | None = None) -> None:
        """Validate and record a signal for the specified active task attempt."""
        if signal not in ("complete", "fail", "block", "resume"):
            raise ValueError("Unknown task signal.")
        with self.transaction():
            task = self.task(identity)
            if task.number != number or task.state not in ACTIVE:
                raise ValueError("Signal does not belong to the active attempt.")
            phase = self.attempt(task).phase
            if task.signal in ("cancel", "interrupt") or phase == "releasing":
                raise ValueError("Attempt is stopping.")
            if signal != "resume" and phase not in ("prompting", "running"):
                raise ValueError("Task has not been submitted to its agent.")
            if task.signal in ("complete", "fail") and signal != task.signal:
                raise ValueError("Attempt already has an outcome signal.")
            if signal == "resume":
                if task.state != "blocked" and task.signal != "block":
                    raise ValueError("Only a blocked task can be resumed.")
                self.db.execute(
                    "UPDATE tasks SET signal = NULL, message = NULL, state = 'running', reason = NULL WHERE id = ?",
                    (identity,),
                )
                self.set_attempt(task, idle_since=None, pings=0)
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
            if task.state in ("queued", "failed"):
                self.state(task, "cancelled", "Cancelled by researcher.")
            elif task.state in ACTIVE:
                self.db.execute(
                    "UPDATE tasks SET signal = 'cancel', message = 'Cancelled by researcher.' WHERE id = ?",
                    (identity,),
                )
            else:
                raise ValueError("Only queued, active or failed tasks can be cancelled.")

    def retry(self, identity: str) -> None:
        """Requeue a failed or cancelled task at the end of its priority group."""
        with self.transaction():
            task = self.task(identity)
            if task.state not in ("failed", "cancelled"):
                raise ValueError("Only failed or cancelled tasks can be retried.")
            self.db.execute(
                "UPDATE tasks SET state = 'queued', reason = NULL, signal = NULL, message = NULL, "
                "sequence = (SELECT MAX(sequence) + 1 FROM tasks) WHERE id = ?",
                (identity,),
            )

    def interrupt(self, task: Task, reason: str) -> None:
        """Record a resource or execution interruption unless cancellation is already pending."""
        self.db.execute(
            "UPDATE tasks SET signal = 'interrupt', message = ? WHERE id = ? AND number = ? AND signal IS NOT 'cancel'",
            (reason, task.id, task.number),
        )

    def allocate_intent(self, task: Task, resource: str, definition: Json) -> Allocation:
        """Record a durable reservation intent and return its allocation identity."""
        identity = f"{task.id}:{task.number}:{resource}"
        self.db.execute(
            "INSERT INTO allocations(id, task_id, number, resource, definition) VALUES (?, ?, ?, ?, ?)",
            (identity, task.id, task.number, resource, dumps(definition)),
        )
        return Allocation(identity, resource, definition, None)

    def handle(self, allocation: Allocation, handle: Json) -> None:
        """Persist the provider's returned resource allocation handle."""
        self.db.execute(
            "UPDATE allocations SET handle = ? WHERE id = ?", (dumps(handle), allocation.id)
        )

    def released(self, allocation: Allocation) -> None:
        """Mark the given allocation as released."""
        self.db.execute("UPDATE allocations SET released = 1 WHERE id = ?", (allocation.id,))

    def allocations(self, task: Task | None = None) -> list[Allocation]:
        """Return unreleased allocations in reverse reservation order, optionally for one attempt."""
        query = "SELECT * FROM allocations WHERE released = 0"
        parameters: tuple[object, ...] = ()
        if task is not None:
            query += " AND task_id = ? AND number = ?"
            parameters = (task.id, task.number)
        return [
            Allocation(
                row["id"], row["resource"], _json(row["definition"]), _optional_json(row["handle"])
            )
            for row in self.db.execute(query + " ORDER BY rowid DESC", parameters)
        ]

    def finish(self, task: Task) -> None:
        """Finalize an attempt after release and transition its task to the recorded outcome."""
        with self.transaction():
            current = self.task(task.id)
            attempt = self.attempt(current)
            if self.allocations(current) or attempt.next_state is None:
                raise RuntimeError(
                    "Cannot finish an attempt with active allocations or no outcome."
                )
            state = "cancelled" if current.signal == "cancel" else attempt.next_state
            outcome = "cancelled" if state == "cancelled" else attempt.outcome
            self.set_attempt(
                current,
                phase="finished",
                outcome=outcome,
                next_state=state,
                finished_at=time.time(),
            )
            self.db.execute(
                "UPDATE tasks SET state = ?, reason = ?, signal = NULL, message = NULL WHERE id = ? AND number = ?",
                (state, attempt.reason, current.id, current.number),
            )
            if state == "queued":
                self.db.execute(
                    "UPDATE tasks SET sequence = (SELECT MAX(sequence) + 1 FROM tasks) WHERE id = ?",
                    (current.id,),
                )

    def experiment_state(self, experiment_id: str) -> str:
        """Derive an experiment's current state from its task states."""
        states = {task.state for task in self.tasks(experiment_id)}
        if states & set(ACTIVE):
            return "running"
        if states == {"cancelled"}:
            return "cancelled"
        if states <= {"completed", "cancelled"}:
            return "completed"
        return "failed" if "failed" in states else "queued"
