#!/bin/bash
# Full setup for development: certificates if there are none, then dependencies and start.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f backend/certs/cert.pem ] || [ ! -f backend/certs/key.pem ]; then
	bash scripts/gen-cert.sh
fi

exec bash start-dev.sh
