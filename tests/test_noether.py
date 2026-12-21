import json
import os
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from noether import experiment, herdr
from noether.agents import AgentConfig, generate_slug, launch_agent, load_config


class ExperimentTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        (self.project / "noether.toml").write_text('[agent]\nkind = "opencode"\n', encoding="utf-8")

    def test_config_only_from_current_project(self) -> None:
        child = self.project / "nested"
        child.mkdir()
        with self.assertRaisesRegex(ValueError, "Missing"):
            load_config(child)

    def test_configured_harness_commands(self) -> None:
        self.assertEqual(AgentConfig("claude", "haiku").command(), ["claude", "--model", "haiku"])
        self.assertEqual(AgentConfig("codex").command(), ["codex"])

    def test_opencode_naming_uses_structured_text(self) -> None:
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
                self.project, AgentConfig("opencode", "openrouter/test"), "Compare momentum"
            )
        self.assertEqual(name, "mnist-momentum")
        self.assertEqual(
            call.call_args.args[0],
            ["opencode", "run", "--format", "json", "--model", "openrouter/test"],
        )
        self.assertIn("Compare momentum", call.call_args.kwargs["input"])
        self.assertEqual(call.call_args.kwargs["env"]["OPENCODE_PERMISSION"], '{"*":"deny"}')

    def test_agent_loads_local_dotenv(self) -> None:
        (self.project / ".env").write_text("NOETHER_TEST_VALUE=fixture\n", encoding="utf-8")
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("noether.agents.os.execvpe") as execute,
        ):
            launch_agent(self.project)
            self.assertEqual(execute.call_args.args[2]["NOETHER_TEST_VALUE"], "fixture")

    def test_workspace_reuses_only_the_projects_workspace(self) -> None:
        workspaces = {
            "workspaces": [
                {"workspace_id": "w1", "label": "experiments", "cwd": str(self.project / "other")},
                {"workspace_id": "w2", "label": "experiments", "cwd": str(self.project)},
            ]
        }
        with patch.object(herdr, "call", side_effect=[workspaces, {}]) as call:
            workspace_id, created = herdr.workspace(self.project)
        self.assertEqual(workspace_id, "w2")
        self.assertIsNone(created)
        call.assert_called_with("workspace", "focus", "w2")

    def test_herdr_success_can_have_no_response_body(self) -> None:
        with patch(
            "noether.herdr.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")
        ):
            self.assertEqual(herdr.call("pane", "run", "w1:p1", "true"), {})

    def test_herdr_waits_for_agent_to_paint_its_ui(self) -> None:
        replies: list[dict[str, object]] = [{}, {"agent": {}}, {}, {}]
        with (
            patch.object(herdr, "call", side_effect=replies) as call,
            patch("noether.herdr.time.sleep"),
        ):
            herdr.start_agent("w1:p1")
        self.assertEqual(call.call_count, 4)
        self.assertEqual(call.call_args_list[2].args[:3], ("pane", "wait-output", "w1:p1"))
        self.assertEqual(call.call_args.args[:3], ("agent", "wait", "w1:p1"))

    def test_name_and_duplicate_handling(self) -> None:
        today = date.today().isoformat()
        name = experiment.dated_name("mnist-momentum", generated=False)
        self.assertEqual(name, f"{today}-mnist-momentum")
        self.assertEqual(experiment.dated_name(name, generated=False), name)
        with self.assertRaises(ValueError):
            experiment.dated_name("../invalid", generated=False)
        with self.assertRaises(ValueError):
            experiment.dated_name("four-word-agent-name", generated=True)
        experiment.reserve(self.project, name, generated=False)
        with self.assertRaisesRegex(ValueError, "already exists"):
            experiment.reserve(self.project, name, generated=False)
        second = experiment.reserve(self.project, name, generated=True)
        self.assertEqual(second.name, f"{name}-2")

    def test_run_preserves_description_and_delivers_prompt(self) -> None:
        description = self.project / "question.md"
        description.write_text("Does momentum improve accuracy?", encoding="utf-8")
        with (
            patch.object(herdr, "workspace", return_value=("w1", None)),
            patch.object(herdr, "experiment_tab", return_value=("w1:t1", "w1:p1")),
            patch.object(herdr, "start_agent") as start,
            patch.object(herdr, "call") as call,
        ):
            name = experiment.run(self.project, "momentum", description.name)
        private = self.project / ".noether" / name
        public = self.project / "noether" / name
        self.assertEqual(
            (private / "description.md").read_text(encoding="utf-8"),
            description.read_text(encoding="utf-8"),
        )
        self.assertTrue((public / "results").is_dir())
        metadata = json.loads((private / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["launch"], "prompted")
        self.assertEqual(metadata["pane_id"], "w1:p1")
        start.assert_called_once_with("w1:p1")
        prompt = call.call_args.args[-1]
        self.assertIn("Does momentum improve accuracy?", prompt)
        self.assertIn(f"noether/{name}/report.md", prompt)

    def test_generated_name_and_failed_launch_are_recorded(self) -> None:
        with (
            patch.object(experiment, "generate_slug", return_value="mnist-momentum"),
            patch.object(herdr, "workspace", side_effect=RuntimeError("No Herdr server")),
            self.assertRaisesRegex(RuntimeError, "No Herdr server"),
        ):
            experiment.run(self.project, None, "Compare optimizers")
        name = f"{date.today().isoformat()}-mnist-momentum"
        metadata = json.loads(
            (self.project / ".noether" / name / "metadata.json").read_text(encoding="utf-8")
        )
        self.assertEqual(metadata["launch"], "failed")
        self.assertEqual(metadata["error"], "No Herdr server")


if __name__ == "__main__":
    unittest.main()
