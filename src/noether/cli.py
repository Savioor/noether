"""Command line and Herdr plugin entry points."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer

from noether import experiment, herdr, scheduler
from noether.agents import launch_agent, load_config
from noether.queue import Queue, TaskSpec
from noether.resources import Resources, load_settings, noether_home
from noether.states import TaskSignal

app = typer.Typer(no_args_is_help=True, add_completion=False)
experiments = typer.Typer(no_args_is_help=True, help="Conduct a research experiment")
tasks = typer.Typer(no_args_is_help=True, help="Manage queued research tasks")
resources = typer.Typer(no_args_is_help=True, help="Inspect registered resources")
schedulers = typer.Typer(no_args_is_help=True, help="Manage the scheduler")
app.add_typer(experiments, name="experiment")
app.add_typer(tasks, name="task")
app.add_typer(resources, name="resource")
app.add_typer(schedulers, name="scheduler")


@app.callback(invoke_without_command=True)
def root(show_version: Annotated[bool, typer.Option("--version", is_eager=True)] = False) -> None:
    """Noether research experiment toolbox."""
    if show_version:
        typer.echo(version("noether-research"))
        raise typer.Exit()


def _queue() -> closing[Queue]:
    """Open the shared queue and close it when the command finishes."""
    return closing(Queue(noether_home() / "queue.sqlite3"))


def _spec(source: str) -> TaskSpec:
    """Read a JSON task specification from a file or standard input."""
    text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    return TaskSpec.parse(json.loads(text))


def _emit(value: object) -> None:
    """Print a JSON representation of a command's result."""
    typer.echo(json.dumps(value, indent=2, default=str))


@experiments.command("run")
def run_experiment(
    desc: Annotated[str, typer.Option(help="Experiment description or file path")],
    name: Annotated[str | None, typer.Option(help="Lowercase name; otherwise generated")] = None,
    priority: Annotated[int, typer.Option(help="Higher priority dispatches first")] = 0,
) -> None:
    """Enqueue an experiment and start the scheduler."""
    with _queue() as queue:
        experiment_name = experiment.run(Path.cwd().resolve(), name, desc, queue, priority=priority)
        herdr.ensure_scheduler(noether_home())
        typer.echo(experiment_name)


@experiments.command("get")
def get_experiment(id: str) -> None:
    """Print an experiment's status and its tasks as JSON."""
    with _queue() as queue:
        record = queue.experiment(id, Path.cwd().resolve())
        _emit(
            {
                **asdict(record),
                "state": queue.experiment_state(record.id),
                "tasks": [asdict(task) for task in queue.tasks(record.id)],
            }
        )


@tasks.command("add")
def add_task(
    experiment: Annotated[str, typer.Option()],
    spec: Annotated[str, typer.Option(help="JSON file, or - for stdin")],
) -> None:
    """Add a task to an experiment and print its identity."""
    with _queue() as queue:
        identity = queue.experiment(experiment, Path.cwd().resolve()).id
        typer.echo(queue.add(identity, _spec(spec)).id)


@tasks.command("list")
def list_tasks(experiment: Annotated[str | None, typer.Option()] = None) -> None:
    """List tasks with their experiment names, optionally filtered by experiment."""
    with _queue() as queue:
        experiment_filter = (
            queue.experiment(experiment, Path.cwd().resolve()).id if experiment else None
        )
        summaries = []
        for task in queue.tasks(experiment_filter):
            record = queue.experiment(task.experiment_id)
            summaries.append(
                {**asdict(task), "experiment_name": record.name, "project": str(record.project)}
            )
        _emit(summaries)


@tasks.command("get")
def get_task(id: str) -> None:
    """Print a task and its execution attempt history."""
    with _queue() as queue:
        _emit({**asdict(queue.task(id)), "attempts": queue.history(id)})


@tasks.command("update")
def update_task(id: str, spec: Annotated[str, typer.Option(help="Replacement JSON spec")]) -> None:
    """Replace the specification of a queued task."""
    with _queue() as queue:
        queue.update(id, _spec(spec))


@tasks.command("retry")
def retry_task(id: str) -> None:
    """Return a failed task to the queue for another attempt."""
    with _queue() as queue:
        queue.retry(id)


@tasks.command("cancel")
def cancel_task(id: str) -> None:
    """Request cancellation of a task."""
    with _queue() as queue:
        queue.cancel(id)


@tasks.command("complete")
@tasks.command("fail")
@tasks.command("block")
@tasks.command("resume")
def signal_task(
    ctx: typer.Context,
    id: str,
    attempt: Annotated[int, typer.Option()],
    message: Annotated[str | None, typer.Option()] = None,
) -> None:
    """Send the selected outcome or status signal to a task's active attempt."""
    assert ctx.info_name is not None
    with _queue() as queue:
        queue.signal(id, attempt, TaskSignal(ctx.info_name), message)


@resources.command("list")
def list_resources() -> None:
    """Print registered resources and their availability."""
    with _queue() as queue:
        _emit(Resources(queue, load_settings(noether_home())).list())


@schedulers.command("run")
def run_scheduler() -> None:
    """Run the scheduler in the foreground."""
    scheduler.run(noether_home())


@app.command("_agent", hidden=True)
def agent_hook() -> None:
    """Launch the configured agent in the current Herdr pane."""
    launch_agent(Path.cwd().resolve())


@app.command("_experiments", hidden=True)
def experiments_hook() -> None:
    """Open the experiments workspace for the current Herdr action."""
    project = herdr.action_project()
    load_config(project)
    herdr.workspace(project)


@app.command("_scheduler_startup", hidden=True)
def scheduler_startup_hook() -> None:
    """Restart the singleton scheduler when an existing queue is present."""
    home = noether_home()
    if (home / "queue.sqlite3").exists():
        herdr.ensure_scheduler(home)


def main(argv: list[str] | None = None) -> int:
    """Execute the CLI arguments and return the process exit status."""
    try:
        app(args=argv, prog_name="noether")
    except SystemExit as error:
        return int(error.code or 0)
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as error:
        print(f"noether: {error}", file=sys.stderr)
        return 1
    return 0
