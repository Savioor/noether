# Noether

Build a minimal, AI-native toolbox for experiments that turn a bounded ML research question into reproducible results, analysis and a report. The researcher supplies the question. Keep follow-ups within its scope.

## Decisions for every change

- Keep **all maintained code, skills and essential docs readable in under one hour**. Count vendored and adapted material. Independently maintained external dependencies sit outside this budget.
- Reuse well-maintained tools first. Evaluate them on the reference experiment before building around them. Implement the smallest missing capability.
- Support existing research repositories and a single research agent in Claude Code, Codex or OpenCode. Keep harness-specific behavior at the edges. A researcher or research agent can invoke each research block independently, compose it with others or take over mid-experiment.
- Require Herdr for automatic agent steering, visibility and communication. Keep research blocks callable independently of the agent supervisor.
- Let the research agent steer the workflow. Use deterministic tools for repeatable operations. Preserve a research record so a fresh research agent can continue without chat history.
- Share research blocks across interactive and autonomous work. Interactive work follows the researcher's direction. Autonomous work has per-experiment and overall wall-clock limits, including analysis and reporting.
- Challenge weak designs and explain the consequences. Scientific guidance is advisory. Honor the researcher's choices and report what the evidence supports, including negative or inconclusive outcomes.
- Keep Python code formatted, imports ordered, lint-clean and strictly type-checked. Run the checks documented in [README.md](README.md) before completing changes.

Use the terms in [GLOSSARY.md](GLOSSARY.md). Read [DESIGN.md](DESIGN.md) when changing workflows, choosing dependencies, designing an experiment or evaluating the toolbox. It records the development order, the CPU-only MNIST reference experiment and the distinction between agreed behavior and proposed integrations.
