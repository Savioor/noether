"""Decode persisted SQLite rows into domain records."""

import sqlite3
from pathlib import Path

from noether.queue.models import Experiment, Task, TaskSpec
from noether.queue.utils import decode_json, optional_json
from noether.states import TaskSignal, TaskState


def task_from_row(row: sqlite3.Row) -> Task:
    """Convert a database row into a typed task record."""
    return Task(
        row["id"],
        row["experiment_id"],
        TaskSpec.parse(decode_json(row["spec"])),
        TaskState(row["state"]),
        row["reason"],
        row["number"],
        TaskSignal(row["signal"]) if row["signal"] is not None else None,
        row["message"],
    )


def experiment_from_row(row: sqlite3.Row) -> Experiment:
    """Convert a database row into a typed experiment record."""
    return Experiment(
        row["id"],
        Path(row["project"]),
        row["name"],
        row["description"],
        row["priority"],
        optional_json(row["session"]),
    )
