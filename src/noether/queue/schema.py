"""SQLite schema for Noether task and resource persistence."""

from noether.states import TaskState

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS experiments (
    id TEXT PRIMARY KEY, project TEXT NOT NULL, name TEXT NOT NULL, description TEXT NOT NULL,
    priority INTEGER NOT NULL, session TEXT, UNIQUE(project, name)
);
CREATE TABLE IF NOT EXISTS tasks (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
    experiment_id TEXT NOT NULL REFERENCES experiments(id), spec TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT '{TaskState.QUEUED}', reason TEXT, number INTEGER NOT NULL DEFAULT 0,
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
