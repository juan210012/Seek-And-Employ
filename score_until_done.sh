#!/bin/bash
# Scores every unscored job in a lane until none are left.
#   ./score_until_done.sh           # all lanes
#   ./score_until_done.sh primary   # high/medium (Gemini or Claude)
#   ./score_until_done.sh local     # low (local model in Ollama)
# Retries after 15 minutes if an AI rate/usage limit is hit.
# One copy per lane runs at a time.
cd "$(dirname "$0")"
LANE="${1:-all}"
LOCK="logs/score_until_done_${LANE}.lock"
ARGS=(--score-only --limit 5000)
[ "$LANE" != "all" ] && ARGS+=(--lane "$LANE")
if ! mkdir "$LOCK" 2>/dev/null; then
  echo "already running (remove $LOCK if not)"; exit 0
fi
trap 'rmdir "$LOCK"' EXIT
LOG="logs/score_until_done_${LANE}.log"
while true; do
  out=$(caffeinate -i .venv/bin/python run_daily.py "${ARGS[@]}" 2>&1 | tee -a "$LOG")
  if echo "$out" | grep -q "usage limit reached"; then
    echo "$(date +%T) usage limit hit; retrying in 15 minutes" | tee -a "$LOG"
    sleep 900
  elif echo "$out" | grep -qE "nothing to score|'queued': 0"; then
    echo "$(date +%T) done" | tee -a "$LOG"
    break
  elif echo "$out" | grep -qE "scoring failed|'scored': 0,"; then
    echo "$(date +%T) scoring failed; stopping" | tee -a "$LOG"
    break
  fi
done
