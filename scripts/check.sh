#!/usr/bin/env bash
# The quality gate (CODING_RULES.md §10): lint, format, types and tests for every package.
set -euo pipefail
cd "$(dirname "$0")/.."
RUFF="uvx ruff@0.17.6"
PACKAGES=(libs/common mcp-weather agent bff cli)

$RUFF check .
$RUFF format --check .
for pkg in "${PACKAGES[@]}"; do
  echo "== $pkg"
  extra=(); [ "$pkg" = libs/common ] && extra=(--extra a2a --extra telemetry)
  (cd "$pkg" && uv sync -q --frozen "${extra[@]}" && uv run -q --frozen "${extra[@]}" pyright . \
    && { [ ! -d tests ] || uv run -q --frozen "${extra[@]}" pytest -q -p no:cacheprovider; })
done
echo "check: OK"
