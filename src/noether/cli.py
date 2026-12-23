"""Command line and Herdr plugin entry points."""

import argparse
import json
import sqlite3
import subprocess
import sys
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path

from noether import experiment, herdr, scheduler
from noether.agents import launch_agent, load_config
from noether.queue import Queue, TaskSpec
from noether.resources import Resources, load_settings, noether_home


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="noether")
    root.add_argument("--version", action="version", version=version("noether-research"))
    commands = root.add_subparsers(dest="command", required=True)
    experiments = commands.add_parser(
        "experiment", help="Conduct a research experiment"
    ).add_subparsers(dest="operation", required=True)
    run = experiments.add_parser("run", help="Enqueue a research experiment")
    run.add_argument("--name", help="Lowercase experiment name; otherwise generated")
    run.add_argument("--desc", required=True, help="Experiment description or file path")
    run.add_argument("--priority", type=int, default=0, help="Higher priority dispatches first")
    experiments.add_parser("get", help="Show experiment status").add_argument("id")

    tasks = commands.add_parser("task", help="Manage queued research tasks").add_subparsers(
        dest="operation", required=True
    )
    add = tasks.add_parser("add")
    add.add_argument("--experiment", required=True)
    add.add_argument("--spec", required=True, help="JSON file, or - for stdin")
    tasks.add_parser("list").add_argument("--experiment")
    update = tasks.add_parser("update")
    update.add_argument("id")
    update.add_argument("--spec", required=True, help="Replacement JSON specification")
    for operation in ("get", "retry", "cancel"):
        tasks.add_parser(operation).add_argument("id")
    for operation in ("complete", "fail", "block", "resume"):
        signal = tasks.add_parser(operation)
        signal.add_argument("id")
        signal.add_argument("--attempt", type=int, required=True)
        signal.add_argument("--message")
    commands.add_parser("resource").add_subparsers(dest="operation", required=True).add_parser(
        "list"
    )
    commands.add_parser("scheduler").add_subparsers(dest="operation", required=True).add_parser(
        "run"
    )
    return root


def _spec(source: str) -> TaskSpec:
    text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    return TaskSpec.parse(json.loads(text))


def _emit(value: object) -> None:
    print(json.dumps(value, indent=2, default=str))


def _tasks(queue: Queue, options: argparse.Namespace, project: Path) -> None:
    operation = options.operation
    match operation:
        case "add":
            identity = queue.experiment(options.experiment, project).id
            print(queue.add(identity, _spec(options.spec)).id)
        case "list":
            experiment_filter = (
                queue.experiment(options.experiment, project).id if options.experiment else None
            )
            summaries = []
            for task in queue.tasks(experiment_filter):
                record = queue.experiment(task.experiment_id)
                summaries.append(
                    {**asdict(task), "experiment_name": record.name, "project": str(record.project)}
                )
            _emit(summaries)
        case "get":
            _emit({**asdict(queue.task(options.id)), "attempts": queue.history(options.id)})
        case "update":
            queue.update(options.id, _spec(options.spec))
        case "retry":
            queue.retry(options.id)
        case "cancel":
            queue.cancel(options.id)
        case _:
            queue.signal(options.id, options.attempt, operation, options.message)


def _command(options: argparse.Namespace, project: Path, home: Path) -> None:
    if options.command == "scheduler":
        scheduler.run(home)
        return
    queue = Queue(home / "queue.sqlite3")
    try:
        if options.command == "task":
            _tasks(queue, options, project)
        elif options.command == "resource":
            _emit(Resources(queue, load_settings(home)).list())
        elif options.operation == "get":
            record = queue.experiment(options.id, project)
            _emit(
                {
                    **asdict(record),
                    "state": queue.experiment_state(record.id),
                    "tasks": [asdict(task) for task in queue.tasks(record.id)],
                }
            )
        else:
            name = experiment.run(
                project, options.name, options.desc, queue, priority=options.priority
            )
            herdr.ensure_scheduler(home)
            print(name)
    finally:
        queue.close()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    project = Path.cwd().resolve()
    try:
        if args == ["_agent"]:
            launch_agent(project)
            return 0
        if args == ["_experiments"]:
            project = herdr.action_project()
            load_config(project)
            herdr.workspace(project)
            return 0
        home = noether_home()
        if args == ["_scheduler_startup"]:
            if (home / "queue.sqlite3").exists():
                herdr.ensure_scheduler(home)
            return 0
        _command(parser().parse_args(args), project, home)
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
