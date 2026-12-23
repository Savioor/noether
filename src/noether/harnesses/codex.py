"""Codex command compatibility."""

from noether.harnesses import Harness as BaseHarness


class Harness(BaseHarness):
    kind = "codex"

    def simple_command(self, environment: dict[str, str]) -> list[str]:
        """Configure Codex to read a prompt on stdin in read-only mode."""
        command = self.command()
        command[1:1] = ["exec", "--sandbox", "read-only", "--skip-git-repo-check"]
        command.append("-")
        return command
