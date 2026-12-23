"""Foreground scheduler process and singleton ownership."""

import os
import time
from pathlib import Path

from filelock import FileLock, Timeout

from noether.herdr import AgentRuntime as HerdrRuntime
from noether.queue import Queue
from noether.resources import Resources, Settings, load_settings
from noether.scheduler.core import Scheduler


def run(home: Path) -> None:
    """Acquire the singleton scheduler lock and run using the supplied state directory."""
    home.mkdir(parents=True, exist_ok=True)
    os.environ["NOETHER_HOME"] = str(home)
    settings = load_settings(home)
    lock = FileLock(str(home / "scheduler.lock"), timeout=0)
    try:
        lock.acquire()
    except Timeout:
        raise RuntimeError("A Noether scheduler is already running.") from None
    try:
        _run(home, settings)
    finally:
        lock.release()


def _run(home: Path, settings: Settings) -> None:
    """Poll the queue, reload configuration and dispatch tasks until interrupted."""
    queue = Queue(home / "queue.sqlite3")
    try:
        resources = Resources(queue, settings)
        scheduler = Scheduler(queue, resources, HerdrRuntime())
        print(f"Noether scheduler | {home}", flush=True)
        last_status = None
        last_error = None
        while True:
            try:
                resources.reload(load_settings(home))
                last_error = None
            except (OSError, ValueError) as error:
                if str(error) != last_error:
                    print(f"Configuration reload failed: {error}", flush=True)
                    last_error = str(error)
            scheduler.tick()
            status = f"{len(queue.active())} active | {len(queue.queued())} queued | {resources.sessions.used()}/{resources.settings.sessions} sessions"
            if status != last_status:
                print(status, flush=True)
                last_status = status
            time.sleep(resources.settings.poll_seconds)
    except KeyboardInterrupt:
        print("Scheduler stopped; attempts remain recorded.", flush=True)
    finally:
        queue.close()
