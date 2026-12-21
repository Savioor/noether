"""Command line and Herdr plugin entry points."""

import argparse
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

from noether import experiment, herdr
from noether.agents import launch_agent, load_config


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

        parser = argparse.ArgumentParser(prog="noether")
        parser.add_argument("--version", action="version", version=version("noether-research"))
        commands = parser.add_subparsers(dest="command", required=True)
        experiment_parser = commands.add_parser("experiment", help="Conduct a research experiment")
        experiment_commands = experiment_parser.add_subparsers(dest="operation", required=True)
        run_parser = experiment_commands.add_parser("run", help="Start an experiment in Herdr")
        run_parser.add_argument("--name", help="Lowercase experiment name; otherwise generated")
        run_parser.add_argument("--desc", required=True, help="Experiment description or file path")
        options = parser.parse_args(args)
        print(experiment.run(project, options.name, options.desc))
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"noether: {error}", file=sys.stderr)
        return 1
    return 0
