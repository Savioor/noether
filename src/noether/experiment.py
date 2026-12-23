"""Prepare experiment records and compose task-specific research prompts."""

import itertools
import json
import re
import sqlite3
import sys
import tomllib
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from filelock import FileLock

from noether.agents import generate_slug, load_config
from noether.queue import Experiment as ExperimentRecord
from noether.queue import Json, Queue, Task, TaskSpec
from noether.states import LaunchStatus

SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
DATED = re.compile(r"\d{4}-\d{2}-\d{2}-")


def read_description(project: Path, value: str) -> str:
    """Read a project-relative description file or inline text, rejecting empty descriptions."""
    path = project / value
    try:
        is_file = path.is_file()
    except (ValueError, OSError):
        # Long inline descriptions may be invalid filesystem paths.
        is_file = False
    if is_file:
        value = path.read_text(encoding="utf-8")
    if not value.strip():
        raise ValueError("The experiment description must not be empty.")
    return value


def dated_name(name: str, *, generated: bool) -> str:
    """Validate the slug and return it with an existing or current calendar date."""
    if not SLUG.fullmatch(name):
        raise ValueError(
            "Experiment names must use lowercase ASCII letters, digits and single hyphens."
        )
    if generated and len(name.split("-")) > 3:
        raise ValueError("The naming agent must return at most three words.")
    if DATED.match(name):
        # Reject an invalid calendar date before accepting an already dated name.
        date.fromisoformat(name[:10])
        return name
    return f"{date.today().isoformat()}-{name}"


@dataclass(frozen=True)
class Experiment:
    """Reserved name and researcher-facing and internal directories for an experiment."""

    name: str
    public_dir: Path
    private_dir: Path


def reserve(project: Path, name: str, *, generated: bool) -> Experiment:
    """Reserve unique public and private experiment directories and return their paths."""
    public_root = project / "noether"
    private_root = project / ".noether"
    public_root.mkdir(exist_ok=True)
    private_root.mkdir(exist_ok=True)
    for number in itertools.count(1):
        candidate = name if number == 1 else f"{name}-{number}"
        public_dir = public_root / candidate
        private_dir = private_root / candidate
        if not public_dir.exists():
            try:
                private_dir.mkdir()
            except FileExistsError:
                pass
            else:
                return Experiment(candidate, public_dir, private_dir)
        if not generated:
            raise ValueError(f"Experiment already exists: {name}")
    raise AssertionError("Experiment name allocation exhausted.")


def research_prompt(name: str, description: str) -> str:
    """Compose the shared research instructions for the named experiment and description."""
    return f"""You are the research agent for Noether experiment {name}.
Work within the experiment's assigned task in the current research repository.
The researcher can steer you through Herdr.

Research description:
{description}

Answer the bounded research question. Inspect existing code, data and evidence, reuse
valid work, and record consequential assumptions. Formulate a testable question and
design a fair comparison where applicable. Identify controls, sources of variability,
metrics and selection criteria. Keep follow-ups within the question's scope.

For comparisons, distinguish the variable of interest from nuisance hyperparameters.
Tune each method independently with a comparable validation budget when relevant.
Select settings using validation evidence before evaluating on held-out test data.
If the available budget prevents a fair design, state how that limits the comparison.

Implement or adapt code as needed. Check that the implementation actually realizes
the design, including relevant library semantics and state carried across training
steps. Use small sanity checks before launching expensive work. Run and monitor trials,
recover within the stated budget, and save evidence as trials complete. Preserve
configurations, seeds, code and data provenance, raw measurements and failed attempts.

Analyze effect sizes, uncertainty, error patterns and limitations where relevant.
Draw conclusions at the strength and scope supported by the evidence. If the evidence
is insufficient or you are blocked, report useful partial findings and what remains.

The final reporting task writes the Markdown report to noether/{name}/report.md and supporting results
to noether/{name}/results/. Preserve plans, decisions and revisions under
.noether/{name}/ so another research agent can resume. Explain how to reproduce the
results. Reserve time for analysis and reporting when a budget is supplied.
Continue within your assigned task unless a decision genuinely requires the researcher.
"""


def write_metadata(path: Path, metadata: Json) -> None:
    """Merge metadata into a JSON file under a lock and replace it atomically."""
    with FileLock(str(path.with_suffix(".lock")), timeout=30):
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        existing.update(metadata)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)


def update_launch(
    experiment: ExperimentRecord,
    status: LaunchStatus,
    *,
    session: Json | None = None,
    error: str | None = None,
) -> None:
    """Record launch status, session and error details for an existing experiment."""
    path = experiment.project / ".noether" / experiment.name / "metadata.json"
    if path.exists():
        try:
            write_metadata(
                path,
                {
                    "launch": status,
                    "experiment_id": experiment.id,
                    "error": error,
                    **(session or {}),
                },
            )
        except (OSError, ValueError) as failure:
            print(
                f"Could not update experiment launch metadata: {failure}",
                file=sys.stderr,
                flush=True,
            )


def task_prompt(
    experiment: ExperimentRecord, task: Task, allocations: Json, dependencies: list[Task]
) -> str:
    """Compose task instructions using the experiment, allocations and prerequisite results."""
    prerequisite_results = [
        {
            "id": item.id,
            "title": item.spec.title,
            "outputs": item.spec.outputs,
            "result": item.reason,
        }
        for item in dependencies
    ]
    return f"""{research_prompt(experiment.name, experiment.description)}
Experiment ID: {experiment.id}
Task ID: {task.id}
Attempt: {task.number}
Task title: {task.spec.title}
Task instructions: {task.spec.prompt}
Prerequisite task results: {json.dumps(prerequisite_results)}
Allocated resources: {json.dumps(allocations)}
Expected output paths (relative to the research repository): {json.dumps(task.spec.outputs)}

Use `noether task list --experiment {experiment.id}` to inspect the task graph and
`noether resource list` to inspect registered resources. Add dependent tasks through
`noether task add --experiment {experiment.id} --spec <JSON file>`. The JSON object
has title, prompt, dependencies (task IDs), resources (provider-name to requirement
object), and outputs (project-relative paths). Every task gets one session slot.
Enqueue successor tasks before signalling completion of this task. Let the scheduler
dispatch them when their prerequisites and resource requirements are satisfied.

After producing and checking this task's expected results, signal completion with
`noether task complete {task.id} --attempt {task.number} --message "result summary"`.
Use `noether task fail {task.id} --attempt {task.number} --message "reason"` for failure
or `noether task block {task.id} --attempt {task.number} --message "blocker"` if intervention
is required. Return control to Noether after signalling the outcome.
"""


def run(
    project: Path, name: str | None, description_arg: str, queue: Queue, *, priority: int = 0
) -> str:
    """Create the experiment record, enqueue its initial task and return its dated name."""
    config = load_config(project)
    description = read_description(project, description_arg)
    generated = name is None
    slug = generate_slug(project, config, description) if name is None else name
    with (project / "noether.toml").open("rb") as source:
        initial = tomllib.load(source).get("initial_task", {})
    if not isinstance(initial, dict):
        raise ValueError("initial_task must be a configuration table.")
    resources = initial.get("resources", {})
    experiment = reserve(project, dated_name(slug, generated=generated), generated=generated)
    metadata_path = experiment.private_dir / "metadata.json"
    write_metadata(
        metadata_path,
        {
            "name": experiment.name,
            "agent": config.kind,
            "model": config.agent_kwargs.get("model"),
            "created_at": datetime.now().astimezone().isoformat(),
            "launch": LaunchStatus.QUEUED,
        },
    )
    try:
        (experiment.private_dir / "description.md").write_text(description, encoding="utf-8")
        experiment.public_dir.mkdir()
        (experiment.public_dir / "results").mkdir()
        plan = f".noether/{experiment.name}/plan.md"
        spec = TaskSpec.parse(
            {
                "title": "Refine experiment",
                "prompt": f"Refine the research question and record the design and plan in {plan}. "
                "Enqueue the dependent tasks needed to complete the experiment, including its report. "
                "Choose their resource requirements and completion outputs. Use the registered "
                "resources and any researcher-specified requirements. Adapt the tasks to existing evidence.",
                "resources": resources,
                "outputs": [plan],
            }
        )
        registered, task = queue.register(project, experiment.name, description, priority, spec)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        write_metadata(metadata_path, {"launch": LaunchStatus.FAILED, "error": str(error)})
        raise
    write_metadata(metadata_path, {"experiment_id": registered.id, "initial_task_id": task.id})
    return experiment.name
