# Noether 0.0.1

Noether launches a complete machine learning experiment in Herdr and leaves the researcher in control of the live research agent.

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

From that exact directory:

```sh
noether experiment run --name mnist-momentum --desc 'Does adding momentum to SGD improve MNIST accuracy?'
noether experiment run --desc research-question.md
```

The CLI prints the dated experiment name once the prompt has been submitted. Omit `--name` to generate a short name with the configured agent. Supplied names use lowercase letters, digits and hyphens. Existing experiment names are preserved; generated collisions receive numeric suffixes.

Each experiment has its own tab and research agent pane in the project's `experiments` workspace. Intervene manually through Herdr. The agent writes its report to `noether/<name>/report.md` and results to `noether/<name>/results/`. Noether records the original description and launch metadata in `.noether/<name>/`; `prompted` means the initial prompt was delivered and the experiment can still be running.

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

Apply formatting with `uv run isort src tests` and `uv run ruff format src tests`. Local pre-commit hooks and CI run the quality checks. The [reference experiment test](tests/README.md) exercises the real Herdr and OpenCode integration, including an optional paid model run.

The research workflow follows [DESIGN.md](DESIGN.md); project terminology lives in [GLOSSARY.md](GLOSSARY.md). The initial research prompt draws on that design and the [ARIS result-analysis workflow](https://github.com/wanshuiyin/Auto-claude-code-research-in-sleep/blob/main/skills/analyze-results/SKILL.md).
