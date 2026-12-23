"""A small adapter to Herdr's JSON CLI."""

import json
import os
import subprocess
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

from filelock import FileLock, Timeout

from noether.queue import Experiment, Json

WORKSPACE_LABEL = "experiments"
STARTUP_TIMEOUT_SECONDS = 300


class HerdrError(RuntimeError):
    def __init__(self, message: str, code: str | None = None) -> None:
        """Initialize a Herdr failure with its message and optional machine-readable code."""
        super().__init__(message)
        self.code = code


def call(*args: str, timeout: float = 30) -> dict[str, Any]:
    """Invoke Herdr with the given CLI arguments and return its decoded result."""
    result = subprocess.run(
        [os.environ.get("HERDR_BIN_PATH", "herdr"), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=timeout,
    )
    if result.returncode:
        # Do not include agent prompts or environment values in errors.
        operation = " ".join(args[:2])
        code = None
        with suppress(ValueError, AttributeError):
            code = json.loads(result.stderr).get("error", {}).get("code")
        raise HerdrError(
            f"Herdr {operation} failed (exit {result.returncode}): {result.stderr.strip()}", code
        )
    if not result.stdout.strip():
        return {}
    return cast(dict[str, Any], json.loads(result.stdout)["result"])


def _matches_project(workspace: dict[str, Any], project: Path) -> bool:
    """Check whether a labeled Herdr workspace belongs to the specified project."""
    if workspace.get("label") != WORKSPACE_LABEL:
        return False
    cwd = workspace.get("cwd")
    if cwd:
        return Path(cwd).resolve() == project
    panes = call("pane", "list", "--workspace", workspace["workspace_id"])["panes"]
    return any(pane.get("cwd") and Path(pane["cwd"]).resolve() == project for pane in panes)


def _home_env() -> list[str]:
    """Return CLI environment flags for the configured Noether state directory."""
    home = os.environ.get("NOETHER_HOME")
    return ["--env", f"NOETHER_HOME={home}"] if home else []


def workspace(project: Path, *, focus: bool = True) -> tuple[str, dict[str, Any] | None]:
    """Find or create the project's experiment workspace, serializing creation."""
    state_dir = project / ".noether"
    state_dir.mkdir(exist_ok=True)
    with FileLock(str(state_dir / "workspace.lock"), timeout=30):
        for item in call("workspace", "list")["workspaces"]:
            if _matches_project(item, project):
                workspace_id = cast(str, item["workspace_id"])
                if focus:
                    call("workspace", "focus", workspace_id)
                return workspace_id, None
        created = call(
            "workspace",
            "create",
            "--cwd",
            str(project),
            "--label",
            WORKSPACE_LABEL,
            "--focus" if focus else "--no-focus",
            *_home_env(),
        )
        return cast(str, created["workspace"]["workspace_id"]), created


def experiment_tab(
    project: Path,
    name: str,
    workspace_id: str,
    created: dict[str, Any] | None,
    *,
    focus: bool = True,
) -> tuple[str, str]:
    """Return tab and pane IDs, creating a tab for the experiment when needed."""
    if created is None:
        created = call(
            "tab",
            "create",
            "--workspace",
            workspace_id,
            "--cwd",
            str(project),
            "--label",
            name,
            "--focus" if focus else "--no-focus",
            *_home_env(),
        )
    tab_id = cast(str, created["tab"]["tab_id"])
    pane_id = cast(str, created["root_pane"]["pane_id"])
    return tab_id, pane_id


def start_agent(pane_id: str) -> None:
    # The fixed command loads .env inside the pane; secrets never appear in argv.
    """Launch the configured agent in a pane and wait for it to become ready."""
    call("pane", "run", pane_id, "noether _agent")
    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            call("agent", "get", pane_id, timeout=5)
        except (RuntimeError, subprocess.TimeoutExpired):
            time.sleep(0.5)
            continue
        # Process detection can report idle before the agent has painted its UI.
        remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
        call(
            "pane",
            "wait-output",
            pane_id,
            "--regex",
            r"\S",
            "--source",
            "visible",
            "--timeout",
            str(remaining_ms),
            timeout=remaining_ms / 1000 + 5,
        )
        remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
        call(
            "agent",
            "wait",
            pane_id,
            "--until",
            "idle",
            "--until",
            "blocked",
            "--timeout",
            str(remaining_ms),
            timeout=remaining_ms / 1000 + 5,
        )
        return
    raise RuntimeError(
        f"Herdr agent in pane {pane_id} did not become ready within {STARTUP_TIMEOUT_SECONDS} seconds."
    )


def action_project() -> Path:
    """Resolve the project from a Herdr action's invocation context."""
    pane_id = os.environ.get("HERDR_PANE_ID")
    if pane_id:
        pane = call("pane", "get", pane_id)["pane"]
        cwd = pane.get("foreground_cwd") or pane.get("cwd")
    else:
        workspace_id = os.environ.get("HERDR_WORKSPACE_ID")
        if not workspace_id:
            raise ValueError("Invoke the Experiments action from a Herdr workspace.")
        workspace_info = call("workspace", "get", workspace_id)["workspace"]
        cwd = workspace_info.get("cwd")
        if not cwd:
            panes = call("pane", "list", "--workspace", workspace_id)["panes"]
            for pane in panes:
                if pane.get("focused"):
                    cwd = pane.get("foreground_cwd") or pane.get("cwd")
                    break
    if not cwd:
        raise ValueError("Herdr could not determine the current project directory.")
    return Path(cwd).resolve()


class AgentRuntime:
    """Herdr-managed agent sessions; terminal identity guards restart reconciliation."""

    def prepare(self, experiment: Experiment) -> Json:
        """Prepare an experiment pane and return persistent session identifiers."""
        workspace_id, created = workspace(experiment.project, focus=False)
        tab_id, pane_id = experiment_tab(
            experiment.project, experiment.name, workspace_id, created, focus=False
        )
        pane = call("pane", "get", pane_id)["pane"]
        call("tab", "rename", tab_id, experiment.name)
        call("pane", "rename", pane_id, experiment.name)
        return {
            "workspace_id": workspace_id,
            "tab_id": tab_id,
            "pane_id": pane_id,
            "terminal_id": pane["terminal_id"],
        }

    def start(self, session: Json) -> None:
        """Start the agent associated with the supplied session."""
        start_agent(session["pane_id"])

    def status(self, session: Json) -> str:
        """Report the session's state while checking its terminal identity."""
        pane_id = session["pane_id"]
        try:
            pane = call("pane", "get", pane_id)["pane"]
            if pane.get("terminal_id") != session["terminal_id"]:
                return "gone"
        except HerdrError as error:
            return "gone" if error.code == "pane_not_found" else "unknown"
        try:
            agent = call("agent", "get", pane_id)["agent"]
            if agent.get("terminal_id") != session["terminal_id"]:
                return "gone"
            return str(agent.get("agent_status", "unknown"))
        except HerdrError as error:
            return (
                self._shell_status(pane_id)
                if error.code in ("agent_not_running", "agent_not_found")
                else "unknown"
            )

    def _shell_status(self, pane_id: str) -> str:
        """Determine whether the identified pane contains an idle shell."""
        try:
            info = call("pane", "process-info", "--pane", pane_id)["process_info"]
            if (
                info.get("shell_pid")
                and info.get("foreground_process_group_id") == info["shell_pid"]
            ):
                return "shell"
        except HerdrError:
            pass
        return "unknown"

    def prompt(self, session: Json, prompt: str) -> None:
        """Deliver the supplied prompt to the session's agent."""
        call("agent", "prompt", session["pane_id"], prompt)

    def interrupt(self, session: Json) -> None:
        """Send the interruption key to the session's agent."""
        call("agent", "send-keys", session["pane_id"], "esc")


def scheduler_running(home: Path) -> bool:
    """Check whether the scheduler for the state directory holds its singleton lock."""
    try:
        with FileLock(str(home / "scheduler.lock"), timeout=0):
            return False
    except Timeout:
        return True


def ensure_scheduler(home: Path) -> None:
    """Start a singleton scheduler in Herdr without changing the user's focus."""
    home.mkdir(parents=True, exist_ok=True)
    with FileLock(str(home / "launch.lock"), timeout=40):
        if scheduler_running(home):
            return
        label = "noether scheduler"
        environment = ["--env", f"NOETHER_HOME={home}"]
        for item in call("workspace", "list")["workspaces"]:
            if item.get("label") == label:
                created = call(
                    "tab",
                    "create",
                    "--workspace",
                    item["workspace_id"],
                    "--cwd",
                    str(home),
                    "--label",
                    "scheduler",
                    "--no-focus",
                    *environment,
                )
                break
        else:
            created = call(
                "workspace",
                "create",
                "--cwd",
                str(home),
                "--label",
                label,
                "--no-focus",
                *environment,
            )
        pane_id = created["root_pane"]["pane_id"]
        call("pane", "rename", pane_id, "scheduler")
        call("pane", "run", pane_id, "noether scheduler run")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if scheduler_running(home):
                return
            time.sleep(0.2)
        raise RuntimeError("Noether scheduler did not start; the queued work is preserved.")
