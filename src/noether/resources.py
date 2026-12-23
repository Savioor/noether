"""Resource provider contract, configuration and synchronous allocation."""

import math
import os
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import import_module
from pathlib import Path
from typing import Protocol, cast

from noether.queue import Json, Queue, Task, dumps
from noether.states import Health

__all__ = [
    "Health",
    "ResourceProvider",
    "Resources",
    "Sessions",
    "Settings",
    "load_provider",
    "load_settings",
    "noether_home",
]


class ResourceProvider(Protocol):
    def available(self, requirement: Json) -> str | None:
        """Return an unavailable reason, or None when allocation is possible."""

    def reserve(self, identity: str, requirement: Json) -> Json | None:
        """Reserve by durable identity and return a JSON handle, or None if unavailable."""

    def health(self, identity: str, handle: Json) -> Health | str:
        """Report whether the identified resource allocation is healthy, lost or unknown."""
        ...

    def release(self, identity: str, handle: Json | None) -> None:
        """Idempotently release, including an interrupted reservation with no saved handle."""


@dataclass(frozen=True)
class Settings:
    """Global scheduler capacity, timing and resource provider definitions.

    Sessions caps concurrent attempts. Idle and poll intervals are measured in seconds.
    Providers map resource names to plugin configuration.
    """

    sessions: int = 1
    idle_seconds: float = 30
    poll_seconds: float = 1
    providers: dict[str, Json] = field(default_factory=dict)


def noether_home() -> Path:
    """Resolve the configured or default shared Noether state directory."""
    return (
        Path(os.environ.get("NOETHER_HOME", str(Path.home() / ".noether"))).expanduser().resolve()
    )


def load_settings(home: Path) -> Settings:
    """Read and validate global scheduler settings and resource provider definitions."""
    path = home / "config.toml"
    if not path.exists():
        return Settings()
    with path.open("rb") as source:
        config = tomllib.load(source)
    scheduler = config.get("scheduler", {})
    providers = config.get("resources", {})
    if not isinstance(scheduler, dict) or not isinstance(providers, dict):
        raise ValueError("Expected [scheduler] and [resources] configuration tables.")
    sessions = scheduler.get("sessions", 1)
    idle = scheduler.get("idle_seconds", 30)
    poll = scheduler.get("poll_seconds", 1)
    if type(sessions) is not int or sessions < 0:
        raise ValueError("scheduler.sessions must be a nonnegative integer.")
    if any(
        type(value) not in (float, int) or not math.isfinite(value) or value <= 0
        for value in (idle, poll)
    ):
        raise ValueError("Scheduler intervals must be positive numbers.")
    if "sessions" in providers:
        raise ValueError("The sessions provider is built in; set scheduler.sessions.")
    for name, definition in providers.items():
        if not isinstance(definition, dict) or not isinstance(definition.get("provider"), str):
            raise ValueError(f"Resource {name} requires a provider import path.")
        if not isinstance(definition.get("config", {}), dict):
            raise ValueError(f"Resource {name} config must be a table.")
        try:
            dumps(definition)
        except (TypeError, ValueError) as error:
            raise ValueError(f"Resource {name} configuration must be JSON-serializable.") from error
    return Settings(sessions, idle, poll, providers)


def load_provider(definition: Json) -> ResourceProvider:
    """Import the named provider factory and instantiate it with its configuration."""
    path = definition["provider"]
    module, separator, name = path.partition(":")
    if not separator or not module or not name:
        raise ValueError("Provider must be module:factory.")
    factory = cast(Callable[[Json], ResourceProvider], getattr(import_module(module), name))
    return factory(definition.get("config", {}))


class Sessions:
    def __init__(self, queue: Queue, capacity: int) -> None:
        """Initialize the built-in session resource using the queue and capacity."""
        self.queue = queue
        self.capacity = capacity

    def used(self) -> int:
        """Count currently unreleased session slot allocations."""
        return sum(
            allocation.resource == "sessions" for allocation in self.queue.attempts.allocations()
        )

    def available(self, requirement: Json) -> str | None:
        """Return a waiting reason when the session pool has no available slot."""
        return None if self.used() < self.capacity else "No session slot available."

    def reserve(self, identity: str, requirement: Json) -> Json | None:
        # The durable allocation intent already counts towards capacity.
        """Return a handle for the durable allocation intent if capacity permits."""
        return {"slot": identity} if self.used() <= self.capacity else None

    def health(self, identity: str, handle: Json) -> Health:
        """Report a built-in session allocation as healthy."""
        return Health.HEALTHY

    def release(self, identity: str, handle: Json | None) -> None:
        """Release the logical capacity through the queue's allocation lifecycle."""


class Resources:
    def __init__(
        self,
        queue: Queue,
        settings: Settings,
        loader: Callable[[Json], ResourceProvider] = load_provider,
    ) -> None:
        """Initialize provider management with the queue, settings and provider loader."""
        self.queue = queue
        self.settings = settings
        self.loader = loader
        self.sessions = Sessions(queue, settings.sessions)
        self.cache: dict[str, ResourceProvider] = {}

    def reload(self, settings: Settings) -> None:
        """Apply updated settings and session capacity to future allocations."""
        self.settings = settings
        self.sessions.capacity = settings.sessions

    def definition(self, resource: str) -> Json | None:
        """Return the registered definition for a resource, including built-in sessions."""
        if resource == "sessions":
            return {"builtin": "sessions"}
        return self.settings.providers.get(resource)

    def provider(self, resource: str, definition: Json) -> ResourceProvider:
        """Return or initialize the provider for the given resource and configuration."""
        if resource == "sessions":
            return self.sessions
        key = dumps([resource, definition])
        if key not in self.cache:
            self.cache[key] = self.loader(definition)
        return self.cache[key]

    def waiting(self, task: Task) -> str | None:
        """Check all task requirements and return the first resource waiting reason."""
        allocations = self.queue.attempts.allocations()
        for resource, requirement in task.spec.resources.items():
            definition = self.definition(resource)
            if definition is None:
                return f"Resource provider {resource} is not registered."
            if any(
                item.resource == resource and item.definition != definition for item in allocations
            ):
                return f"Resource {resource} configuration change awaits existing allocations."
            try:
                unavailable = self.provider(resource, definition).available(requirement)
            except Exception as error:
                return f"Resource {resource} availability check failed: {error}"
            if unavailable is not None:
                return f"Resource {resource}: {unavailable}"
        return None

    def reserve(self, task: Task) -> str | None:
        """Record and reserve each requirement, returning a failure reason if any fails."""
        for resource, requirement in task.spec.resources.items():
            definition = self.definition(resource)
            if definition is None:
                return f"Resource provider {resource} is not registered."
            allocation = self.queue.attempts.allocate_intent(task, resource, definition)
            try:
                handle = self.provider(resource, definition).reserve(allocation.id, requirement)
                if handle is not None and not isinstance(handle, dict):
                    raise ValueError("Allocation handle must be a JSON object.")
                if handle is not None:
                    self.queue.attempts.handle(allocation, handle)
            except Exception as error:
                return f"Resource {resource} reservation failed: {error}"
            if handle is None:
                self.queue.attempts.released(allocation)
                return f"Resource {resource} became unavailable."
        return None

    def health(self, task: Task) -> tuple[Health, str | None]:
        """Check the task's allocations and return their aggregate health and reason."""
        uncertain = None
        for allocation in self.queue.attempts.allocations(task):
            if allocation.handle is None:
                uncertain = f"Resource {allocation.resource} reservation is uncertain."
                continue
            try:
                state = self.provider(allocation.resource, allocation.definition).health(
                    allocation.id, allocation.handle
                )
            except Exception as error:
                uncertain = f"Resource {allocation.resource} health check failed: {error}"
                continue
            if state == Health.LOST:
                return Health.LOST, f"Resource {allocation.resource} allocation was lost."
            if state != Health.HEALTHY:
                uncertain = f"Resource {allocation.resource} allocation health is unknown."
        return (Health.UNKNOWN, uncertain) if uncertain else (Health.HEALTHY, None)

    def release(self, task: Task) -> str | None:
        # Reverse reservation order keeps the session slot until other resources are released.
        """Release task allocations in reverse order, returning any failure reason."""
        for allocation in self.queue.attempts.allocations(task):
            try:
                self.provider(allocation.resource, allocation.definition).release(
                    allocation.id, allocation.handle
                )
            except Exception as error:
                return f"Resource {allocation.resource} release failed: {error}"
            self.queue.attempts.released(allocation)
        return None

    def list(self) -> list[Json]:
        """Return registered resource names, allocation counts and session capacity."""
        allocations = self.queue.attempts.allocations()
        names = dict.fromkeys(
            ("sessions", *self.settings.providers, *(item.resource for item in allocations))
        )
        return [
            {
                "name": name,
                "allocated": sum(item.resource == name for item in allocations),
                "registered": name == "sessions" or name in self.settings.providers,
                **({"capacity": self.settings.sessions} if name == "sessions" else {}),
            }
            for name in names
        ]
