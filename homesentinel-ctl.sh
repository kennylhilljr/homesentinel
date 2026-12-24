#!/bin/bash
# HomeSentinel service controller
# Usage: homesentinel-ctl.sh [status|start|stop|restart]
#
# The launch agents restart after any exit, so stop unloads them. They stay
# stopped until start, or until the next login.

BACKEND_LABEL="com.homesentinel.backend"
WATCHDOG_LABEL="com.homesentinel.watchdog"
FRONTEND_LABEL="com.homesentinel.frontend"  # dev server of earlier installs
AGENT_ROOT="$HOME/Library/LaunchAgents"
USER_DOMAIN="gui/$(id -u)"

loaded() {
    launchctl print "$USER_DOMAIN/$1" >/dev/null 2>&1
}

check_backend() {
    local code
    code=$(curl -sk -m 5 https://localhost:8443/api/health -o /dev/null -w "%{http_code}" 2>/dev/null)
    [ "$code" = "200" ] || code=$(curl -s -m 5 http://localhost:8443/api/health -o /dev/null -w "%{http_code}" 2>/dev/null)
    echo "$code"
}

check_dashboard() {
    curl -s -m 5 http://localhost:2026 -o /dev/null -w "%{http_code}" 2>/dev/null
}

status() {
    echo "=== HomeSentinel Status ==="

    if [ "$(check_backend)" = "200" ]; then
        echo "Backend:   ✓ running (PID $(lsof -ti:8443 -sTCP:LISTEN 2>/dev/null), port 8443)"
    else
        echo "Backend:   ✗ down"
    fi
    if [ "$(check_dashboard)" = "200" ]; then
        echo "Dashboard: ✓ http://localhost:2026"
    else
        echo "Dashboard: ✗ down"
    fi

    echo ""
    echo "LaunchAgents:"
    echo "  Backend:  $(loaded "$BACKEND_LABEL" && echo '✓ loaded' || echo '✗ not loaded')"
    echo "  Watchdog: $(loaded "$WATCHDOG_LABEL" && echo '✓ loaded' || echo '✗ not loaded')"
}

load() {
    local plist="$AGENT_ROOT/$1.plist"
    [ -f "$plist" ] || return 0
    # bootout returns before the service is gone, so bootstrap may need a few tries.
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        loaded "$1" && return 0
        launchctl bootstrap "$USER_DOMAIN" "$plist" 2>/dev/null && return 0
        sleep 1
    done
    echo "Could not load $1" >&2
    return 1
}

unload() {
    launchctl bootout "$USER_DOMAIN/$1" 2>/dev/null
    for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
        loaded "$1" || return 0
        sleep 1
    done
    echo "Could not stop $1" >&2
    return 1
}

start() {
    echo "Starting HomeSentinel..."
    load "$BACKEND_LABEL" || return 1
    load "$FRONTEND_LABEL"
    load "$WATCHDOG_LABEL"

    echo "Waiting for services..."
    for _ in $(seq 1 30); do
        [ "$(check_backend)" = "200" ] && [ "$(check_dashboard)" = "200" ] && break
        sleep 2
    done
    status
}

stop() {
    echo "Stopping HomeSentinel..."
    # The watchdog goes first so that it cannot act on a backend that is stopping.
    unload "$WATCHDOG_LABEL"
    unload "$FRONTEND_LABEL"
    unload "$BACKEND_LABEL"
    status
}

restart() {
    stop
    start
}

case "${1:-status}" in
    status)  status ;;
    start)   start ;;
    stop)    stop ;;
    restart) restart ;;
    *)       echo "Usage: $0 [status|start|stop|restart]" ;;
esac
