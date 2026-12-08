#!/usr/bin/env bash
# PostToolUse: format and lint a Python file right after Claude edits it.
# Exit 2 sends remaining lint errors back to Claude so it fixes them.
file=$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("tool_input",{}).get("file_path",""))')
[[ "$file" == *.py && -f "$file" ]] || exit 0
cd "$CLAUDE_PROJECT_DIR" || exit 0
uv run --quiet ruff format --quiet "$file"
if ! out=$(uv run --quiet ruff check --fix --quiet "$file" 2>&1); then
  echo "ruff found problems in $file (see docs/api-conventions.md):" >&2
  echo "$out" >&2
  exit 2
fi
