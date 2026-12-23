"""Start the singleton scheduler in a dedicated Herdr workspace."""

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout


def scheduler_running(home: Path) -> bool:
    """Check whether the scheduler for the state directory holds its singleton lock."""
    try:
        with FileLock(str(home / "scheduler.lock"), timeout=0):
            return False
    except Timeout:
        return True


def start_scheduler(
    home: Path, call: Callable[..., dict[str, Any]], is_running: Callable[[Path], bool]
) -> None:
    """Start a singleton scheduler in Herdr without changing the user's focus."""
    home.mkdir(parents=True, exist_ok=True)
    with FileLock(str(home / "launch.lock"), timeout=40):
        if is_running(home):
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
            if is_running(home):
                return
            time.sleep(0.2)
        raise RuntimeError("Noether scheduler did not start; the queued work is preserved.")
