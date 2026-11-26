#!/bin/bash
# Keeps jobs current: every INTERVAL_HOURS, scrape every source, then score what's new.
#   ./auto_update.sh                  # scrape now, then every 12 hours
#   SKIP_FIRST_SCRAPE=1 ./auto_update.sh   # score now, first scrape in 12 hours
# Stop: kill the process (its PID is in logs/auto_update.lock/pid).
#
# Primary AI (Gemini or Claude) scores high-priority jobs. The local model (~13 GB of RAM) scores
# the rest in small batches, and on macOS pauses while memory pressure is elevated.
cd "$(dirname "$0")"
INTERVAL_HOURS="${INTERVAL_HOURS:-12}"
BATCH="${BATCH:-40}"                      # local jobs per batch, about 6 minutes
LOCK="logs/auto_update.lock"
LOG="logs/auto_update.log"
OLLAMA="${OLLAMA_URL:-http://localhost:11434}"

if ! mkdir "$LOCK" 2>/dev/null; then
  echo "already running (PID $(cat "$LOCK/pid" 2>/dev/null); remove $LOCK if not)"; exit 0
fi
echo $$ > "$LOCK/pid"
trap 'unload_model; rm -rf "$LOCK"' EXIT
trap 'exit 0' TERM INT

say() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }

# 1 = normal, 2 = warning, 4 = critical
memory_ok() { [ "$(sysctl -n kern.memorystatus_vm_pressure_level)" = "1" ]; }

unload_model() {
  local model
  model=$(.venv/bin/python -c "from seek_and_employ.config import load_settings; print(load_settings()['scoring']['local']['model'])" 2>/dev/null)
  [ -n "$model" ] && curl -s -m 10 "$OLLAMA/api/generate" -d "{\"model\":\"$model\",\"keep_alive\":0}" >/dev/null
}

local_pending=""
score_local() {
  local_pending=1
  while true; do
    if ! memory_ok; then
      say "local: memory pressure isn't normal; pausing, will check again in 30 minutes"
      unload_model
      return
    fi
    out=$(caffeinate -i .venv/bin/python run_daily.py --score-only --lane local --limit "$BATCH" 2>&1 | tee -a "$LOG")
    if echo "$out" | grep -qE "nothing to score|'queued': 0"; then
      say "local: queue empty"
      local_pending=""
      unload_model
      return
    fi
    if echo "$out" | grep -qE "stopping the local lane|'scored': 0,"; then
      say "local: scoring failed (is Ollama running?); will try again in 30 minutes"
      return
    fi
  done
}

first=1
while true; do
  if [ -z "$SKIP_FIRST_SCRAPE" ] || [ $first = 0 ]; then
    say "scrape: starting"
    caffeinate -i .venv/bin/python run_daily.py --scrape-only >> "$LOG" 2>&1
    say "scrape: done"
  fi
  first=0
  say "primary: scoring high-priority jobs"
  ./score_until_done.sh primary >> "$LOG" 2>&1
  say "local: scoring the rest while memory allows"
  score_local
  say "next scrape around $(date -v+"${INTERVAL_HOURS}"H '+%a %H:%M')"
  # Wall-clock deadline, so time the Mac spends asleep counts.
  next=$(( $(date +%s) + INTERVAL_HOURS * 3600 ))
  while [ "$(date +%s)" -lt "$next" ]; do
    sleep 1800 &
    wait $!
    if [ -n "$local_pending" ] && memory_ok; then
      say "local: memory is back to normal; resuming"
      score_local
    fi
  done
done
