#!/bin/bash
# Darnahi daily check. Cron: 0 6 * * *
#  1. Starts the real app (port 3001) with darna_launch.sh if it is not answering.
#  2. Runs harnesses/e2e_check.py on an isolated throwaway instance with synthetic records
#     (never the real data/), including a one-use encrypted share link.
#  3. If anything failed or warned, asks Claude to fix app bugs (no commit, no push) and re-check.
#     Skipped while earlier fixes are still uncommitted, so changes never pile up unreviewed.
#  4. Deletes old test data: leftover temporary instances and reports older than 14 days.
# Usage: run_daily.sh [--no-fix]
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
PROJECT_DIR="$(cd "$(dirname "$0")/../.." 2>/dev/null && pwd)"
cd "$PROJECT_DIR" 2>/dev/null || { echo "[$(date '+%F %T')] Cannot access $PROJECT_DIR (drive not mounted?)"; exit 1; }

STAMP="$(date +%F_%H%M)"
REPORTS="$PROJECT_DIR/harnesses/reports"
REPORT_DIR="$REPORTS/$STAMP"
mkdir -p "$REPORT_DIR"
exec >> "$REPORTS/daily_$(date +%F).log" 2>&1
exec 9>"/tmp/darnahi_daily.lock"
flock -n 9 || { echo "[$(date '+%F %T')] Another run holds the lock, skipping."; exit 0; }
log() { echo "[$(date '+%F %T')] $*"; }
PY="$PROJECT_DIR/.venv/bin/python"

cleanup() {
    # Old test data: crashed temporary instances, share archives, and reports older than 14 days.
    find "${TMPDIR:-/tmp}" -maxdepth 1 -name 'darnahi-e2e-*' -mmin +60 -exec rm -rf {} + 2>/dev/null
    find "$REPORTS" -mindepth 1 -maxdepth 1 -mtime +14 -exec rm -rf {} + 2>/dev/null
    log "cleanup done"
}
trap cleanup EXIT

# 1. Real app: start it if it is off.
status=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:3001/login)
if [ "$status" = "200" ]; then
    log "app: already running on :3001"
    echo "already running" > "$REPORT_DIR/app_status.txt"
else
    log "app: not answering (HTTP $status), starting darna_launch.sh"
    setsid nohup ./darna_launch.sh < /dev/null >> "$REPORTS/launcher.log" 2>&1 &
    for _ in $(seq 1 60); do
        sleep 5
        status=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:3001/login)
        [ "$status" = "200" ] && break
    done
    if [ "$status" = "200" ]; then
        log "app: started"; echo "started by daily check" > "$REPORT_DIR/app_status.txt"
    else
        log "app: FAILED to start (HTTP $status), see $REPORTS/launcher.log"
        { echo "FAILED to start (HTTP $status). Last launcher output:"; tail -40 "$REPORTS/launcher.log"; } \
            > "$REPORT_DIR/app_status.txt"
    fi
fi

# 2. End-to-end check on an isolated instance.
log "e2e: starting"
"$PY" harnesses/e2e_check.py --live-share --report-dir "$REPORT_DIR"
e2e=$?
log "e2e: exit $e2e"
grep -q "FAILED to start" "$REPORT_DIR/app_status.txt" && e2e=1
needs_work=$(grep -cE '"status": "(fail|warn)"' "$REPORT_DIR/report.json" 2>/dev/null || echo 0)

# 3. Fix what the check found.
if [ "$1" = "--no-fix" ] || { [ "$e2e" = "0" ] && [ "$needs_work" = "0" ]; }; then
    log "fix: nothing to do"; exit "$e2e"
fi
if [ -n "$(git status --porcelain -- . ':!harnesses/reports')" ]; then
    log "fix: skipped, earlier changes are uncommitted and await review (git status)"
    echo "Fixes skipped: earlier changes await review." >> "$REPORT_DIR/report.md"
    exit "$e2e"
fi

PROMPT="You are maintaining Darnahi, a self-hosted, phone-first health record app (Flask, Python 3.10 venv).
Goal: people store records on their own server, get meaningful insights from them, and share encrypted
records seamlessly. Read harnesses/cron/GOALS.md first.

Today's end-to-end check report is $REPORT_DIR/report.md (details in report.json, server log in server.log,
phone screenshots in phone/, real app status in app_status.txt). Fix the root causes of failures first,
then warnings, in the app code. Rules:
- Keep fixes small and focused. Follow the existing code style. Keep Python 3.10 compatible.
- Do not weaken, skip or delete checks in harnesses/e2e_check.py to make them pass. You may add checks.
- Never read or modify data/, instance/ or any real health records. Use only harnesses/samples.
- Re-run: .venv/bin/python harnesses/e2e_check.py --report-dir $REPORT_DIR/after-fix
- Do not commit, push, install packages, or restart the real app on port 3001.
Finally write $REPORT_DIR/fixes.md: each problem, root cause, the change (file:line), and the re-check
result; list anything you could not fix and why, and one or two proposed improvements toward the goal."

ALLOWED='Read,Edit,Write,Glob,Grep,Bash(.venv/bin/python *),Bash(git status*),Bash(git diff*),Bash(git log*),Bash(ls *),Bash(cat *),Bash(head *),Bash(tail *),Bash(grep *),Bash(find *),Bash(pdftotext *),Bash(tesseract *)'
for attempt in 1 2 3; do
    log "fix: starting Claude (attempt $attempt/3)"
    out=$(claude -p "$PROMPT" --permission-mode acceptEdits --allowedTools "$ALLOWED" 2>&1); code=$?
    echo "$out" | tail -60
    [ $code -eq 0 ] && { log "fix: finished; review with git diff"; exit "$e2e"; }
    if echo "$out" | grep -qiE "rate limit|usage limit|429|limit reached|overloaded"; then
        log "fix: usage limit hit, sleeping 1h"; sleep 3600
    else
        log "fix: FAILED exit $code"; exit 1
    fi
done
exit 1
