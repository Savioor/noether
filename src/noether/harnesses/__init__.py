"""Common contract for configured research agent harnesses."""

import subprocess
from dataclasses import dataclass, field
from typing import ClassVar


class HarnessError(RuntimeError):
    """A harness could not execute a simple prompt or return its result."""


@dataclass(frozen=True)
class Harness:
    """Common configuration and command contract for a research agent harness.

    Agent kwargs map option names to values accepted by the harness's CLI.
    """

    kind: ClassVar[str]
    agent_kwargs: dict[str, object] = field(default_factory=dict)

    def command(self) -> list[str]:
        """Convert configured keyword arguments into the harness's CLI flags."""
        command = [self.kind]
        for key, value in self.agent_kwargs.items():
            flag = "--" + key.replace("_", "-")
            values = value if isinstance(value, list) else [value]
            for item in values:
                if item is True:
                    command.append(flag)
                elif item is False:
                    continue
                elif isinstance(item, (str, int, float)):
                    command.extend([flag, str(item)])
                else:
                    raise ValueError(f"Invalid argument for {self.kind}: {key}")
        return command

    def simple_command(self, environment: dict[str, str]) -> list[str]:
        """Build the noninteractive command and configure its environment."""
        raise NotImplementedError

    def get_error(self, result: subprocess.CompletedProcess[str]) -> HarnessError | None:
        """Return a typed failure if the subprocess exited unsuccessfully."""
        if result.returncode:
            return HarnessError(f"{self.kind} prompt failed (exit {result.returncode}).")
        return None

    def get_output(self, result: subprocess.CompletedProcess[str]) -> str:
        """Extract the response text from a successful harness invocation."""
        return result.stdout.strip()
