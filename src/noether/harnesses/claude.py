"""Claude Code command compatibility."""

from noether.harnesses import Harness as BaseHarness


class Harness(BaseHarness):
    kind = "claude"

    def simple_command(self, environment: dict[str, str]) -> list[str]:
        """Configure Claude Code for print mode with tools disabled."""
        command = self.command()
        command[1:1] = ["-p", "--output-format", "text", "--tools", ""]
        return command
