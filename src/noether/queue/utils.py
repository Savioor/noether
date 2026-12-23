"""JSON encoding shared by queue persistence and domain records."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

Json = dict[str, Any]


def dumps(value: object) -> str:
    """Serialize a value as stable JSON and reject nonfinite numbers."""
    return json.dumps(value, sort_keys=True, allow_nan=False)


def decode_json(value: str) -> Json:
    """Decode a persisted JSON object."""
    return cast(Json, json.loads(value))


def optional_json(value: str | None) -> Json | None:
    """Decode a nullable JSON database field."""
    return decode_json(value) if value is not None else None


@contextmanager
def transaction(db: sqlite3.Connection) -> Iterator[None]:
    """Manage a write transaction, committing success and rolling back exceptions."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.rollback()
        raise
    else:
        db.commit()
