#!/usr/bin/env bash
# Everything a reviewer can check with no API key: tests, scripted demo, failure drills, LLM demo replay, eval replay.
set -euo pipefail
cd "$(dirname "$0")/.."
uv sync -q
uv run pytest -q
uv run dme-coordinator | grep -A1 "^RESULT"
uv run python scripts/drills.py
uv run dme-coordinator --llm --replay | grep -E "^RESULT|^AI "
uv run dme-eval --replay | grep -E "recorded answers|Unsafe|Dated promises|statements"
