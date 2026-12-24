#!/bin/bash
# Usage: install-macos-runtime.sh [--import-state FOLDER]
#   --import-state takes the database, credential key and certificates from another
#   HomeSentinel folder. It refuses to replace a database that is already installed.
#
# The new version is built next to the installed one, which keeps running until the
# build is done. The replaced program is kept with its launch agents for a rollback.
set -euo pipefail

IMPORT_FROM=""
if [ "${1:-}" = "--import-state" ] && [ -n "${2:-}" ]; then
	IMPORT_FROM="$2"
elif [ "$#" -ne 0 ]; then
	echo "Usage: $0 [--import-state FOLDER]" >&2
	exit 64
fi

SOURCE_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUNTIME_ROOT="$HOME/Library/Application Support/HomeSentinel"
APP_ROOT="$RUNTIME_ROOT/app"
VENV_ROOT="$RUNTIME_ROOT/venv"
APP_NEW="$RUNTIME_ROOT/app.new"
VENV_NEW="$RUNTIME_ROOT/venv.new"
AGENTS_NEW="$RUNTIME_ROOT/agents.new"
DATA_ROOT="$RUNTIME_ROOT/data"
DATABASE_PATH="$RUNTIME_ROOT/data/homesentinel.db"
LOG_ROOT="$HOME/Library/Logs/HomeSentinel"
AGENT_ROOT="$HOME/Library/LaunchAgents"
BACKUP_ROOT="$RUNTIME_ROOT/plist-backups/$(date +%Y%m%d-%H%M%S)-$$"
BACKEND_LABEL="com.homesentinel.backend"
WATCHDOG_LABEL="com.homesentinel.watchdog"
# The Vite dev server of earlier installs; the backend now serves the dashboard.
FRONTEND_LABEL="com.homesentinel.frontend"
BACKEND_PLIST="$AGENT_ROOT/$BACKEND_LABEL.plist"
WATCHDOG_PLIST="$AGENT_ROOT/$WATCHDOG_LABEL.plist"
FRONTEND_PLIST="$AGENT_ROOT/$FRONTEND_LABEL.plist"
UI_PORT=2026
USER_DOMAIN="gui/$(id -u)"

# An earlier choice is kept unless this run passes another one.
if [ -z "${HIBOOST_ENABLED:-}" ] && [ -f "$BACKEND_PLIST" ]; then
	HIBOOST_ENABLED="$(sed -n 's:.*<key>HIBOOST_ENABLED</key><string>\([a-z]*\)</string>.*:\1:p' "$BACKEND_PLIST")"
fi
HIBOOST_ENABLED="${HIBOOST_ENABLED:-true}"
case "$HIBOOST_ENABLED" in
true | false) ;;
*)
	echo "HIBOOST_ENABLED must be true or false" >&2
	exit 64
	;;
esac

# Same for the ping limit, in milliseconds, under which the Mac counts as home.
if [ -z "${HOME_LATENCY_MS:-}" ] && saved="$(plutil -extract EnvironmentVariables.HOME_LATENCY_MS raw "$BACKEND_PLIST" 2>/dev/null)"; then
	HOME_LATENCY_MS="$saved"
fi
HOME_LATENCY_MS="${HOME_LATENCY_MS:-3}"
if ! [[ "$HOME_LATENCY_MS" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
	echo "HOME_LATENCY_MS must be a number" >&2
	exit 64
fi

PYTHON_BIN="${PYTHON_BIN:-$(command -v python3.11 || command -v python3)}"
NODE_BIN="${NODE_BIN:-$(command -v node)}"

python_is_supported() {
	"$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'
}

if ! python_is_supported "$PYTHON_BIN"; then
	echo "Python 3.11 or newer is required (PYTHON_BIN=${PYTHON_BIN:-unset} is missing or older)." >&2
	exit 1
fi

if [ -n "$IMPORT_FROM" ]; then
	"$PYTHON_BIN" "$SOURCE_ROOT/scripts/macos_state.py" import "$IMPORT_FROM" "$DATA_ROOT"
fi

# Says what to do when the script stops early.
RECOVER="The installed version was not changed."
trap '[ "$?" -eq 0 ] || echo "Install failed. $RECOVER" >&2' EXIT

mkdir -p "$DATA_ROOT" "$LOG_ROOT" "$AGENT_ROOT" "$APP_NEW" "$AGENTS_NEW"
chmod 700 "$DATA_ROOT"

rsync -a --delete \
	--exclude='.git/' \
	--exclude='.venv*/' \
	--exclude='node_modules/' \
	--exclude='backend/homesentinel.db*' \
	--exclude='.credential_key' \
	--exclude='backend/certs/' \
	--exclude='backend/logs/' \
	--exclude='frontend/build/' \
	"$SOURCE_ROOT/" "$APP_NEW/"

"$PYTHON_BIN" -m venv "$VENV_NEW" --clear
"$VENV_NEW/bin/python" -m pip install -r "$APP_NEW/backend/requirements.txt"
npm_in_frontend() {
	(cd "$APP_NEW/frontend" && PATH="$(dirname "$NODE_BIN"):$PATH" "$NODE_BIN" "$(dirname "$NODE_BIN")/npm" "$@")
}
npm_in_frontend ci
npm_in_frontend run build

cat >"$AGENTS_NEW/$BACKEND_LABEL.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$BACKEND_LABEL</string>
  <key>ProgramArguments</key><array>
    <string>$VENV_ROOT/bin/python</string>
    <string>$APP_ROOT/backend/main.py</string>
  </array>
  <key>WorkingDirectory</key><string>$APP_ROOT/backend</string>
  <key>EnvironmentVariables</key><dict>
    <key>DB_PATH</key><string>$DATABASE_PATH</string>
    <key>HOMESENTINEL_UI_PORT</key><string>$UI_PORT</string>
    <key>HIBOOST_ENABLED</key><string>$HIBOOST_ENABLED</string>
    <key>HOME_LATENCY_MS</key><string>$HOME_LATENCY_MS</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
    <key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$LOG_ROOT/backend.stdout.log</string>
  <key>StandardErrorPath</key><string>$LOG_ROOT/backend.stderr.log</string>
</dict></plist>
EOF

cat >"$AGENTS_NEW/$WATCHDOG_LABEL.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$WATCHDOG_LABEL</string>
  <key>ProgramArguments</key><array>
    <string>/bin/bash</string>
    <string>$APP_ROOT/scripts/watchdog.sh</string>
  </array>
  <key>EnvironmentVariables</key><dict>
    <key>HOMESENTINEL_UI_PORT</key><string>$UI_PORT</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$LOG_ROOT/watchdog.log</string>
  <key>StandardErrorPath</key><string>$LOG_ROOT/watchdog.log</string>
</dict></plist>
EOF

plutil -lint "$AGENTS_NEW/$BACKEND_LABEL.plist" "$AGENTS_NEW/$WATCHDOG_LABEL.plist"

# Unload an agent and wait until it has really stopped.
stop_agent() {
	launchctl bootout "$USER_DOMAIN/$1" 2>/dev/null || true
	for _ in $(seq 1 30); do
		launchctl print "$USER_DOMAIN/$1" >/dev/null 2>&1 || return 0
		sleep 1
	done
	echo "Could not stop $1" >&2
	return 1
}

bootstrap_agent() {
	for _ in 1 2 3 4 5 6 7 8 9; do
		launchctl bootstrap "$USER_DOMAIN" "$1" 2>/dev/null && return 0
		sleep 1
	done
	launchctl bootstrap "$USER_DOMAIN" "$1"
}

healthy() {
	curl -ksf -m 5 -o /dev/null "https://127.0.0.1:8443/api/health" ||
		curl -sf -m 5 -o /dev/null "http://127.0.0.1:8443/api/health" ||
		curl -sf -m 5 -o /dev/null "http://127.0.0.1:$UI_PORT/api/health"
}

wait_until_healthy() {
	for _ in $(seq 1 45); do
		healthy && return 0
		sleep 2
	done
	echo "The new version does not answer. Its log: $LOG_ROOT/backend.stderr.log" >&2
	return 1
}

# The watchdog goes first and comes back last.
RECOVER="The installed version was not changed. Start it with: $SOURCE_ROOT/homesentinel-ctl.sh start"
stop_agent "$WATCHDOG_LABEL"
stop_agent "$FRONTEND_LABEL"
stop_agent "$BACKEND_LABEL"

# State belongs in the data folder, where an upgrade cannot replace it.
"$PYTHON_BIN" "$SOURCE_ROOT/scripts/macos_state.py" adopt \
	"$DATA_ROOT" "$APP_ROOT/backend" "$SOURCE_ROOT/backend"

mkdir -p "$BACKUP_ROOT"
chmod 700 "$BACKUP_ROOT"
"$PYTHON_BIN" "$SOURCE_ROOT/scripts/macos_state.py" backup "$DATA_ROOT" "$BACKUP_ROOT"
for plist in "$BACKEND_PLIST" "$FRONTEND_PLIST" "$WATCHDOG_PLIST"; do
	if [ -f "$plist" ]; then
		cp -p "$plist" "$BACKUP_ROOT/"
	fi
done
# What an earlier version kept in its own folder is carried over as well.
for state in "$APP_ROOT/backend/"{.credential_key,certs,logs,homesentinel.db*}; do
	if [ -e "$state" ]; then
		rsync -a "$state" "$APP_NEW/backend/"
	fi
done

RECOVER="Go back to the previous version with: $SOURCE_ROOT/scripts/rollback-macos-runtime.sh"
printf '%s\n' "$BACKUP_ROOT" >"$RUNTIME_ROOT/latest-plist-backup"
if [ -e "$APP_ROOT" ]; then mv "$APP_ROOT" "$BACKUP_ROOT/app"; fi
if [ -e "$VENV_ROOT" ]; then mv "$VENV_ROOT" "$BACKUP_ROOT/venv"; fi
mv "$APP_NEW" "$APP_ROOT"
mv "$VENV_NEW" "$VENV_ROOT"
mv "$AGENTS_NEW/$BACKEND_LABEL.plist" "$BACKEND_PLIST"
mv "$AGENTS_NEW/$WATCHDOG_LABEL.plist" "$WATCHDOG_PLIST"
rm -f "$FRONTEND_PLIST"

started=true
bootstrap_agent "$BACKEND_PLIST" || started=false
bootstrap_agent "$WATCHDOG_PLIST" || started=false
[ "$started" = true ]
wait_until_healthy

echo "HomeSentinel runtime installed at: $RUNTIME_ROOT"
echo "Dashboard: http://localhost:$UI_PORT"
echo "Previous version, launch agents and a copy of the database: $BACKUP_ROOT"
echo "Rollback with: $SOURCE_ROOT/scripts/rollback-macos-runtime.sh"
