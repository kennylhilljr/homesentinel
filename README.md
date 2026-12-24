# HomeSentinel

![Python 3.11+](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![React 19](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![FastAPI](https://img.shields.io/badge/FastAPI-0.162-009688?logo=fastapi&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

HomeSentinel is a self-hosted dashboard for one home network. It finds the devices on your LAN with ARP scans, then adds what your other gear knows about them: TP-Link Deco mesh nodes, a Chester 5G cellular router, a HiBoost signal booster and an Alarm.com security system. Everything shows up in one React dashboard that updates live over Server-Sent Events (SSE).

It is built for a single household or home lab, run by the person who owns the network. It is a personal project, not a hosted service.

## Status

- The backend (FastAPI, Python 3.11 or newer) and the frontend (React 19, Vite 8) are both in active use. Recent commits are mostly dependency updates and Deco WiFi work.
- CI (`.github/workflows/ci.yml`) runs three jobs on pushes and pull requests to `main`: backend lint, tests and `pip-audit` on Python 3.11; frontend `npm audit`, tests and build on Node 22; and a Docker build with a smoke test.
- The repository has no licence file. The earlier README called the project "Proprietary", but no licence text backs that up. Treat the code as all rights reserved until the owner adds one.

## What it does

| Area | What you get |
|------|--------------|
| Device discovery | ARP scan of `NETWORK_SUBNET`, merged with the Deco client list and the Chester router's neighbour table, vendor lookup from the IEEE OUI database, device events and alerts |
| TP-Link Deco | Mesh node list, topology graph, per-node clients, WiFi band info |
| Chester 5G router | Cellular signal metrics (RSRP, RSRQ, SINR), WAN status, scheduled speed tests over SSH |
| HiBoost | RF parameters polled on an interval, with history charts. On by default; `HIBOOST_ENABLED=false` turns it off |
| Alarm.com | Read-only partition status, sensors and locks, 2FA with a persisted cookie |
| Network health | Daily digest, composite health score, local service monitor (uses `lsof`) |

## Architecture

```mermaid
graph TB
    subgraph Browser["Web browser"]
        FE["React 19 + Vite 8<br/>Dashboard"]
    end

    subgraph Backend["FastAPI backend (HTTPS :8443)"]
        API["REST API<br/>11 route modules"]
        SSE["SSE push<br/>Real-time events"]
        Scheduler["Background schedulers<br/>Polling, speed test, HiBoost, retention"]
        DB[("SQLite<br/>WAL mode<br/>19 migrations")]
    end

    subgraph Integrations["Device integrations"]
        Deco["TP-Link Deco"]
        Chester["Chester 5G"]
        HiBoost["HiBoost"]
        AlarmCom["Alarm.com"]
    end

    FE -->|REST| API
    FE -->|EventSource| SSE
    API --> DB
    Scheduler --> DB
    API --> Deco
    API --> Chester
    API --> HiBoost
    API --> AlarmCom
```

Each scan cycle works like this:

```mermaid
sequenceDiagram
    participant Scheduler as Polling scheduler
    participant Scanner as Device scanner
    participant Deco as Deco client
    participant Chester as Chester router
    participant DB as SQLite
    participant SSE as SSE bus
    participant Browser as Dashboard

    Scheduler->>Scanner: scan and update
    Scanner->>Scanner: ARP scan of NETWORK_SUBNET
    Scanner->>Deco: get client list
    Deco-->>Scanner: online and offline clients
    Scanner->>Chester: read neighbour table over SSH
    Chester-->>Scanner: online neighbours
    Scanner->>Scanner: merge the results
    Scanner->>DB: upsert devices, record state changes
    Scanner->>SSE: broadcast updates
    SSE-->>Browser: EventSource message
```

Credentials that you enter in the Settings page are encrypted at rest with a Fernet key (`CREDENTIAL_KEY`, generated on first run if you do not set it).

The database holds these tables, created by `backend/migrations/`: `network_devices`, `device_events`, `device_alerts`, `device_groups`, `device_group_members`, `app_settings`, `polling_config`, `speed_tests`, `speed_insights`, `hiboost_history`, `alexa_devices`, `alexa_device_links`, `alarm_com_devices`, `local_service_samples` and `local_service_events`. The two `alexa_` tables are left from a removed integration; nothing reads them.

## Requirements

- Python 3.11 or newer. The Docker image uses 3.11, and `start-dev.sh` refuses older versions.
- Node.js `^22.22.2 || ^24.15.0 || >=26.0.0` (the `engines` field in `frontend/package.json`).
- OpenSSL, to generate the self-signed HTTPS certificates.
- `arp-scan`, `nmap` and `arp` on the host for LAN discovery when you run the backend directly. The Docker image installs them, but on Docker's default bridge network they only see the container network.
- Docker and Docker Compose, optional.
- SSH access to the Chester router, if you have one. Device discovery reads its neighbour table that way. Speed tests also need the Ookla `speedtest` CLI on it (firmware 2.4.0 or newer).

## Quick start

Local development, backend and frontend together:

```bash
git clone https://github.com/kennylhilljr/homesentinel.git
cd homesentinel
bash scripts/gen-cert.sh
./start-dev.sh
```

`start-dev.sh` creates `backend/.venv`, installs the backend and frontend dependencies, then starts both servers. Open:

| Service | URL |
|---------|-----|
| Dashboard (Vite dev server) | http://localhost:2026 |
| Backend API | https://localhost:8443 |
| Health check | https://localhost:8443/api/health |

The backend uses a self-signed certificate, so `curl` needs `-k`.

To run the two halves by hand:

```bash
# Backend
cd backend
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py

# Frontend, in a second terminal
cd frontend
npm install
npm start
```

### Docker

```bash
bash scripts/gen-cert.sh                      # TLS certificates in backend/certs/
export HOMESENTINEL_API_KEY="$(openssl rand -hex 32)"
docker compose up -d
```

Compose publishes the backend on port 8443 and the Vite dev server on `127.0.0.1:2026`. The compose file binds the backend to `0.0.0.0`, so it refuses to start without `HOMESENTINEL_API_KEY` and certificates in `backend/certs/`.

`backend/Dockerfile` builds the dashboard and copies it into the backend image, so `https://<host>:8443/` serves the dashboard over HTTPS. Enter the API key when the dashboard asks. The host's `backend/` folder (SQLite database and `.credential_key`) is mounted into the container.

The container sees only its own network. For LAN discovery, configure the Deco or Chester integration, or run the backend directly on the host. The local service monitor only sees listeners inside the backend container, so it reports the separate frontend container as down.

To run the same smoke test CI runs:

```bash
docker compose build && docker compose up -d --wait
curl -fk https://localhost:8443/api/health && curl -fk https://localhost:8443/ | grep 'id="root"'
docker compose down
```

### Bind address and API key

A direct run binds to `127.0.0.1` and needs no API key. To expose the backend to your LAN or ZeroTier, set `HOMESENTINEL_HOST` (for example `0.0.0.0`) together with `HOMESENTINEL_API_KEY`, and generate certificates with `scripts/gen-cert.sh`. On a non-loopback bind the backend refuses to start without an API key, and it does not fall back to plain HTTP when certificates are missing. `HOMESENTINEL_ALLOW_INSECURE_BIND=1` overrides both checks. Use it only on isolated test networks.

Without an API key, the backend checks where a request comes from, so that a website open in your browser cannot use it. You can open it by IP address, by a name without a dot such as `localhost`, or by a name that ends in `.local`, `.lan` or `.home.arpa`. Any other name, such as a Tailscale or tunnel name, gets a 403 until you add its address to `CORS_ORIGINS` or set an API key. A write from a page on another address is refused in the same way.

With an API key set, the dashboard asks for it the first time an `/api` call returns 401 and keeps it in that browser's `localStorage`. The SSE stream opens with a single-use token (valid 60 seconds) from `POST /api/sse/token`, so the key never appears in a URL. At startup the backend logs its effective modes, never the key.

The Vite dev server serves plain HTTP and listens on `127.0.0.1` only. A non-loopback `HOMESENTINEL_FRONTEND_HOST` is refused unless `HOMESENTINEL_ALLOW_INSECURE_BIND=1` is set. For LAN access, build the dashboard with `scripts/build-deploy.sh` and open it from the backend over HTTPS on port 8443.

### macOS background service

`scripts/install-macos-runtime.sh` installs a launchd runtime under `~/Library/Application Support/HomeSentinel`. It builds the dashboard and starts two agents. During an upgrade the installed version keeps running until the new one is built:

- `com.homesentinel.backend` serves the API on port 8443 and the dashboard at http://localhost:2026. Port 2026 is plain HTTP on 127.0.0.1 only. launchd restarts the backend after any exit.
- `com.homesentinel.watchdog` runs every 30 seconds. It restarts a backend whose `/api/health` has failed three times in a row, and it allows time after a start or a sleep. The check also fails when the database cannot be read or when scans have stopped.

`./homesentinel-ctl.sh [status|start|stop|restart]` controls both. `stop` unloads them, so they stay stopped until `start` or the next login. `scripts/rollback-macos-runtime.sh` reverses the last install.

Each install stops the old version, moves its program and launch agents to a dated folder in `plist-backups`, and puts a copy of the database there. A rollback brings the program and the agents back but leaves the database in use as it is. Nothing removes these folders, so delete old ones when you no longer need them.

The database, credential key and certificates live in the `data` folder of the runtime, and an upgrade does not overwrite them. To bring them over from another HomeSentinel folder on the first install, name that folder (the path below is an example):

```bash
./scripts/install-macos-runtime.sh --import-state "$HOME/homesentinel-old"
```

The import refuses to run if a database is already installed. Logs are in `~/Library/Logs/HomeSentinel`; the watchdog rotates each one at 5 MB and keeps one old copy.

A device that fails to connect twice in a row is skipped for 60 seconds. Deco, Chester and HiBoost requests that fail for that reason answer 503 during that time, and the next call after it tries the device again.

HiBoost is on by default. To install with it off, run `HIBOOST_ENABLED=false ./scripts/install-macos-runtime.sh`. Later installs keep that choice until you pass another value. `HOME_LATENCY_MS` works the same way: it is the gateway ping time, in milliseconds, under which the Mac counts as home (3 by default). Raise it if scans pause while you are at home.

## Configuration

The backend reads settings from its process environment. Nothing loads `.env` for you, so export the variables or set them in your service definition. `.env.example` lists the integration variables as a template. Never commit real values.

| Variable | Default | Purpose |
|----------|---------|---------|
| `BACKEND_PORT` | `8443` | Backend HTTPS port |
| `HOMESENTINEL_HOST` | `127.0.0.1` | Backend bind address |
| `HOMESENTINEL_API_KEY` | empty | Key for `X-API-Key` auth. Empty disables auth. Required on non-loopback binds |
| `HOMESENTINEL_ALLOW_INSECURE_BIND` | empty | Set to `1` to skip the bind safety checks |
| `HOMESENTINEL_UI_PORT` | empty | Also serve the app over plain HTTP on this port, 127.0.0.1 only |
| `HOMESENTINEL_FRONTEND_HOST` | `127.0.0.1` | Vite dev server bind address |
| `HOMESENTINEL_PROXY_TARGET` | `https://localhost:8443` | Backend URL the dev server proxies `/api` to |
| `CORS_ORIGINS` | `http://localhost:2026,https://localhost:8443` | Allowed origins with their scheme, comma separated. Your value replaces the default list |
| `CREDENTIAL_KEY` | generated | Fernet key for credentials at rest |
| `NETWORK_SUBNET` | `192.168.12.0/24` | Subnet for ARP scanning |
| `POLLING_INTERVAL_SECONDS` | empty | Device scan interval. Empty uses the interval saved through the API, `60` at first |
| `SPEEDTEST_INTERVAL_SECONDS` | `1800` | Speed test interval |
| `HIBOOST_ENABLED` | on | `false`, `0`, `no` or `off` removes HiBoost: its screens, API routes, scheduler and polling. Read by the backend; restart it after a change |
| `HIBOOST_POLL_INTERVAL` | `300` | HiBoost polling interval in seconds |
| `RETENTION_DAYS` | `90` | How long events and alerts are kept |
| `RETENTION_CLEANUP_HOUR` | `2` | Hour of day (0 to 23) for cleanup |
| `DB_PATH` | `./backend/homesentinel.db` | SQLite database path |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`. The backend does not start with another value |

Integration variables (names only):

- Deco: `DECO_USERNAME`, `DECO_PASSWORD`, `DECO_MODE` (`cloud` or `local`), `DECO_LOCAL_ENDPOINT` (address of the main Deco on your network, such as `http://192.168.1.1`). Cloud mode needs that address too, for node details and device names. You can save it in the Settings page instead. If both are set, the variable wins when `DECO_USERNAME` and `DECO_PASSWORD` are set too, else the saved address. Without either, no local Deco login is made
- Chester HTTP API: `CHESTER_HOST`, `CHESTER_PORT`, `CHESTER_USERNAME`, `CHESTER_PASSWORD`, `CHESTER_USE_HTTPS`, `CHESTER_VERIFY_SSL`
- Alarm.com: `ALARM_COM_USERNAME`, `ALARM_COM_PASSWORD`
- HiBoost: set credentials in the Settings page; `HIBOOST_ACCOUNT`, `HIBOOST_PASSWORD` and `HIBOOST_API_URL` also exist

Other variables the code reads: `HOME_GATEWAY_IP`, `HOME_LATENCY_MS`, `LOCAL_SERVICE_POLL_INTERVAL_SECONDS`, `HOMESENTINEL_SERVICE_CONTROLS_ENABLED`, `ALARM_COM_2FA_COOKIE`. Their exact behaviour is not documented here.

### Chester SSH for discovery and speed tests

Each scan reads the Chester router's neighbour table over SSH. Speed tests and static DHCP leases use SSH too. All of it needs the router's host key to be pinned first: without a pin, or after the key has changed, the backend sends nothing. Authentication uses a key through paramiko. Set it up once:

```bash
./scripts/setup-chester-ssh-key.sh
```

The script creates `~/.ssh/homesentinel_chester`, installs the public key on the router and pins the router host key in `~/.ssh/homesentinel_known_hosts`. Without a login key, the backend falls back to password auth with `CHESTER_SSH_PASSWORD` (or the Chester admin password).

| Variable | Default | Purpose |
|----------|---------|---------|
| `CHESTER_SSH_HOST` | Chester host, else `192.168.12.1` | Router address |
| `CHESTER_SSH_PORT` | `22` | SSH port |
| `CHESTER_SSH_USERNAME` | `root` | SSH user (the HTTP API uses `admin`) |
| `CHESTER_SSH_KEY` | `~/.ssh/homesentinel_chester` | Private key path |
| `CHESTER_SSH_KEY_PASSPHRASE` | none | Only if the key is encrypted |
| `CHESTER_SSH_KNOWN_HOSTS` | `~/.ssh/homesentinel_known_hosts` | Pinned host key store. Required, also with password auth |
| `CHESTER_SSH_PASSWORD` | Chester admin password | Fallback auth only |

## Project layout

```
homesentinel/
├── backend/
│   ├── main.py             FastAPI app, startup, device routes
│   ├── db.py               SQLite connection, WAL mode, migrations
│   ├── startup_policy.py   Bind address and TLS startup checks
│   ├── utils.py            MAC normalization, Fernet credential encryption
│   ├── routes/             11 route modules (deco, chester, hiboost, alarm_com,
│   │                       speedtest, settings, events, sse, digest,
│   │                       health, local_services)
│   ├── services/           22 modules: device scanner, one client and service
│   │                       per integration, schedulers, OUI lookup, correlation
│   ├── middleware/         API key check, and host and origin check
│   ├── migrations/         19 numbered SQL files
│   └── tests/              pytest suite (backend/pytest.ini)
├── frontend/
│   ├── src/                App.jsx, hooks, 20 components, 8 pages
│   └── vite.config.js      Port 2026, proxies /api to the backend
├── scripts/                gen-cert, build-deploy, Chester SSH setup, macOS runtime
├── docker-compose.yml      Backend and frontend containers
├── start-dev.sh            Development launcher
└── homesentinel-ctl.sh     macOS launchd service control
```

`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, `QODER.md`, `.cursorrules` and `.windsurfrules` hold instructions for AI coding assistants. `backend/CLAUDE.md` describes the Deco protocol details.

## API overview

All routes sit under `/api`. With an API key set, send it as `X-API-Key`.

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/health` | Health check |
| `GET` | `/api/devices` | All discovered devices |
| `GET` | `/api/devices/online` | Online devices |
| `GET` | `/api/devices/search?q=` | Search by MAC, IP, hostname or vendor |
| `POST` | `/api/devices/scan-now` | Trigger a scan |
| `GET` | `/api/events/alerts` | Alerts |
| `GET` | `/api/deco/nodes` | Deco nodes |
| `GET` | `/api/deco/topology` | Mesh topology |
| `GET` | `/api/chester/status` | Chester router status |
| `GET` | `/api/hiboost/status` | HiBoost RF data |
| `GET` | `/api/alarm-com/status` | Alarm.com status |
| `GET` | `/api/digest/daily` | Daily digest |

The other route prefixes are `/api/events`, `/api/settings`, `/api/speedtest`, `/api/sse`, `/api/network` and `/api/local-services`.

## Development and checks

```bash
# Backend tests (what CI runs)
cd backend && python -m pytest -q

# Frontend tests and build (what CI runs)
cd frontend && npm ci && npm test && npm run build
```

CI also runs `flake8 . --select=E9,F` and `pip-audit` on the backend, and `npm audit --omit=dev --audit-level=high` on the frontend. Dependencies are pinned exactly in `backend/requirements.txt`, and Dependabot proposes updates.

## Troubleshooting

- Port in use: find the process with `lsof -i :8443` (backend) or `lsof -i :2026` (dashboard), then stop it.
- TLS errors: remove `backend/certs/` and run `bash scripts/gen-cert.sh`. The macOS service reads its certificates from `~/Library/Application Support/HomeSentinel/data/certs`, so copy the new files there and run `./homesentinel-ctl.sh restart`.
- Deco login fails: check the credentials in the Tether app, and use `DECO_MODE=cloud` unless you reach the router's local interface.
- Speed tests do not run: confirm the router has the Ookla CLI (firmware 2.4.0 or newer) and re-run `./scripts/setup-chester-ssh-key.sh`. Some Chester firmware clears `/etc/dropbear/authorized_keys` on reboot. "Chester host key changed" means the pinned key no longer matches. Delete `~/.ssh/homesentinel_known_hosts` only if you reflashed the router. Otherwise find out why first.
- "Database locked": look for stray `python main.py` processes. The backend serializes writes with a thread lock.

## Licence

No licence file is present in this repository. Until the owner adds one, no permission to use, copy or distribute the code is granted.
