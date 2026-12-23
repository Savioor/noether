"""Configure and invoke research agent harnesses."""

import os
import subprocess
import tomllib
from pathlib import Path

from dotenv import load_dotenv

from noether.harnesses import Harness, HarnessError, claude, codex, opencode

HARNESSES = {harness.kind: harness for harness in (opencode.Harness, claude.Harness, codex.Harness)}

SLUG_PROMPT = (
    "Generate a concise experiment name of one to three lowercase ASCII words, "
    "joined by hyphens. Return only the name, with no date, markup or explanation. "
    "Do not run tools or modify files. The following is the research description.\n\n"
)


def load_config(project: Path) -> Harness:
    """Load the project's configured harness and CLI keyword arguments."""
    config_path = project / "noether.toml"
    if not config_path.is_file():
        raise ValueError(f"Missing {config_path}. Run Noether from a configured research project.")
    with config_path.open("rb") as config_file:
        config = tomllib.load(config_file).get("agent", {})
    if not isinstance(config, dict):
        raise ValueError("noether.toml requires an [agent] table.")
    kind = config.pop("kind", None)
    if not isinstance(kind, str) or kind not in HARNESSES:
        raise ValueError(f"Set agent.kind to one of {', '.join(HARNESSES.keys())} in noether.toml.")
    agent_kwargs = config.pop("agent_kwargs", {})
    if not isinstance(agent_kwargs, dict):
        raise ValueError("agent.agent_kwargs must be a configuration table.")
    if config.keys() & agent_kwargs.keys():
        raise ValueError("Duplicate agent arguments in noether.toml.")
    kwargs = {**config, **agent_kwargs}
    model = kwargs.get("model")
    if model is not None and (not isinstance(model, str) or not model.strip()):
        raise ValueError("agent.model must be a nonempty string when specified.")
    harness = HARNESSES[kind](kwargs)
    harness.command()  # Validate arguments before starting an experiment.
    return harness


def clear_herdr_config(environment: dict[str, str]) -> dict[str, str]:
    """Return a copy of the environment without inherited Herdr session context."""
    cleaned = environment.copy()
    for key in (
        "HERDR_PANE_ID",
        "HERDR_TAB_ID",
        "HERDR_WORKSPACE_ID",
        "HERDR_SOCKET_PATH",
        "HERDR_ENV",
    ):
        cleaned.pop(key, None)
    return cleaned


def run_simple_prompt(project: Path, harness: Harness, prompt: str) -> str:
    """Run a single noninteractive prompt in the project and return its text response."""
    load_dotenv(project / ".env", override=False)
    environment = clear_herdr_config(dict(os.environ))
    command = harness.simple_command(environment)
    try:
        result = subprocess.run(
            command,
            cwd=project,
            env=environment,
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise HarnessError(f"{harness.kind} prompt could not execute.") from error
    failure = harness.get_error(result)
    if failure is not None:
        raise failure
    return harness.get_output(result)


def generate_slug(project: Path, harness: Harness, description: str) -> str:
    """Request a short experiment name from the configured harness."""
    return run_simple_prompt(project, harness, SLUG_PROMPT + description)


def launch_agent(project: Path) -> None:
    """Load project credentials inside the pane, then become the configured agent."""
    harness = load_config(project)
    load_dotenv(project / ".env", override=False)
    command = harness.command()
    os.execvpe(command[0], command, os.environ)
