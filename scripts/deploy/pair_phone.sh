#!/usr/bin/env bash
# Run ON the Raspberry Pi while basira.service is running. Prints the Pi's address and a
# one-time 6-digit pairing code to enter in the Basira app. The API token is never shown.
#
#   bash ~/basira/app/scripts/deploy/pair_phone.sh
set -euo pipefail

BASE="$HOME/basira"
EDITION=$(cat "$BASE/edition" 2>/dev/null || echo core)
export BASIRA_PROFILE="basira-$EDITION" BASIRA_RUNTIME_DIR="$BASE/data" BASIRA_MODELS_DIR="$BASE/models" \
       BASIRA_ENV_FILE="$BASE/.env" PYTHONPATH="$BASE/app/src"
exec "$BASE/venv/bin/python" -m basira.tools.pair "$@"
