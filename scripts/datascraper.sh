#!/bin/sh
set -eu

cd "$(dirname "$0")/.."
case "${1:-start}" in
  setup)
    uv sync --locked
    uv run --locked playwright install chromium
    npm --prefix frontend ci --no-fund
    npm --prefix frontend run build
    ;;
  test) exec uv run --locked pytest ;;
  frontend) exec npm --prefix frontend run dev ;;
  start)
    if [ ! -x .venv/bin/python ] || [ ! -f frontend/dist/index.html ]; then
      printf '%s\n' 'Run this script with setup before starting DataScraper.' >&2
      exit 1
    fi
    exec .venv/bin/python -m datascraper
    ;;
  *) printf '%s\n' 'Usage: sh scripts/datascraper.sh [setup|start|frontend|test]' >&2; exit 2 ;;
esac
