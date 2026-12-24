#!/bin/bash
# Run by launchd every INTERVAL seconds. Restarts a backend that is running but has
# not answered MAX_FAILURES times in a row, and keeps the launchd logs small.
# A backend that exits is restarted by launchd itself; a stopped one is left alone.
set -u

LABEL="com.homesentinel.backend"
DOMAIN="gui/$(id -u)"
STATE_FILE="$HOME/Library/Application Support/HomeSentinel/watchdog.state"
LOG_ROOT="$HOME/Library/Logs/HomeSentinel"
PORT="${BACKEND_PORT:-8443}"
UI_PORT="${HOMESENTINEL_UI_PORT:-2026}"
INTERVAL=30
MAX_FAILURES=3
START_GRACE=90
MAX_LOG_BYTES=$((5 * 1024 * 1024))

# launchd holds these files open, so copy and truncate instead of renaming.
for log in "$LOG_ROOT"/*.log; do
	[ -f "$log" ] || continue
	if [ "$(($(wc -c <"$log")))" -gt "$MAX_LOG_BYTES" ]; then
		cp "$log" "$log.1" && : >"$log"
	fi
done

pid="$(launchctl print "$DOMAIN/$LABEL" 2>/dev/null | awk '$1 == "pid" && $2 == "=" {print $3; exit}')"
if [ -z "$pid" ]; then
	rm -f "$STATE_FILE"
	exit 0
fi

now="$(date +%s)"
last=0 failures=0 seen_pid="" since="$now"
[ -f "$STATE_FILE" ] && read -r last failures seen_pid since <"$STATE_FILE"

# A new process is still starting. A long gap since the last run means the Mac slept.
if [ "$pid" != "$seen_pid" ] || [ $((now - last)) -gt $((3 * INTERVAL)) ]; then
	since="$now" failures=0
fi

healthy() {
	curl -ksf -m 10 -o /dev/null "https://127.0.0.1:$PORT/api/health" ||
		curl -sf -m 10 -o /dev/null "http://127.0.0.1:$PORT/api/health" ||
		curl -sf -m 10 -o /dev/null "http://127.0.0.1:$UI_PORT/api/health"
}

if healthy; then
	failures=0
elif [ $((now - since)) -ge "$START_GRACE" ]; then
	failures=$((failures + 1))
	if [ "$failures" -ge "$MAX_FAILURES" ]; then
		echo "$(date '+%Y-%m-%d %H:%M:%S') backend did not answer $failures times in a row, restarting"
		launchctl kickstart -k "$DOMAIN/$LABEL"
		failures=0
	fi
fi

printf '%s %s %s %s\n' "$now" "$failures" "$pid" "$since" >"$STATE_FILE"
