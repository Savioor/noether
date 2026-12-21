"""Prepare an experiment record and hand its research question to Herdr."""

import itertools
import json
import re
import subprocess
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from noether import herdr
from noether.agents import AgentConfig, generate_slug, load_config

SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
DATED = re.compile(r"\d{4}-\d{2}-\d{2}-")


def read_description(project: Path, value: str) -> str:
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
    if not SLUG.fullmatch(name):
        raise ValueError(
            "Experiment names must use lowercase ASCII letters, digits and single hyphens."
        )
    if generated and len(name.split("-")) > 3:
        raise ValueError("The naming agent must return at most three words.")
    if DATED.match(name):
        date.fromisoformat(name[:10])
        return name
    return f"{date.today().isoformat()}-{name}"


@dataclass(frozen=True)
class Experiment:
    name: str
    public: Path
    private: Path


def reserve(project: Path, name: str, *, generated: bool) -> Experiment:
    public_root = project / "noether"
    private_root = project / ".noether"
    public_root.mkdir(exist_ok=True)
    private_root.mkdir(exist_ok=True)
    for number in itertools.count(1):
        candidate = name if number == 1 else f"{name}-{number}"
        public = public_root / candidate
        private = private_root / candidate
        if not public.exists():
            try:
                private.mkdir()
            except FileExistsError:
                pass
            else:
                return Experiment(candidate, public, private)
        if not generated:
            raise ValueError(f"Experiment already exists: {name}")
    raise AssertionError("Experiment name allocation exhausted.")


def research_prompt(name: str, description: str) -> str:
    return f"""You are the research agent for Noether experiment {name}.
Conduct the experiment end to end in the current research repository.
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

Write the final Markdown report to noether/{name}/report.md and supporting results
to noether/{name}/results/. Preserve plans, decisions and revisions under
.noether/{name}/ so another research agent can resume. Explain how to reproduce the
results. Reserve time for analysis and reporting when a budget is supplied.
Continue independently unless a decision genuinely requires the researcher.
"""


def write_metadata(path: Path, metadata: dict[str, str | None]) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _deliver(project: Path, experiment: Experiment, description: str, config: AgentConfig) -> None:
    metadata: dict[str, str | None] = {
        "name": experiment.name,
        "agent": config.kind,
        "model": config.model,
        "created_at": datetime.now().astimezone().isoformat(),
        "launch": "preparing",
    }
    metadata_path = experiment.private / "metadata.json"
    try:
        (experiment.private / "description.md").write_text(description, encoding="utf-8")
        write_metadata(metadata_path, metadata)
        experiment.public.mkdir()
        (experiment.public / "results").mkdir()
        workspace_id, created = herdr.workspace(project)
        metadata["workspace_id"] = workspace_id
        write_metadata(metadata_path, metadata)
        tab_id, pane_id = herdr.experiment_tab(project, experiment.name, workspace_id, created)
        metadata.update(tab_id=tab_id, pane_id=pane_id)
        write_metadata(metadata_path, metadata)
        herdr.call("tab", "rename", tab_id, experiment.name)
        herdr.call("pane", "rename", pane_id, experiment.name)
        herdr.start_agent(pane_id)
        herdr.call("agent", "prompt", pane_id, research_prompt(experiment.name, description))
        metadata["launch"] = "prompted"
        write_metadata(metadata_path, metadata)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
        metadata["launch"] = "failed"
        metadata["error"] = str(error)
        write_metadata(metadata_path, metadata)
        raise


def run(project: Path, name: str | None, description_arg: str) -> str:
    config = load_config(project)
    description = read_description(project, description_arg)
    generated = name is None
    slug = generate_slug(project, config, description) if name is None else name
    experiment = reserve(project, dated_name(slug, generated=generated), generated=generated)
    _deliver(project, experiment, description, config)
    return experiment.name
