"""Native agent configuration and short naming requests."""

import json
import os
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class AgentConfig:
    kind: str
    model: str | None = None

    def command(self) -> list[str]:
        args = [self.kind]
        if self.model:
            args.extend(["--model", self.model])
        return args


def load_config(project: Path) -> AgentConfig:
    config_path = project / "noether.toml"
    if not config_path.is_file():
        raise ValueError(f"Missing {config_path}. Run Noether from a configured research project.")
    with config_path.open("rb") as config_file:
        config = tomllib.load(config_file).get("agent", {})
    if not isinstance(config, dict):
        raise ValueError("noether.toml requires an [agent] table.")
    kind = config.get("kind")
    model = config.get("model")
    if kind not in ("opencode", "claude", "codex"):
        raise ValueError("Set agent.kind to opencode, claude or codex in noether.toml.")
    if model is not None and (not isinstance(model, str) or not model.strip()):
        raise ValueError("agent.model must be a nonempty string when specified.")
    return AgentConfig(kind=kind, model=model)


def generate_slug(project: Path, config: AgentConfig, description: str) -> str:
    prompt = (
        "Generate a concise experiment name of one to three lowercase ASCII words, "
        "joined by hyphens. Return only the name, with no date, markup or explanation. "
        "Do not run tools or modify files. The following is the research description.\n\n"
        f"{description}"
    )
    load_dotenv(project / ".env", override=False)
    command = config.command()
    environment = os.environ.copy()
    for key in (
        "HERDR_PANE_ID",
        "HERDR_TAB_ID",
        "HERDR_WORKSPACE_ID",
        "HERDR_SOCKET_PATH",
        "HERDR_ENV",
    ):
        environment.pop(key, None)
    if config.kind == "opencode":
        command[1:1] = ["run", "--format", "json"]
        environment["OPENCODE_PERMISSION"] = '{"*":"deny"}'
        environment["OPENCODE_PURE"] = "true"
    elif config.kind == "claude":
        command[1:1] = ["-p", "--output-format", "text", "--tools", ""]
    else:
        command[1:1] = ["exec", "--sandbox", "read-only", "--skip-git-repo-check"]
        command.append("-")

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
    if result.returncode:
        raise RuntimeError(f"{config.kind} naming request failed (exit {result.returncode}).")
    if config.kind == "opencode":
        parts: list[str] = []
        for line in result.stdout.splitlines():
            event = json.loads(line)
            if event.get("type") == "error":
                raise RuntimeError("OpenCode reported an error during the naming request.")
            if event.get("type") == "text":
                parts.append(event["part"]["text"])
        return "".join(parts).strip()
    return result.stdout.strip()


def launch_agent(project: Path) -> None:
    """Load project credentials inside the pane, then become the configured agent."""
    config = load_config(project)
    load_dotenv(project / ".env", override=False)
    command = config.command()
    os.execvpe(command[0], command, os.environ)
