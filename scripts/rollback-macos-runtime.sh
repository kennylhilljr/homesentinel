#!/bin/bash
set -euo pipefail

RUNTIME_ROOT="$HOME/Library/Application Support/HomeSentinel"
AGENT_ROOT="$HOME/Library/LaunchAgents"
BACKUP_POINTER="$RUNTIME_ROOT/latest-plist-backup"
BACKEND_LABEL="com.homesentinel.backend"
FRONTEND_LABEL="com.homesentinel.frontend"
BACKEND_PLIST_NAME="com.homesentinel.backend.plist"
FRONTEND_PLIST_NAME="com.homesentinel.frontend.plist"
BACKEND_PLIST="$AGENT_ROOT/$BACKEND_PLIST_NAME"
FRONTEND_PLIST="$AGENT_ROOT/$FRONTEND_PLIST_NAME"
WATCHDOG_LABEL="com.homesentinel.watchdog"
WATCHDOG_PLIST_NAME="com.homesentinel.watchdog.plist"
USER_DOMAIN="gui/$(id -u)"

if [ ! -f "$BACKUP_POINTER" ]; then
	echo "No plist-backups pointer found; refusing to guess a restore source." >&2
	exit 1
fi

BACKUP_ROOT="$(head -n 1 "$BACKUP_POINTER")"
if [ ! -d "$BACKUP_ROOT" ]; then
	echo "Launch-agent backup is missing: $BACKUP_ROOT" >&2
	exit 1
fi

# bootout returns before the service is gone, so an immediate bootstrap can fail.
bootstrap_agent() {
	for _ in 1 2 3 4 5 6 7 8 9; do
		launchctl bootstrap "$USER_DOMAIN" "$1" 2>/dev/null && return 0
		sleep 1
	done
	launchctl bootstrap "$USER_DOMAIN" "$1"
}

# Unload an agent and wait until it has really stopped.
stop_agent() {
	launchctl bootout "$USER_DOMAIN/$1" 2>/dev/null || true
	for _ in $(seq 1 30); do
		launchctl print "$USER_DOMAIN/$1" >/dev/null 2>&1 || return 0
		sleep 1
	done
	echo "Could not stop $1; nothing was rolled back." >&2
	echo "Start the installed version with: homesentinel-ctl.sh start" >&2
	return 1
}

stop_agent "$WATCHDOG_LABEL"
stop_agent "$BACKEND_LABEL"
stop_agent "$FRONTEND_LABEL"

# The program goes back together with the agents that belong to it.
for part in app venv; do
	if [ -e "$BACKUP_ROOT/$part" ]; then
		if [ -e "$RUNTIME_ROOT/$part" ]; then
			mv "$RUNTIME_ROOT/$part" "$BACKUP_ROOT/$part.rolled-back"
		fi
		mv "$BACKUP_ROOT/$part" "$RUNTIME_ROOT/$part"
	fi
done

failed=0

for name in "$BACKEND_PLIST_NAME" "$FRONTEND_PLIST_NAME" "$WATCHDOG_PLIST_NAME"; do
	if [ -f "$BACKUP_ROOT/$name" ]; then
		cp -p "$BACKUP_ROOT/$name" "$AGENT_ROOT/$name"
		plutil -lint "$AGENT_ROOT/$name" || failed=1
		# The other agents still get their turn when one fails.
		bootstrap_agent "$AGENT_ROOT/$name" || failed=1
	else
		# The install added this agent, so reversing the install removes it.
		rm -f "$AGENT_ROOT/$name"
	fi
done

echo "Previous HomeSentinel launch agents restored from: $BACKUP_ROOT"
echo "That folder also keeps the version that was rolled back, and a copy of the database"
echo "from before the install. The database in use was not rolled back."
if [ "$failed" -ne 0 ]; then
	echo "Not every launch agent could be loaded." >&2
fi
exit "$failed"
