#!/bin/bash
set -euo pipefail

SERVICE="${1:-}"
ACTION="${2:-}"
USER_DOMAIN="gui/$(id -u)"

case "$SERVICE" in
  backend|frontend) LABEL="com.homesentinel.$SERVICE" ;;
  *) echo "Service is not allowlisted" >&2; exit 64 ;;
esac

case "$ACTION" in
  restart|stop) ;;
  *) echo "Action is not allowlisted" >&2; exit 64 ;;
esac

# Without its own agent the dashboard is part of the backend.
if [ "$SERVICE" = "frontend" ] && [ ! -f "$HOME/Library/LaunchAgents/$LABEL.plist" ]; then
  if [ "$ACTION" = "stop" ]; then
    echo "The dashboard is served by the backend; stop the backend instead." >&2
    exit 64
  fi
  LABEL="com.homesentinel.backend"
fi

if [ "$ACTION" = "restart" ]; then
  launchctl kickstart -k "$USER_DOMAIN/$LABEL"
else
  # Return the HTTP response before stopping the service that handled it.
  (
    sleep 1
    launchctl bootout "$USER_DOMAIN/$LABEL" 2>/dev/null || true
  ) >/dev/null 2>&1 &
fi
