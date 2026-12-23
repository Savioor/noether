"""OpenCode command and JSON event compatibility."""

import json
import subprocess
from typing import Any

from noether.harnesses import Harness as BaseHarness
from noether.harnesses import HarnessError


def _events(result: subprocess.CompletedProcess[str]) -> list[dict[str, Any]]:
    """Decode OpenCode's newline-delimited JSON events."""
    events: list[dict[str, Any]] = []
    try:
        for line in result.stdout.splitlines():
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("Expected a JSON object.")
            events.append(event)
    except ValueError as error:
        raise HarnessError("OpenCode returned invalid JSON events.") from error
    return events


class Harness(BaseHarness):
    kind = "opencode"

    def simple_command(self, environment: dict[str, str]) -> list[str]:
        """Configure OpenCode for a tool-free, noninteractive JSON response."""
        command = self.command()
        command[1:1] = ["run", "--format", "json"]
        environment["OPENCODE_PERMISSION"] = '{"*":"deny"}'
        environment["OPENCODE_PURE"] = "true"
        return command

    def get_error(self, result: subprocess.CompletedProcess[str]) -> HarnessError | None:
        """Recognize process failures and OpenCode error events."""
        error = super().get_error(result)
        if error:
            return error
        if any(event.get("type") == "error" for event in _events(result)):
            return HarnessError("OpenCode reported an error during the prompt.")
        return None

    def get_output(self, result: subprocess.CompletedProcess[str]) -> str:
        """Join the text parts from OpenCode's JSON event stream."""
        try:
            return "".join(
                event["part"]["text"] for event in _events(result) if event.get("type") == "text"
            ).strip()
        except (KeyError, TypeError) as error:
            raise HarnessError("OpenCode returned an invalid text event.") from error
