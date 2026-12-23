# Noether 0.0.2

Noether dispatches research tasks in Herdr from a persistent, resource-aware queue. The researcher can intervene in any active experiment.

## Install

Install [Herdr](https://herdr.dev/tui/docs/install/) 0.9.5 or later, [uv](https://docs.astral.sh/uv/getting-started/installation/), and the configured agent (OpenCode, Claude Code or Codex). From this checkout:

```sh
uv tool install .
herdr plugin link .
herdr integration install opencode
```

Ensure the installed `noether` executable and agent are on the PATH of the Herdr server and its shells. Start Herdr if it is not running. The plugin's **Experiments** action opens the current research project's dedicated workspace.

## Run an experiment

Copy `noether.toml` and `.env.example` into the root of the research repository (rename the latter to `.env`). Configure the agent and set the required provider credential in `.env`. For OpenRouter, use `OPENROUTER_API_KEY`. Keep `.env` ignored by Git; existing environment variables take precedence.

Additional CLI options can be specified in the `[agent.agent_kwargs]` table or directly in `[agent]`. Option names use underscores or hyphens (for example, `max_turns = 3` becomes `--max-turns 3`). Strings and numbers supply values, `true` enables a flag, `false` omits it, and arrays repeat the option. Use options supported by the configured harness.

From that exact directory:

```sh
noether experiment run --name mnist-momentum --desc 'Does adding momentum to SGD improve MNIST accuracy?'
noether experiment run --desc research-question.md
```

The CLI prints the dated experiment name once it has enqueued the initial refinement task and ensured the scheduler is running. Omit `--name` to generate a short name with the configured agent. Supplied names use lowercase letters, digits and hyphens. Existing experiment names are preserved; generated collisions receive numeric suffixes. An optional `--priority` sets the experiment's scheduling priority (higher values first).

Each experiment gets its own research agent pane in the project's `experiments` workspace when dispatched. Intervene manually through Herdr. The agent writes its report to `noether/<name>/report.md` and results to `noether/<name>/results/`. Noether records the original description and launch metadata in `.noether/<name>/`.

## Scheduler and tasks

Shared state is stored in `~/.noether/queue.sqlite3`. Set `NOETHER_HOME` to override this directory, such as for an isolated test. Configure `~/.noether/config.toml` if different defaults are needed:

```toml
[scheduler]
sessions = 2
idle_seconds = 30
```

Every task implicitly requests one session slot. The scheduler starts eligible tasks in priority order, with at most one executing task per experiment. The researcher and agent can use the same CLI to examine and extend the task graph.

```sh
noether experiment get <name-or-id>
noether task list --experiment <name-or-id>
noether task get <task-id>
noether task add --experiment <name-or-id> --spec task.json
noether task update <task-id> --spec task.json
noether task complete <task-id> --attempt 1 --message 'Results saved'
noether task fail <task-id> --attempt 1 --message 'Reason'
noether task block <task-id> --attempt 1 --message 'Need researcher input'
noether task resume <task-id> --attempt 1
noether task retry <task-id>
noether task cancel <task-id>
noether resource list
```

A task specification is a JSON object with `title`, `prompt`, and optional `dependencies` (task IDs within the experiment), `resources` (provider names mapped to requirement objects) and `outputs` (project-relative paths checked at completion). Enqueue dependent tasks before signalling completion of their prerequisite. `--spec -` reads JSON from standard input.

Automatic dispatch preserves the current Herdr focus. The scheduler uses a dedicated pane and a singleton lock. For manual recovery or isolated tests, start it with `noether scheduler run`. A Herdr startup hook ensures the scheduler for an existing queue.

## Resource providers

The built-in `sessions` resource requires no plugin. To register a future Python provider, configure a factory in the global file:

```toml
[resources.gpu]
provider = "noether_k8s:Provider"
[resources.gpu.config]
cluster = "research"
```

The factory receives its configuration object and implements `ResourceProvider` in `src/noether/resources.py`. Availability returns `None` when a request can be allocated, or an explanatory string. Reservation receives a durable allocation ID and the provider-specific request and returns a JSON object or `None` if unavailable; health returns `healthy`, `lost` or `unknown`. Release must be idempotent by allocation ID, including recovery of an interrupted reservation whose handle was never saved. Provider configuration changes wait for previous allocations to be released. Resource requirements whose provider is missing remain queued until registered.

To configure extra requirements for the initial refinement task, add the corresponding provider request under `[initial_task.resources]` in the project's `noether.toml`. Additional production providers are deferred to later releases.

## Development

```sh
uv sync --locked
uv run pre-commit install
uv run isort --check-only src tests
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy
uv run python -m unittest discover -s tests -p 'test_*.py'
```

Apply formatting with `uv run isort src tests` and `uv run ruff format src tests`. Local pre-commit hooks and CI run the quality checks. The scheduler tests use temporary SQLite databases, simulated agents, a controllable clock and test resource providers. They require neither research data nor model credentials. The separate [reference experiment test](tests/README.md) exercises real Herdr and OpenCode, including an optional paid model run.

The research workflow follows [DESIGN.md](DESIGN.md); project terminology lives in [GLOSSARY.md](GLOSSARY.md). The initial research prompt draws on that design and the [ARIS result-analysis workflow](https://github.com/wanshuiyin/Auto-claude-code-research-in-sleep/blob/main/skills/analyze-results/SKILL.md).
