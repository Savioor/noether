import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from noether.agents import (
    HARNESSES,
    clear_herdr_config,
    generate_slug,
    launch_agent,
    load_config,
    run_simple_prompt,
)
from noether.cli import main
from noether.harnesses import HarnessError, claude, codex, opencode


class AgentTest(unittest.TestCase):
    def setUp(self) -> None:
        """Create a temporary research project with a minimal agent configuration."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        (self.project / "noether.toml").write_text('[agent]\nkind = "opencode"\n', encoding="utf-8")

    def test_config_only_from_current_project(self) -> None:
        """Verify that configuration is loaded only from the supplied project directory."""
        child = self.project / "nested"
        child.mkdir()
        with self.assertRaisesRegex(ValueError, "Missing"):
            load_config(child)

    def test_harness_error_lists_registered_names(self) -> None:
        """Report registered harness names dynamically when configuration names an unknown one."""
        (self.project / "noether.toml").write_text('[agent]\nkind = "missing"\n', encoding="utf-8")
        with (
            patch.dict(HARNESSES, {"future_harness": opencode.Harness}),
            self.assertRaisesRegex(ValueError, "future_harness"),
        ):
            load_config(self.project)

    def test_configured_harness_commands(self) -> None:
        """Verify that each configured harness produces its expected interactive command."""
        self.assertEqual(
            claude.Harness({"model": "haiku"}).command(), ["claude", "--model", "haiku"]
        )
        self.assertEqual(codex.Harness().command(), ["codex"])

    def test_arbitrary_harness_arguments(self) -> None:
        """Load scalar, repeated and boolean flags through a harness's configuration."""
        (self.project / "noether.toml").write_text(
            '[agent]\nkind = "claude"\nmodel = "haiku"\n'
            '[agent.agent_kwargs]\nverbose = true\nextra_dir = ["a", "b"]\n'
            "debug = false\nmax_turns = 3\n",
            encoding="utf-8",
        )
        harness = load_config(self.project)
        self.assertEqual(
            harness.command(),
            [
                "claude",
                "--model",
                "haiku",
                "--verbose",
                "--extra-dir",
                "a",
                "--extra-dir",
                "b",
                "--max-turns",
                "3",
            ],
        )
        self.assertEqual(
            harness.simple_command({})[1:6], ["-p", "--output-format", "text", "--tools", ""]
        )
        self.assertEqual(
            codex.Harness().simple_command({}),
            ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check", "-"],
        )

    def test_simple_prompt_errors_are_typed(self) -> None:
        """Expose process failures and OpenCode event errors through HarnessError."""
        for result in (
            subprocess.CompletedProcess([], 1, "", "failed"),
            subprocess.CompletedProcess([], 0, '{"type":"error"}', ""),
            subprocess.CompletedProcess([], 0, "invalid JSON", ""),
        ):
            with (
                patch("noether.agents.subprocess.run", return_value=result),
                self.assertRaises(HarnessError),
            ):
                run_simple_prompt(self.project, opencode.Harness(), "Prompt")

    def test_simple_prompt_returns_plain_text(self) -> None:
        """Verify that Claude and Codex return text through the generic prompt utility."""
        for harness in (claude.Harness(), codex.Harness()):
            with patch(
                "noether.agents.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, "  response\n", ""),
            ) as call:
                self.assertEqual(run_simple_prompt(self.project, harness, "Prompt"), "response")
                self.assertEqual(call.call_args.kwargs["input"], "Prompt")

    def test_typer_cli_version_and_help(self) -> None:
        """Exercise the public version and nested command help through the CLI."""
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--version"]), 0)
            self.assertEqual(main(["task", "--help"]), 0)
        self.assertIn("0.0.2", output.getvalue())
        for command in ("add", "complete", "retry", "cancel"):
            self.assertIn(command, output.getvalue())

    def test_clear_herdr_config(self) -> None:
        """Remove inherited Herdr context without modifying the original environment."""
        original = {"HERDR_PANE_ID": "pane", "HERDR_SOCKET_PATH": "socket", "PATH": "/bin"}
        self.assertEqual(clear_herdr_config(original), {"PATH": "/bin"})
        self.assertEqual(original["HERDR_PANE_ID"], "pane")

    def test_opencode_naming_uses_structured_text(self) -> None:
        """Verify that OpenCode's text events yield a slug and the expected command."""
        events = "\n".join(
            [
                json.dumps({"type": "step_start"}),
                json.dumps({"type": "text", "part": {"text": "mnist-momentum"}}),
            ]
        )
        with patch(
            "noether.agents.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, events, ""),
        ) as call:
            name = generate_slug(
                self.project, opencode.Harness({"model": "openrouter/test"}), "Compare momentum"
            )
        self.assertEqual(name, "mnist-momentum")
        self.assertEqual(
            call.call_args.args[0],
            ["opencode", "run", "--format", "json", "--model", "openrouter/test"],
        )
        self.assertIn("Compare momentum", call.call_args.kwargs["input"])
        self.assertEqual(call.call_args.kwargs["env"]["OPENCODE_PERMISSION"], '{"*":"deny"}')

    def test_agent_loads_local_dotenv(self) -> None:
        """Verify that launching an agent includes project-local environment values."""
        (self.project / ".env").write_text("NOETHER_TEST_VALUE=fixture\n", encoding="utf-8")
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("noether.agents.os.execvpe") as execute,
        ):
            launch_agent(self.project)
            self.assertEqual(execute.call_args.args[2]["NOETHER_TEST_VALUE"], "fixture")
