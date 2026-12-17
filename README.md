# HomeSentinel

![Python 3.10+](https://img.shields.io/badge/Python-3.10+-3776AB?logo=python&logoColor=white)
![React 18](https://img.shields.io/badge/React-18.2-61DAFB?logo=react&logoColor=black)
![FastAPI](https://img.shields.io/badge/FastAPI-0.162-009688?logo=fastapi&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![License](https://img.shields.io/badge/License-Proprietary-red)

A comprehensive home network monitoring and smart home management platform. HomeSentinel discovers devices on your LAN via ARP scanning, integrates with TP-Link Deco mesh routers, Chester 5G cellular routers, Amazon Alexa, HiBoost signal boosters, and Alarm.com security systems — all through a single React dashboard with real-time SSE updates.

## System Architecture

```mermaid
graph TB
    subgraph Browser["Web Browser"]
        FE["React 18 + Vite 6<br/>Dashboard"]
    end

    subgraph Backend["FastAPI Backend (HTTPS :8443)"]
        API["REST API<br/>12 route modules"]
        SSE["SSE Push<br/>Real-time events"]
        Scheduler["Background Schedulers<br/>ARP scan · Speed test · HiBoost RF · Retention"]
        DB[("SQLite<br/>WAL mode<br/>16 migrations")]
    end

    subgraph Integrations["Device Integrations"]
        Deco["TP-Link Deco<br/>Mesh Router"]
        Chester["Chester 5G<br/>Cellular Router"]
        Alexa["Amazon Alexa<br/>Smart Home"]
        HiBoost["HiBoost<br/>Signal Booster"]
        AlarmCom["Alarm.com<br/>Security System"]
    end

    subgraph Cloud["Cloud Services"]
        Lambda["AWS Lambda<br/>Alexa Skill v3"]
        LWA["Login with Amazon<br/>OAuth 2.0"]
    end

    FE -->|REST + SSE| API
    FE -->|Server-Sent Events| SSE
    API --> DB
    Scheduler --> DB
    API --> Deco
    API --> Chester
    API --> Alexa
    API --> HiBoost
    API --> AlarmCom
    Lambda -->|HTTPS| API
    Lambda --> LWA
```

## Component Architecture

```mermaid
graph LR
    subgraph Frontend["Frontend (React 18)"]
        App["App.jsx"]
        Hook["useDevicePolling<br/>SSE + Multi-tier polling"]
        Pages["11 Pages"]
        Components["34+ Components"]
        App --> Hook
        App --> Pages
        Pages --> Components
    end

    subgraph Routes["Backend Routes (12)"]
        R1["devices · events · settings"]
        R2["deco · chester · alexa"]
        R3["hiboost · alarm_com · speedtest"]
        R4["sse · digest · health · oauth"]
    end

    subgraph Services["Backend Services (23)"]
        S1["device_scanner · event_service"]
        S2["deco_client · deco_service"]
        S3["chester_client · chester_service"]
        S4["alexa_client · alexa_service"]
        S5["hiboost_client · hiboost_service"]
        S6["alarm_com_client"]
        S7["speedtest_service · polling_service"]
        S8["correlation · oui · health · digest"]
        S9["retention_scheduler · hiboost_scheduler · speedtest_scheduler"]
    end

    subgraph Data["Data Layer"]
        DB2[("SQLite + WAL")]
        Fernet["Fernet Encryption<br/>Credentials at rest"]
    end

    Frontend -->|HTTPS| Routes
    Routes --> Services
    Services --> Data
```

## Device Discovery Flow

```mermaid
sequenceDiagram
    participant Scheduler as Polling Scheduler
    participant Scanner as Device Scanner
    participant ARP as ARP Scan
    participant Deco as Deco Client
    participant DB as SQLite
    participant SSE as SSE Bus
    participant Browser as React Dashboard

    Scheduler->>Scanner: scan_and_update(subnet)
    Scanner->>ARP: arp-scan 192.168.12.0/24
    ARP-->>Scanner: MAC + IP pairs
    Scanner->>Deco: get_client_list()
    Deco-->>Scanner: Deco client list (online/offline)
    Scanner->>Scanner: Merge ARP + Deco results
    Scanner->>DB: INSERT/UPDATE devices
    Scanner->>DB: Record state-change events
    Scanner->>SSE: Broadcast device updates
    SSE-->>Browser: EventSource message
    Browser->>Browser: Update device table
```

## Database Schema

```mermaid
erDiagram
    network_devices {
        text device_id PK
        text mac_address
        text ip_address
        text hostname
        text friendly_name
        text vendor_name
        text device_type
        text status
        text preferred_deco_node
        timestamp first_seen
        timestamp last_seen
    }

    device_events {
        integer id PK
        text device_id FK
        text event_type
        text description
        timestamp created_at
    }

    device_alerts {
        integer id PK
        text device_id FK
        text alert_type
        text message
        boolean dismissed
        boolean seen
        timestamp created_at
    }

    speed_tests {
        integer id PK
        real download_mbps
        real upload_mbps
        real ping_ms
        text server_name
        text cellular_band
        integer cellular_rsrp
        integer cellular_rsrq
        integer cellular_sinr
        timestamp created_at
    }

    hiboost_history {
        integer id PK
        text parameter_name
        real value
        timestamp created_at
    }

    app_settings {
        text key PK
        text value
        timestamp updated_at
    }

    device_groups {
        text group_id PK
        text name
        text color
        timestamp created_at
    }

    device_group_members {
        text group_id FK
        text device_id FK
    }

    network_devices ||--o{ device_events : generates
    network_devices ||--o{ device_alerts : triggers
    device_groups ||--o{ device_group_members : contains
    network_devices ||--o{ device_group_members : belongs_to
```

## Technology Stack

### Backend
- **Runtime**: Python 3.10+
- **Framework**: FastAPI 0.162 with HTTPS (self-signed certs)
- **Database**: SQLite with WAL journal mode + write locking
- **Auth**: API key middleware (`X-API-Key`), OAuth 2.0 (Alexa account linking)
- **Encryption**: Fernet symmetric encryption for credentials at rest
- **Real-time**: Server-Sent Events (SSE) for push-based device updates

### Frontend
- **Framework**: React 18.2
- **Build Tool**: Vite 6.4
- **Styling**: Custom CSS with theme system (Deep Slate / Blue Steel)
- **Charts**: Recharts 3.8
- **Topology**: react-force-graph-2d (force-directed network graphs)
- **Data**: Custom `useDevicePolling` hook with multi-tier polling (15s/30s/60s) + SSE

### Infrastructure
- **Containerization**: Docker Compose (backend + frontend)
- **CI/CD**: GitHub Actions (backend tests on Python 3.10/3.11; frontend tests and build on Node 22)
- **Cloud**: AWS Lambda (Alexa Smart Home Skill v3)
- **HTTPS**: Auto-generated self-signed certificates

## Prerequisites

- Python 3.10 or higher
- Node.js `^22.22.2 || ^24.15.0 || >=26.0.0` and npm (jsdom 31, Vite 8 and Vitest 5 need it)
- OpenSSL (for HTTPS certificate generation)
- `speedtest` (Ookla CLI, firmware 2.4.0+) on the Chester router, plus SSH access to it (for speed tests)
- Docker & Docker Compose (optional, for containerized deployment)

### Chester SSH access for speed tests

Speed tests SSH into the Chester router and run the built-in Ookla CLI. Auth is
key-based, via paramiko; no `sshpass` is required. Set it up once:

```bash
./scripts/setup-chester-ssh-key.sh
```

That generates `~/.ssh/homesentinel_chester`, installs the public key into
Chester's `authorized_keys`, and pins the router host key in
`~/.ssh/homesentinel_known_hosts`.

If no key is present, the backend falls back to password auth using
`CHESTER_SSH_PASSWORD` (or the Chester admin password), so speed tests keep
working before the key is installed.

| Env var | Default | Purpose |
| --- | --- | --- |
| `CHESTER_SSH_HOST` | Chester client host, else `192.168.12.1` | Router address |
| `CHESTER_SSH_PORT` | `22` | SSH port |
| `CHESTER_SSH_USERNAME` | `root` | SSH user (the HTTP API uses `admin`) |
| `CHESTER_SSH_KEY` | `~/.ssh/homesentinel_chester` | Private key path |
| `CHESTER_SSH_KEY_PASSPHRASE` | none | Only if the key is encrypted |
| `CHESTER_SSH_KNOWN_HOSTS` | `~/.ssh/homesentinel_known_hosts` | Pinned host key store |
| `CHESTER_SSH_PASSWORD` | Chester admin password | Fallback auth only |

## Quick Start

### 1. Clone and initialize

```bash
git clone https://github.com/kennylhilljr/homesentinel.git
cd homesentinel
chmod +x init.sh
./init.sh
```

This will install Python/Node dependencies, generate SSL certificates, and start both servers.

### 2. Access the dashboard

| Service | URL |
|---------|-----|
| Frontend (dev) | http://localhost:2026 |
| Backend API | https://localhost:8443 |
| Health check | https://localhost:8443/api/health |

### Manual Setup

**Backend:**
```bash
cd backend
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python main.py
```

**Frontend:**
```bash
cd frontend
npm install
npm start
```

### Docker

```bash
bash scripts/gen-cert.sh                      # TLS certs in backend/certs/
export HOMESENTINEL_API_KEY="$(openssl rand -hex 32)"
docker compose up -d
```

Backend runs on port 8443, frontend on port 2026. The compose file sets `HOMESENTINEL_HOST=0.0.0.0` so the backend is reachable from outside its container, so it requires `HOMESENTINEL_API_KEY` and certificates in `backend/certs/`; without them, compose or the backend refuses to start.

`docker compose build` builds two images. `backend/Dockerfile` (context: repo root) runs `npm run build` and copies the dashboard into the backend image at `/app/frontend/build`, so `https://<host>:8443/` serves the dashboard over HTTPS. Enter the API key when the dashboard asks for it. The host's `backend/` directory (SQLite database, `.credential_key`) is mounted at `/app/backend` and `backend/certs/` is mounted read-only. `frontend/Dockerfile` runs the Vite dev server, published on `127.0.0.1:2026` only; it proxies `/api` to `HOMESENTINEL_PROXY_TARGET` (`https://backend:8443` in compose). The backend image includes `arp-scan`, `nmap` and `arp`. On Docker's default bridge network they only see the container network, so for LAN device discovery configure the Deco or Chester integration or run the backend directly on the host. The Local Services monitor (`lsof`) only sees listeners inside the backend container, so it reports the separate frontend container as down.

CI's `Docker` job builds both images, starts them, and checks `curl -fk https://localhost:8443/api/health` and the HTTPS root. To run the same smoke test locally:

```bash
docker compose build && docker compose up -d --wait
curl -fk https://localhost:8443/api/health && curl -fk https://localhost:8443/ | grep 'id="root"'
docker compose down
```

### Bind address and exposure

A direct run (`python backend/main.py`, `start-dev.sh`, the macOS launchd runtime) binds to `127.0.0.1` by default. The Vite frontend proxies `/api` to `https://localhost:8443`, so the dashboard keeps working.

To expose the backend beyond localhost (LAN, ZeroTier, Alexa Lambda reaching port 8443 directly), set `HOMESENTINEL_HOST` (for example `0.0.0.0`) together with `HOMESENTINEL_API_KEY`, and generate certificates with `scripts/gen-cert.sh`. On a non-loopback bind, the backend refuses to start without an API key and does not fall back to plaintext HTTP when certificates are missing. `HOMESENTINEL_ALLOW_INSECURE_BIND=1` overrides both checks; avoid it outside isolated test networks.

With an API key set, the dashboard asks for the key the first time an `/api` request returns 401, and keeps it in that browser's `localStorage`. It then sends `X-API-Key` on every `/api` request. The live SSE stream (`EventSource` can't send headers) opens with a single-use token that expires after 60 seconds, issued by the key-protected `POST /api/sse/token`. The API key itself is never put in a URL. Without a key (the default loopback setup), nothing changes and no prompt appears.

At startup the backend logs the effective modes, for example `HomeSentinel bind=127.0.0.1:8443 (loopback) tls=on auth=off insecure_override=no`. The API key is never logged.

The Vite dev server (port 2026) serves plain HTTP and proxies `/api` to the backend, so it listens on `127.0.0.1` only (Docker publishes it on `127.0.0.1:2026`). A non-loopback `HOMESENTINEL_FRONTEND_HOST` is refused unless `HOMESENTINEL_ALLOW_INSECURE_BIND=1` is set. For LAN access, build the dashboard (`scripts/build-deploy.sh`) and open it from the backend over HTTPS on port 8443.

## Integration Setup

### TP-Link Deco (Mesh Router)

```env
DECO_USERNAME=your_tp_link_email
DECO_PASSWORD=your_tp_link_password
DECO_MODE=cloud                          # "cloud" or "local"
# DECO_LOCAL_ENDPOINT=https://192.168.0.1  # local mode only
```

Provides: mesh node topology, per-node client mapping, WiFi band info (2.4G/5G/6G), QoS monitoring, node reboot.

### Amazon Alexa (Smart Home Skill)

```env
ALEXA_CLIENT_ID=amzn1.application-oa2-client.xxxxx
ALEXA_CLIENT_SECRET=amzn1.oa2-cs.v1.xxxxx
```

Provides: device discovery and state reporting, voice-controlled network monitoring via Alexa. The AWS Lambda function in `lambda/` implements the Alexa Smart Home Skill v3 API.

The backend endpoints the Lambda calls for discovery, state and commands (`/api/alexa/lambda/discover`, `/state/{id}`, `/command`) require `Authorization: Bearer <token>` with an unexpired access token issued by `/oauth/token`, in addition to `X-API-Key`. Issued tokens live in memory, so a backend restart means relinking the skill in the Alexa app.

### Chester 5G Router (OpenWrt/ImmortalWrt)

```env
CHESTER_HOST=192.168.12.1
CHESTER_PORT=80
CHESTER_USERNAME=admin
CHESTER_PASSWORD=your_router_password
```

Provides: cellular signal metrics (RSRP, RSRQ, SINR), carrier aggregation info, WAN status, automated speed tests via SSH.

### HiBoost Signal Booster

Configure credentials via the Settings page in the dashboard. Provides: RF parameter monitoring (signal gain, isolation, output power) with 5-minute polling intervals and historical charts.

### Alarm.com Security System

```env
ALARM_COM_USERNAME=your_alarm_com_email
ALARM_COM_PASSWORD=your_alarm_com_password
```

Provides: partition status (armed/disarmed), sensor states, lock control, 2FA support with persisted cookies.

## Project Structure

```
homesentinel/
├── backend/
│   ├── main.py                    # FastAPI entry point, CORS, route mounting
│   ├── db.py                      # SQLite connection, WAL mode, migrations
│   ├── utils.py                   # MAC normalization, Fernet credential encryption
│   ├── requirements.txt           # Python dependencies
│   ├── routes/                    # API route modules (12 files)
│   │   ├── deco.py                #   /api/deco — mesh topology, nodes, WiFi
│   │   ├── chester.py             #   /api/chester — 5G router status
│   │   ├── alexa.py               #   /api/alexa — device discovery, control
│   │   ├── hiboost.py             #   /api/hiboost — signal booster RF data
│   │   ├── alarm_com.py           #   /api/alarm-com — security system
│   │   ├── speedtest.py           #   /api/speedtest — speed tests + insights
│   │   ├── settings.py            #   /api/settings — credential management
│   │   ├── events.py              #   /api/events — device events + alerts
│   │   ├── sse.py                 #   /api/sse — Server-Sent Events stream
│   │   ├── digest.py              #   /api/digest — daily summary stats
│   │   ├── health.py              #   /api/network — health score (0-100)
│   │   └── oauth.py               #   /oauth — Alexa account linking
│   ├── services/                  # Business logic (23 files)
│   │   ├── device_scanner.py      #   ARP-based network device discovery
│   │   ├── deco_client.py         #   TP-Link Deco encrypted API client
│   │   ├── chester_client.py      #   Chester JSON-RPC API client
│   │   ├── alexa_client.py        #   Login with Amazon OAuth client
│   │   ├── hiboost_client.py      #   HiBoost cloud API (SHA-256 + RSA)
│   │   ├── alarm_com_client.py    #   Alarm.com async API client
│   │   ├── oui_service.py         #   MAC vendor lookup (IEEE OUI database)
│   │   ├── correlation_service.py #   Cross-integration device correlation
│   │   ├── speedtest_service.py   #   SSH speedtest on Chester router
│   │   └── ...                    #   + schedulers, digest, health, retention
│   ├── middleware/
│   │   └── auth.py                # API key authentication middleware
│   ├── migrations/                # 16 sequential SQL migration files
│   ├── tests/                     # pytest suite (backend/pytest.ini sets testpaths)
│   └── certs/                     # Auto-generated SSL certificates
├── frontend/
│   ├── src/
│   │   ├── App.jsx                # Main app with theme + lazy page mounting
│   │   ├── hooks/
│   │   │   └── useDevicePolling.js  # SSE + multi-tier polling (15/30/60s)
│   │   ├── components/            # 34+ React components
│   │   │   ├── DeviceTable.jsx    #   Sortable device table with inline editing
│   │   │   ├── DecoTopologyView.jsx # Force-directed mesh topology graph
│   │   │   ├── StatusStrip.jsx    #   Real-time status indicators
│   │   │   └── ...
│   │   └── pages/                 # 11 page components
│   │       ├── DecoTopologyPage.jsx
│   │       ├── SpeedInsightsPage.jsx
│   │       ├── AlexaDevicesPage.jsx
│   │       ├── HiBoostPage.jsx
│   │       ├── AlarmComPage.jsx
│   │       ├── SmartHomePage.jsx
│   │       ├── SettingsPage.jsx
│   │       └── ...
│   ├── package.json
│   └── vite.config.js             # Port 2026, proxy /api to backend
├── lambda/
│   └── lambda_function.py         # Alexa Smart Home Skill v3 (AWS Lambda)
├── tests/
│   ├── deco-topology.spec.js      # Playwright E2E tests (18 scenarios)
│   └── integration_test.sh        # Backend integration test suite
├── scripts/
│   ├── gen-cert.sh                # SSL certificate generation with SANs
│   └── build-deploy.sh            # Production build and deploy
├── .github/workflows/
│   └── ci.yml                     # CI: backend lint + tests, frontend tests + build
├── docker-compose.yml             # Backend + frontend containers
├── init.sh                        # One-command project setup
├── start-dev.sh                   # Development server launcher
├── .env.example                   # Environment variable template
└── app_spec.txt                   # Original application specification
```

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `BACKEND_PORT` | `8443` | Backend HTTPS port |
| `HOMESENTINEL_HOST` | `127.0.0.1` | Backend bind address. Non-loopback values require `HOMESENTINEL_API_KEY` and TLS certs in `backend/certs/`, or startup is refused |
| `CORS_ORIGINS` | `localhost:2026,localhost:8443` | Allowed CORS origins (comma-separated) |
| `HOMESENTINEL_API_KEY` | _(empty)_ | API key for `X-API-Key` auth (empty = auth disabled; required for non-loopback binds) |
| `HOMESENTINEL_ALLOW_INSECURE_BIND` | _(empty)_ | Set to `1` to allow a non-loopback backend or dev-server bind without the usual checks (not recommended) |
| `HOMESENTINEL_FRONTEND_HOST` | `127.0.0.1` | Vite dev server bind address. Non-loopback values need `HOMESENTINEL_ALLOW_INSECURE_BIND=1` |
| `OAUTH_CLIENT_SECRET` | _(required)_ | OAuth secret for Alexa account linking. If unset, `/oauth/authorize` and `/oauth/token` refuse every request |
| `OAUTH_REDIRECT_URI_ALLOWLIST` | _(required)_ | Comma-separated `redirect_uri` prefixes allowed for Alexa account linking. If unset, account linking is disabled |
| `HOMESENTINEL_PROXY_TARGET` | `https://localhost:8443` | Backend URL the Vite dev server proxies `/api` to (compose: `https://backend:8443`) |
| `OAUTH_CLIENT_SECRET` | _(required)_ | OAuth secret for Alexa account linking |
| `CREDENTIAL_KEY` | _(auto-generated)_ | Fernet key for credential encryption at rest |
| `NETWORK_SUBNET` | `192.168.12.0/24` | Subnet for ARP scanning |
| `POLLING_INTERVAL_SECONDS` | `60` | Device scan interval |
| `SPEEDTEST_INTERVAL_SECONDS` | `1800` | Speed test interval (30 min) |
| `HIBOOST_POLL_INTERVAL` | `300` | HiBoost RF polling interval (5 min) |
| `RETENTION_DAYS` | `90` | Event/alert data retention |
| `RETENTION_CLEANUP_HOUR` | `2` | Daily cleanup hour (0-23) |
| `DB_PATH` | `./backend/homesentinel.db` | SQLite database path |
| `LOG_LEVEL` | `INFO` | Logging level |

See `.env.example` for integration-specific variables (Deco, Alexa, Chester, Alarm.com).

## API Reference

### Core Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/health` | Health check |
| `GET` | `/api/devices` | List all discovered devices |
| `GET` | `/api/devices/online` | Online devices only |
| `GET` | `/api/devices/search?q=` | Search by MAC, IP, hostname, vendor |
| `POST` | `/api/devices/scan-now` | Trigger manual ARP scan |
| `GET` | `/api/events?device_id=&event_type=` | Filtered event log |
| `GET` | `/api/events/alerts` | Active alerts |
| `GET` | `/api/sse/devices` | SSE stream for real-time updates |

### Integration Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/deco/nodes` | Deco mesh node list |
| `GET` | `/api/deco/topology` | Mesh network topology |
| `GET` | `/api/chester/status` | Chester 5G router status |
| `GET` | `/api/alexa/devices` | Alexa device inventory |
| `GET` | `/api/hiboost/status` | HiBoost signal booster RF data |
| `GET` | `/api/alarm-com/status` | Alarm.com partition/sensor status |
| `POST` | `/api/speedtest/run` | Run speed test on Chester |
| `GET` | `/api/speedtest/history` | Speed test history + trends |
| `GET` | `/api/digest/daily` | Daily network digest |
| `GET` | `/api/network/health` | Composite health score (0-100) |

## Development

### Running Tests

```bash
# Backend unit tests (what CI runs)
cd backend && python -m pytest

# Frontend unit tests (Vitest) and build (what CI runs)
cd frontend && npm test && npm run build

# Backend with coverage
cd backend && pytest --cov=. --cov-report=term-missing

# Playwright E2E tests
npx playwright test tests/deco-topology.spec.js

# Integration tests
bash tests/integration_test.sh
```

### Building for Production

```bash
# Frontend production build
cd frontend && npm run build

# Serve everything from FastAPI (single port)
python backend/main.py
# React build is served from /static or /assets automatically
```

### Production Deployment

The backend automatically detects and serves a `frontend/build/` directory, enabling single-port deployment over HTTPS. After `npm run build`, the entire application runs on port 8443.

## Troubleshooting

### Port already in use

```bash
lsof -ti:8443 | xargs kill -9   # Backend
lsof -ti:2026 | xargs kill -9   # Frontend
```

### SSL certificate errors

Delete and regenerate certificates:
```bash
rm -rf backend/certs/
bash scripts/gen-cert.sh
```

### Deco API authentication fails

- Verify TP-Link credentials via the Tether mobile app
- Check `DECO_MODE` — use `cloud` unless accessing LuCI directly on LAN
- The local API uses RSA-encrypted passwords; see `backend/CLAUDE.md` for protocol details

### Speed tests not running

- Ensure `speedtest` (Ookla CLI) is available on the Chester router — needs firmware 2.4.0+
- Run `./scripts/setup-chester-ssh-key.sh` if SSH auth is failing; check the key exists at `~/.ssh/homesentinel_chester`
- Verify Chester SSH credentials in Settings page (used only as password fallback)
- Check `SPEEDTEST_INTERVAL_SECONDS` (default: 1800s = 30 min)
- "Chester host key changed" means the pinned key no longer matches. If you reflashed the router, delete `~/.ssh/homesentinel_known_hosts` and retry; otherwise investigate before proceeding
- Some Chester firmware wipes `/etc/dropbear/authorized_keys` on reboot. If key auth stops working after a restart, re-run the setup script

### Database locked errors

The backend uses SQLite WAL mode with a Python threading lock for write serialization. If issues persist, check for zombie `python main.py` processes and kill them.

### Alexa Skill not discovering devices

1. Verify `OAUTH_CLIENT_SECRET` and `OAUTH_REDIRECT_URI_ALLOWLIST` are set in the backend process environment (account linking is disabled without both; nothing loads `.env` automatically)
2. Confirm Lambda function URL matches Alexa Developer Console
3. Check Lambda CloudWatch logs for errors
4. Trigger "Discover Devices" from the Alexa app

## License

Proprietary - HomeSentinel Project
