"""Dependency validation and eligibility checks for queued tasks."""

from collections.abc import Callable

from noether.queue.models import Task, TaskSpec
from noether.states import TaskState


def validate_dependencies(
    experiment_id: str, task_id: str, spec: TaskSpec, task_lookup: Callable[[str], Task]
) -> None:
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
        task = task_lookup(dependency)
        if task.experiment_id != experiment_id:
            raise ValueError("Dependencies must belong to the same experiment.")
        remaining.extend(task.spec.dependencies)


def waiting_reason(
    task: Task, active_tasks: list[Task], task_lookup: Callable[[str], Task]
) -> str | None:
    """Return the task's dependency or experiment blocker, if any."""
    if any(active.experiment_id == task.experiment_id for active in active_tasks):
        return "Another task of this experiment is active."
    for dependency in task.spec.dependencies:
        state = task_lookup(dependency).state
        if state != TaskState.COMPLETED:
            return f"Dependency {dependency} is {state}."
    return None
