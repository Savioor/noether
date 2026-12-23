#!/usr/bin/env bash
set -euo pipefail

mode=${1:-smoke}
budget=${RUN_TIMEOUT_SECONDS:-900}
results=${RESULTS_DIR:-/results}
work=$PWD
suite=$(cd -- "$(dirname -- "$0")" && pwd)
plugin=${NOETHER_PLUGIN_ROOT:-/opt/noether}
status=$results/harness-status.json

fail() {
    printf '%s\n' "$1" >&2
    exit 1
}

stage() {
    printf 'Harness: %s\n' "$1"
    jq -n --arg mode "$mode" --arg model "${OPENCODE_MODEL:-}" --arg stage "$1" --argjson budget "$budget" \
        '{mode: $mode, model: $model, budget_seconds: $budget, stage: $stage, outcome: "running"}' > "$results/.stage.tmp"
    mv "$results/.stage.tmp" "$status"
}

if [[ ${2:-} != execute ]]; then
    [[ $mode == run || $mode == smoke ]] || fail 'Usage: smoke or run'
    [[ $budget =~ ^[1-9][0-9]*$ ]] || fail 'RUN_TIMEOUT_SECONDS must be a positive integer'
    if [[ $mode == run ]]; then
        [[ -n ${OPENROUTER_API_KEY:-} ]] || fail 'OPENROUTER_API_KEY is required'
        export OPENCODE_MODEL=${OPENCODE_MODEL:-openrouter/deepseek/deepseek-v4-flash-0731}
        [[ ${OPENCODE_MODEL:-} =~ ^openrouter/[^[:space:]]+$ ]] || fail 'Set OPENCODE_MODEL=openrouter/<model>'
        export OPENCODE_CONFIG_CONTENT='{"enabled_providers":["openrouter"]}'
    else
        unset OPENROUTER_API_KEY OPENCODE_MODEL
        export OPENCODE_DISABLE_MODELS_FETCH=true
    fi
    [[ -d $results && -w $results ]] || fail 'RESULTS_DIR must be writable by the test user'
    [[ -z $(find "$results" -mindepth 1 -print -quit) ]] || fail 'RESULTS_DIR must be empty for a new test'

    export RUN_TIMEOUT_SECONDS="$budget"
    export NOETHER_HOME="$results/.scheduler"
    stage starting
    seconds=$SECONDS
    rc=0
    timeout --kill-after=5s "${budget}s" bash "$0" "$mode" execute || rc=$?
    outcome=failed
    if [[ $rc == 0 ]]; then outcome=passed; fi
    if [[ $rc == 124 || $rc == 137 ]]; then outcome=timed_out; fi
    jq --arg outcome "$outcome" --argjson code "$rc" --argjson elapsed "$((SECONDS-seconds))" \
        '. + {outcome: $outcome, exit_code: $code, elapsed_seconds: $elapsed}' "$status" > "$results/.status.tmp"
    mv "$results/.status.tmp" "$status"
    printf 'Harness: %s (exit %s)\n' "$outcome" "$rc"
    exit "$rc"
fi

stage environment
{
    python --version
    python -m pip freeze
    herdr --version
    opencode --version
    noether --version
    sha256sum "${MNIST_DATA_DIR:-/opt/mnist}/mnist.npz"
} > "$results/environment.txt"

if [[ $mode == run ]]; then
    stage model_check
    opencode models openrouter > /tmp/opencode-models.txt
    grep -Fxq "$OPENCODE_MODEL" /tmp/opencode-models.txt || fail 'Requested model is absent from the OpenRouter catalog'
fi

stage herdr_server
server_log=$results/herdr-server.log
env -u RESULTS_DIR herdr server > "$server_log" 2>&1 &
server=$!
cleanup() {
    timeout 2s herdr server stop >/dev/null 2>&1 || kill "$server" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 124' TERM
for ((attempt=0; attempt<30; attempt++)); do
    if herdr workspace list >/dev/null 2>&1; then break; fi
    kill -0 "$server" 2>/dev/null || fail 'Herdr server exited before readiness'
    sleep 1
done

stage plugin
herdr plugin link "$plugin" > "$results/herdr-plugin.json"
herdr plugin action list --plugin noether > "$results/herdr-actions.json"
mkdir "$results/noether" "$results/.noether"
ln -s "$results/noether" "$work/noether"
ln -s "$results/.noether" "$work/.noether"
printf '[agent]\nkind = "opencode"\n' > "$work/noether.toml"
if [[ $mode == run ]]; then
    printf 'model = %s\n' "$(jq -n --arg model "$OPENCODE_MODEL" '$model')" >> "$work/noether.toml"
fi

stage launch
if [[ $mode == smoke ]]; then
    name=$(noether experiment run --name smoke --desc 'Offline smoke test. Do not launch trials or call tools.')
else
    remaining=$((budget - SECONDS))
    cp "$suite/prompt.md" "$work/reference-question.md"
    printf '\nThe test has approximately %s seconds of wall-clock time left, including the final check. Reserve time for analysis and writing.\n' "$remaining" >> "$work/reference-question.md"
    name=$(noether experiment run --desc "$work/reference-question.md")
fi
record=$results/.noether/$name/metadata.json
until jq -e '.launch == "prompted"' "$record" >/dev/null; do
    sleep 1
done
pane=$(jq -er '.pane_id' "$record")
workspace=$(jq -er '.workspace_id' "$record")
output=$results/noether/$name
herdr workspace get "$workspace" > "$results/herdr-workspace.json"
herdr agent get "$pane" > "$results/herdr-ready.json"

if [[ $mode == smoke ]]; then
    stage herdr_visibility
    herdr agent read "$pane" --source visible > "$results/herdr-smoke-screen.txt"
    [[ -s $results/herdr-smoke-screen.txt ]] || fail 'OpenCode screen was empty'
    herdr agent send-keys "$pane" esc > /dev/null
    herdr agent wait "$pane" --until idle --until done --until blocked --timeout 10000 > "$results/herdr-settled.json"
    jq -e '.launch == "prompted"' "$record" >/dev/null
else
    stage experiment
    # A transient idle state does not establish that the experiment is complete.
    # Keep the agent available for manual steering until its evidence exists or the outer deadline expires.
    until RESULTS_DIR="$output/results" python "$suite/check.py" --report "$output/report.md" > "$results/check-progress.txt" \
        && noether experiment get "$name" | jq -e '.state == "completed"' >/dev/null; do
        noether task list --experiment "$name" > "$results/tasks.json"
        sleep 5
    done
    pane=$(jq -er '.pane_id' "$record")
    herdr agent wait "$pane" --until idle --until done > "$results/herdr-settled.json"
    stage check
    RESULTS_DIR="$output/results" python "$suite/check.py" --report "$output/report.md"
fi

stage complete
