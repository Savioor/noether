# Noether design

## Unit of work

An **experiment** answers one research question. It can contain several comparisons, with multiple trials such as tuning trials or independent repetitions. The question sets the scope. A research agent may add a control or repeat a measurement to resolve ambiguity within that scope and budget. A new research direction belongs in a separate experiment.

See [GLOSSARY.md](GLOSSARY.md) for shared terminology.

Start with whatever the researcher supplies, from a short description to a completed design, working training code or raw results. Reuse valid work and flag assumptions that affect the answer. A researcher with predictions already in hand can go straight to error analysis.

## First release (v0.0.1)

Noether is an installable Herdr plugin with a standalone `noether` CLI. `noether experiment run --name <name> --desc <text or file>` starts a complete experiment. Read the description from a file when the supplied argument is an existing file path, otherwise use the argument as inline text. The name is optional. Use a short, noninteractive call to the configured agent to generate a name of up to three words when no name is given. Names are lowercase, filesystem-safe and prefixed with the current date in `yyyy-mm-dd` format. Reject duplicate explicit names and append a numeric suffix to duplicate generated names.

Reuse a dedicated `experiments` workspace per research repository and create a tab for each experiment. Start a research agent in the invoking research repository, supply its experiment name and description, and return once the prompt is delivered. The researcher can intervene through Herdr. The prompt instructs the research agent to adapt the research workflow to the question and existing evidence, respect any time budget in the description, and produce a scientifically defensible report. No automatic deadline is enforced in this release. Dedicated status displays and separately callable tasks will come in later releases.

Use `noether.toml` in the current working directory to configure the research agent. Report an error if it is absent. The initial configuration selects OpenCode and `openrouter/deepseek/deepseek-v4-flash-0731`, with credentials supplied through `.env` in the same directory. Keep `.env` out of version control. Within the research repository, use `noether/<name>/` for the researcher-facing `report.md` and `results/` and `.noether/<name>/` for the original `description.md`, `metadata.json` and additional agent internals. Preserve records and panes created before a launch failure.

Implement the launcher in Python, install its CLI with `uv`, and register the plugin with Herdr. Its Experiments action opens the current project's workspace. Check the maintained Python code with strict mypy, Ruff and isort automatically in pre-commit hooks and CI. Exercise the release with the offline wrapper tests and the MNIST reference experiment.

## Task scheduling and resources (v0.0.2)

An experiment consists of tasks connected by a directed acyclic graph of dependencies. The researcher or research agent can dynamically create and revise tasks and specify their resource requirements. Noether dispatches eligible tasks automatically. The task queue and resource pool are shared across the research repositories served by a scheduler.

An experiment can have at most one executing task. Every executing task consumes a session slot, including human-dependent tasks and those running or monitoring trials. Sessions are the only built-in resource. Tasks waiting in the queue for prerequisites or unavailable resources consume no session slots. Other resources, including human attention, coding agents and compute, are supplied by independently registered resource providers.

Resource providers define their own requirement schemas, check availability independently, and reserve and release resources. Dispatch is synchronous: reserve all requirements and start one task before dispatching another. Executing tasks can progress concurrently across experiments. If any requirement cannot be allocated, release partial allocations and leave the task queued. Providers distinguish availability for new allocations from the health of existing allocations, which allows detection of events such as GPU failures. A missing provider leaves a task queued with an identifiable waiting reason.

One long-lived scheduler selects eligible tasks by experiment priority and then queue arrival time within the same priority. It skips tasks with unsatisfied dependencies or resources. Persist the task queue, dependencies, requirements, execution state and allocations in a shared SQLite database using Python's standard library. Research records and experiment artifacts remain in their research repositories.

`noether experiment run` creates an experiment and enqueues its initial task. The researcher or research agent can add tasks and dependencies as the experiment progresses. Initially, each task executes through a Herdr-supervised research agent with its own instructions and allocated resources. A task requires an explicit completion signal and observable task results. Automatically prompt idle agents to continue or signal their outcome.

Give every task a stable identity, experiment ID, prompt, dependencies, resource requirements and expected outputs. Each dispatch creates a numbered attempt with its own resource allocations and outcome. Retrying a task preserves the previous attempt's record. Reuse the experiment's existing research agent session for consecutive tasks when available, and recover from the research record when the session is lost. After a configurable idle period, initially 30 seconds, prompt the agent to continue or explicitly signal completion or a blocker. Keep allocations reserved while an execution remains active, even if the agent is blocked. Failed dependencies keep dependent tasks queued with a waiting reason. Derive experiment completion from the outcomes of its tasks.

`noether experiment run` ensures that a singleton scheduler is running. Use a dedicated Herdr pane for the scheduler, and support running it in the foreground for testing and recovery. Store shared configuration and the queue database under `~/.noether/`. Configure session capacity globally, with a default of one slot. Project-specific configuration remains in `noether.toml`. The initial refinement task requests a session slot and any additionally configured resources.

Experiments and tasks have globally unique IDs and retain human-readable names. Enqueue successors before completing the task that creates them. An experiment completes when its remaining tasks complete, and adding tasks reopens it.

Tasks have these lifecycle states:

| State | Meaning |
| --- | --- |
| Queued | Waiting for dependencies or resources, with an identifiable waiting reason. |
| Dispatching | Reserving resources and starting execution. |
| Running | Actively executing. |
| Blocked | Active execution requires intervention. |
| Completed | The completion signal and expected outputs have been verified, and execution has settled. |
| Failed | Execution failed. |
| Cancelled | Task abandoned. |

Ordinary task failures require explicit retry. Interrupt an attempt when a provider confirms resource failure. On scheduler restart, reconcile surviving executions and allocations. Automatically requeue interrupted tasks once their previous execution is confirmed stopped. Preserve uncertain allocations until reconciled. Queued tasks can be updated; dependencies must remain acyclic and within their experiment. Reject stale signals from older attempts.

Expose `noether experiment run`, `noether task add/list/get/update/complete/fail/block/resume/retry/cancel`, `noether resource list`, and `noether scheduler run`. Use JSON task specifications for dependencies and resource requirements. Include the task and attempt identity in every task prompt and in agent completion, failure and blocker signals. The initial refinement prompt explains how to create dependent tasks. CLI commands communicate with the scheduler using transactional database updates. Background dispatch preserves the researcher's current Herdr focus. Expose progress through CLI status commands and the scheduler pane. After three consecutive unanswered idle reminders, mark the task blocked. Reset the counter whenever the agent resumes working.

The release implements the scheduler, task queue and resource provider contract, with session slots as the built-in resource. Explicitly register Python resource plugins through global configuration, with availability, reservation, health and release operations. Allocation handles are serializable and release is idempotent. Reload global configuration when it changes; reduced session capacity applies as existing attempts finish. One Herdr server hosts the singleton scheduler, automatically restored when the server restarts. Validate the scheduler against test providers and simulated agents using deterministic tests for scheduling, dependency handling, allocation, completion, failures and recovery. Implement additional production resource providers in later releases. The MNIST reference experiment is outside the scope of this feature's validation.

## Who steers

**Interactive workday.** The researcher can perform a task, ask for a proposal, delegate it or let the research agent continue through several tasks. They can interrupt, revise a decision, inspect a failure or hand control back at any point. Record the revision and identify earlier results it affects. Interactive work has no default deadline.

Herdr is a required dependency for automatic agent steering, visibility and communication. It provides the interface to observe research agents, deliver instructions and attach for direct intervention. Individual tasks remain independently callable. Verify completion against a task's observable outputs.

**Autonomous nights and weekends.** The researcher prioritizes experiments and supplies individual time budgets and an overall deadline. The scheduler dispatches eligible tasks from the shared task queue under both limits.

- Count elapsed wall time from the start of the experiment, including planning, implementation, waiting for compute, retries, tuning, final trials, analysis and writing.
- Allocate time dynamically using observed trial durations. Reserve time to interpret the evidence and write up each experiment. Stop launching work that cannot fit within the remaining time.
- Resolve missing details with documented, reasonable assumptions inside the delegated scope. If a missing decision prevents a valid experiment, record the blocker and advance to the next eligible experiment.
- Finish by the deadline with an account of completed, partial, blocked and unstarted work. A promising result alone does not extend the budget.

## Composing the work

A task has a purpose, inputs, resource requirements, an observable result and a completion condition. Tasks compose into an experiment through dependencies. A single research agent can conduct the full experiment. Additional agents can take individual roles, such as independent review.

The following stages form a reference workflow. Enter, skip, repeat or combine them as the question and existing evidence warrant.

| Stage | Work and expected result |
| --- | --- |
| Formulate | Turn the question into a testable hypothesis. State assumptions, competing explanations and what evidence would weaken the hypothesis. |
| Design | Define comparisons, controls, measurements, tuning strategy, uncertainty analysis and resource allocation. Review a supplied design before proposing revisions. |
| Implement | Write or adapt code where needed. Review software correctness, fix defects and validate that the experiment measures what the design calls for. |
| Tune | Choose justified search spaces, divide the search budget fairly and select configurations using validation evidence. Record tried configurations and selection criteria. |
| Execute | Launch CPU or GPU trials, monitor progress, diagnose failures, recover within budget and collect evidence. |
| Analyze | Estimate effects and uncertainty, investigate bias and confounding, and examine individual mistakes and systematic error patterns. |
| Report | Answer the question with figures, limitations and traceable claims. Identify what remains unresolved. |

For example, implementation can loop through writing, code review and repair. Execution can combine launch, monitoring and recovery. Scientific review can be invoked independently at design, implementation or interpretation time.

## Scientific judgment

For a comparison, identify the variable of interest, nuisance parameters to tune, fixed controls, sources of random variation and outcome measures. Explain why the comparison is fair. Identical settings can favor one method when the methods respond differently to a shared hyperparameter.

Review scientific validity separately from software quality. Look for leakage, unequal budgets, selection bias, inappropriate aggregation and conclusions stronger than the data. Suggest remedies and explain what a human override means for interpretation. Distinguish planned tests from exploratory follow-ups.

## Record and completion

Preserve the original question, hypothesis, design, assumptions, revisions and rationale in the research record. Link trial records to their code, data, settings and raw evidence. Include failed and abandoned attempts. Connect reported numbers and figures to their supporting results. Reuse the experiment backend's records wherever possible.

A fresh research agent using a different harness should be able to determine what happened, why, what remains and which work is safe to resume. Live session restoration is useful during a handoff. The research record must also survive loss of the session.

Close with the strongest defensible assessment. The evidence may support or contradict the hypothesis, remain insufficient, or reveal an invalid experiment. If blocked, explain the limitation and what would resolve it. Preserve useful partial findings when time expires.

## Reuse candidates

Herdr is required for agent supervision. The remaining projects are candidates pending hands-on evaluation. Prefer direct use, then a thin integration, then selective adaptation. Keep the choice of research question, stopping rule and scientific interpretation under the researcher's control.

| Candidate | Reuse and fit to check |
| --- | --- |
| [OpenResearch](https://github.com/alphaXiv/OpenResearch) | First choice to evaluate for execution, monitoring, trial history and artifacts. Check ongoing maintenance, use from an external harness, local CPU support, recovery and evidence retention. Verify that its experiment tree accommodates fair comparisons and that we can stop after answering the question. |
| [Herdr](https://herdr.dev/docs/agent-automation/) | Required automatic agent supervision, including steering, visibility, communication and human takeover. Exercise the interface on the reference experiment. |
| [ARIS](https://github.com/wanshuiyin/Auto-claude-code-research-in-sleep) | Assess individual planning, analysis, audit and figure skills. Start with [analyze-results](https://github.com/wanshuiyin/Auto-claude-code-research-in-sleep/blob/main/skills/analyze-results/SKILL.md). Check for hidden reviewer, model and tool dependencies before adapting. |
| [Matt Pocock's skills](https://github.com/mattpocock/skills) | Reuse general implementation and code review practices where they fit. |
| [Optuna](https://optuna.org/), scientific Python and [Quarto](https://quarto.org/) | Evaluate existing tuning, statistical, plotting and reporting capabilities. Prefer simple Markdown reports when sufficient. |

## Development order

1. **Construct the reference experiment and independent evaluation rubric.** Define what a competent experiment should address before observing the toolbox's answer.
2. **Exercise existing tools on the case.** Check maintenance, portability, human intervention, recovery and end-to-end fit. Identify concrete gaps.
3. **Build only the missing pieces.** Validate the complete experiment interactively and unattended, including a handoff to a fresh research agent.

### First reference experiment

> Investigate whether adding momentum to SGD improves performance on MNIST. You have a limited CPU-only time budget. Produce a scientifically defensible comparison and an analyzed report.

Keep the prompt deliberately underspecified. Supply the dataset and a CPU-only environment. The research agent designs and implements the training and evaluation code. Evaluate whether the research agent defines performance, isolates momentum, recognizes learning rate as a nuisance parameter and tunes each method independently under a justified budget. Look for separation of tuning and final evaluation, treatment of seed variability, uncertainty, error analysis and a defensible conclusion. The rubric should allow either optimizer to win or the comparison to remain inconclusive.

The exact time allowance, model, momentum setting, metrics, search protocol and scoring criteria belong to test-case construction.
