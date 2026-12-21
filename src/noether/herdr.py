"""A small adapter to Herdr's JSON CLI."""

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, cast

from filelock import FileLock

WORKSPACE_LABEL = "experiments"
STARTUP_TIMEOUT_SECONDS = 300


def call(*args: str, timeout: float = 30) -> dict[str, Any]:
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
        raise RuntimeError(
            f"Herdr {operation} failed (exit {result.returncode}): {result.stderr.strip()}"
        )
    if not result.stdout.strip():
        return {}
    return cast(dict[str, Any], json.loads(result.stdout)["result"])


def _matches_project(workspace: dict[str, Any], project: Path) -> bool:
    if workspace.get("label") != WORKSPACE_LABEL:
        return False
    cwd = workspace.get("cwd")
    if cwd:
        return Path(cwd).resolve() == project
    panes = call("pane", "list", "--workspace", workspace["workspace_id"])["panes"]
    return any(pane.get("cwd") and Path(pane["cwd"]).resolve() == project for pane in panes)


def workspace(project: Path) -> tuple[str, dict[str, Any] | None]:
    """Find or create the project's experiment workspace, serializing creation."""
    state_dir = project / ".noether"
    state_dir.mkdir(exist_ok=True)
    with FileLock(str(state_dir / "workspace.lock"), timeout=30):
        for item in call("workspace", "list")["workspaces"]:
            if _matches_project(item, project):
                workspace_id = cast(str, item["workspace_id"])
                call("workspace", "focus", workspace_id)
                return workspace_id, None
        created = call(
            "workspace", "create", "--cwd", str(project), "--label", WORKSPACE_LABEL, "--focus"
        )
        return cast(str, created["workspace"]["workspace_id"]), created


def experiment_tab(
    project: Path, name: str, workspace_id: str, created: dict[str, Any] | None
) -> tuple[str, str]:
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
            "--focus",
        )
    tab_id = cast(str, created["tab"]["tab_id"])
    pane_id = cast(str, created["root_pane"]["pane_id"])
    return tab_id, pane_id


def start_agent(pane_id: str) -> None:
    # The fixed command loads .env inside the pane; secrets never appear in argv.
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
