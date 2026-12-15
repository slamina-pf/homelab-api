#!/usr/bin/env bash
# Stop: if Python files changed, run the tests before Claude finishes.
# Exit 2 makes Claude keep working on the failures; it gives up after one retry
# (stop_hook_active) so a down database can't trap it in a loop.
active=$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("stop_hook_active", False))')
[[ "$active" == "True" ]] && exit 0
cd "$CLAUDE_PROJECT_DIR" || exit 0
git status --porcelain -- '*.py' | grep -q . || exit 0
if ! out=$(uv run --quiet pytest -q -x 2>&1); then
  echo "Tests fail (if the database is down: docker compose up -d db):" >&2
  echo "$out" | tail -30 >&2
  exit 2
fi
