# Reference experiment test

Run from the repository root on x86-64 Linux, including Ubuntu on WSL2. The suite uses Docker Engine and Buildx. In the examples, `sudo` can be omitted when your account already has Docker access. Building the image requires internet access to fetch the dependencies and MNIST data.

On Windows, enter the Ubuntu distribution with `wsl -d Ubuntu` and navigate to the repository under `/mnt/c/Users/…`. Docker must be running inside the distro or be accessible from it.

```sh
sudo docker build -f tests/Dockerfile -t ai-researcher-test .

smoke=$(mktemp -d "$HOME/ai-researcher-smoke.XXXXXX")
sudo chown 1000:1000 "$smoke"
sudo docker run --rm --network none \
  --mount type=bind,source="$smoke",target=/results \
  ai-researcher-test smoke
```

The smoke test starts Herdr, links Noether, launches an OpenCode experiment with an explicit name, and checks Herdr's agent visibility and steering commands without an API key or network access. The output includes `harness-status.json`, `environment.txt`, launch metadata under `.noether/`, and the agent's readiness and visible screen.

## Research agent experiment

The live test uses Herdr to supervise a research agent in OpenCode. The research project starts with the MNIST data, the Python environment and the research question. The research agent chooses and implements the model, training, tuning and evaluation code. The test makes paid model API calls. Provide an OpenRouter key and select a model available to your account. The example allows 900 seconds of wall-clock time.

```sh
results=$(mktemp -d "$HOME/ai-researcher-results.XXXXXX")
sudo chown 1000:1000 "$results"
sudo docker run --rm \
  --name ai-researcher-test \
  --env-file .env -e OPENCODE_MODEL=openrouter/deepseek/deepseek-v4-flash-0731 \
  -e RUN_TIMEOUT_SECONDS=900 \
  --mount type=bind,source="$results",target=/results \
  ai-researcher-test run
```

While the container is running, inspect, steer or interact with OpenCode from another terminal through Herdr.

```sh
sudo docker exec ai-researcher-test herdr agent list
# Substitute the pane ID printed by the list command.
sudo docker exec ai-researcher-test herdr agent read w1:p1 --source visible
sudo docker exec ai-researcher-test herdr agent prompt w1:p1 'Record the remaining time before starting another trial.'
sudo docker exec -it ai-researcher-test herdr agent attach w1:p1
```

Use an empty output directory for each experiment. The research agent writes its own training code and raw trial evidence under `$results/noether/<name>/results/` and a report at `$results/noether/<name>/report.md`. The checker verifies these artifacts are present. Independently review the experimental design, comparisons, results and scientific reasoning against the reference experiment in [DESIGN.md](../DESIGN.md).
