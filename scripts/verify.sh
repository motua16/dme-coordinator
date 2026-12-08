#!/usr/bin/env bash
# Everything a reviewer can check with no API key: tests, scripted demo, failure drills, LLM demo replay, eval replay.
set -euo pipefail
cd "$(dirname "$0")/.."
uv sync -q
uv run pytest -q
uv run dme-coordinator | tail -3
uv run python scripts/drills.py
uv run dme-coordinator --llm --replay | grep -E "Status|calls extracted|API cost"
uv run dme-eval --replay | grep -E "Extraction|End to end|promises, extraction|claim review|API cost"
