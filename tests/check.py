"""Check the observable outputs of the MNIST reference experiment."""

import argparse
import os
from pathlib import Path


def main() -> int:
    """Check reference output artifacts and report success or failure as an exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True, help="Experiment report path")
    args = parser.parse_args()
    results = Path(os.environ.get("RESULTS_DIR", "/results"))
    if not args.report.is_file() or not args.report.read_text(encoding="utf-8").strip():
        print(f"FAIL: Missing or empty report: {args.report}")
        return 1

    artifacts = {path for path in results.rglob("*") if path.is_file() and path.stat().st_size}
    code = {path for path in artifacts if path.suffix in {".py", ".ipynb", ".sh"}}
    evidence = {
        path
        for path in artifacts
        if path.suffix
        in {".json", ".jsonl", ".csv", ".tsv", ".npz", ".npy", ".parquet", ".txt", ".log"}
    }
    if not code or not evidence:
        print("FAIL: Expected agent-authored training code and raw trial evidence in results/.")
        return 1
    print(f"PASS: Report, {len(code)} code artifacts and {len(evidence)} evidence artifacts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
