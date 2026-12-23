"""String-valued lifecycle enums shared by Noether's domain and adapters."""

from enum import StrEnum


class TaskState(StrEnum):
    """Durable lifecycle states of a task."""

    QUEUED = "queued"
    DISPATCHING = "dispatching"
    RUNNING = "running"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE = (TaskState.DISPATCHING, TaskState.RUNNING, TaskState.BLOCKED)


class ExperimentState(StrEnum):
    """Experiment status derived from its tasks."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskSignal(StrEnum):
    """Attempt-scoped requests from agents, researchers or the scheduler."""

    COMPLETE = "complete"
    FAIL = "fail"
    BLOCK = "block"
    RESUME = "resume"
    CANCEL = "cancel"
    INTERRUPT = "interrupt"


class AttemptPhase(StrEnum):
    """Recovery stages of an individual execution attempt."""

    ALLOCATING = "allocating"
    STARTING = "starting"
    PROMPTING = "prompting"
    RUNNING = "running"
    RELEASING = "releasing"
    FINISHED = "finished"


class AttemptOutcome(StrEnum):
    """Recorded result of a task attempt."""

    UNAVAILABLE = "unavailable"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class AgentState(StrEnum):
    """Observed research agent execution or session state."""

    IDLE = "idle"
    DONE = "done"
    WORKING = "working"
    BLOCKED = "blocked"
    SHELL = "shell"
    GONE = "gone"
    UNKNOWN = "unknown"


class Health(StrEnum):
    """Health of an existing resource allocation."""

    HEALTHY = "healthy"
    LOST = "lost"
    UNKNOWN = "unknown"


class LaunchStatus(StrEnum):
    """Launch state recorded in an experiment's metadata."""

    QUEUED = "queued"
    PROMPTED = "prompted"
    FAILED = "failed"
