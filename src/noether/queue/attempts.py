"""Persistence of execution attempts and their resource allocations."""

import sqlite3
import time
from dataclasses import asdict

from noether.queue.models import Allocation, Attempt, Task
from noether.queue.utils import Json, decode_json, dumps, optional_json
from noether.states import AttemptOutcome, AttemptPhase, TaskState


class AttemptStore:
    def __init__(self, db: sqlite3.Connection) -> None:
        """Use the queue's connection so task and attempt updates share transactions."""
        self.db = db

    def create(self, task: Task, number: int) -> None:
        """Insert a new allocating attempt for the given task and attempt number."""
        self.db.execute(
            "INSERT INTO attempts(task_id, number, phase, spec, started_at) VALUES (?, ?, ?, ?, ?)",
            (task.id, number, AttemptPhase.ALLOCATING, dumps(asdict(task.spec)), time.time()),
        )

    def get(self, task: Task) -> Attempt:
        """Return the attempt record corresponding to the supplied task and number."""
        row = self.db.execute(
            "SELECT * FROM attempts WHERE task_id = ? AND number = ?", (task.id, task.number)
        ).fetchone()
        if row is None:
            raise ValueError("Task has no current attempt.")
        return Attempt(
            task.id,
            task.number,
            AttemptPhase(row["phase"]),
            optional_json(row["session"]),
            AttemptOutcome(row["outcome"]) if row["outcome"] is not None else None,
            TaskState(row["next_state"]) if row["next_state"] is not None else None,
            row["reason"],
            row["idle_since"],
            row["pings"],
            bool(row["stop_sent"]),
        )

    def history(self, identity: str) -> list[Json]:
        """Return an identified task's ordered attempt history with resource allocations."""
        attempts = []
        for row in self.db.execute(
            "SELECT * FROM attempts WHERE task_id = ? ORDER BY number", (identity,)
        ):
            attempt = dict(row)
            attempt["spec"] = decode_json(row["spec"])
            attempt["session"] = optional_json(row["session"])
            attempt["allocations"] = [
                {
                    "id": item["id"],
                    "resource": item["resource"],
                    "handle": optional_json(item["handle"]),
                    "released": bool(item["released"]),
                }
                for item in self.db.execute(
                    "SELECT * FROM allocations WHERE task_id = ? AND number = ?",
                    (identity, row["number"]),
                )
            ]
            attempts.append(attempt)
        return attempts

    def update(self, task: Task, **fields: str | int | float | None) -> None:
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
                row["id"],
                row["resource"],
                decode_json(row["definition"]),
                optional_json(row["handle"]),
            )
            for row in self.db.execute(query + " ORDER BY rowid DESC", parameters)
        ]
