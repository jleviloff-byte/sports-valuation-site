#!/usr/bin/env bash
# 24-hour all-markets evidence run (paper). Restarts the engine if it exits early, until
# 24h after the first start. Usage: scripts/evidence_allmarkets.sh [hours]
set -u
cd "$(dirname "$0")/.."
HOURS="${1:-24}"
STAMP=data/allmarkets_run.start
[ -f "$STAMP" ] || date +%s > "$STAMP"
END=$(( $(cat "$STAMP") + HOURS * 3600 ))
while [ "$(date +%s)" -lt "$END" ]; do
  LEFT=$(( END - $(date +%s) ))
  echo "$(date -u +%FT%TZ) starting run-all for ${LEFT}s" >> data/allmarkets_run.log
  ARB_DB=data/allmarkets.db ARB_LEDGER=data/allmarkets_ledger.db TRADING_MODE=paper \
    .venv/bin/arb run-all --paper --duration "$LEFT" >> data/allmarkets_run.log 2>&1
  echo "$(date -u +%FT%TZ) run-all exited with $?" >> data/allmarkets_run.log
  sleep 10
done
