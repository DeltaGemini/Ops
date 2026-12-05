# Ops

A self-hosted homelab dashboard, update manager and security audit in one tool.

> **Status: early development (phase 8: getting ready to publish; actions, the companion app API and the security audit are in place).** The hub, the read-only agent,
> the dashboard with drag-and-drop layout, node health (metrics read from the host itself or from Glances
> and custom sources, temperature and fan charts with history, outage
> history), ntfy alerts, the first service widgets and a read-only standby
> hub that agents report to alongside the primary work, and the primary checks which
> images have updates (every 6 hours or on Check now). Containers can be updated
> and rolled back from Ops through a separate executor on each node, by hand or
> automatically with a per-container update policy, through OpenMediaVault's
> compose plugin or plain Docker Compose. The standby can take over
> when the primary is down, and control is handed back by hand. The security
> audit covers container configuration, image vulnerabilities (scanner
> worker), host checks, port scans and Tailscale key expiry. Named actions
> (Wake-on-LAN first) and a token-based API for companion apps are in place.
> Start with [`docs/quickstart.md`](docs/quickstart.md) (one node, about ten
> minutes); [`docs/deploy.md`](docs/deploy.md) covers everything else, and
> [`docs/companion-api.md`](docs/companion-api.md) describes the companion API.

![The dashboard: two nodes with health charts and their containers, some with updates waiting](docs/screenshots/dashboard.png)

<sub>Screenshots use made-up demo data (`scripts/demo_data.py`).</sub>

## What it does

- **Dashboard:** finds every container automatically and lays them out by drag
  and drop, with widgets for services, each container's CPU, memory and
  network use, and node health (CPU, memory, disks, temperatures, fans,
  each one nameable), icons from the common homelab icon sets, link tiles
  of your own, and a search box that filters tiles by name (press `/`). Drag
  tiles and whole sections into place; no YAML editing. Containers can be
  started, stopped and restarted from their tile, once you turn that on.
- **Themes:** Light, Dark, the original sci-fi Jefferies theme and the
  colour-blocked Occupation theme, all with a section sidebar, section colours
  and health dots, collapsible sections and an optional background image,
  plus your own
  ([custom themes](docs/themes.md)): colours, section colours, a section
  sidebar, title bars and corner shapes are all design tokens.
- **Updates:** shows which images have newer versions and the release notes in
  between, then updates one or more containers on request, with rollback and a
  per-container update policy. Everything Ops ran is on the History page.
- **Security** ([screenshot](docs/screenshots/alerts.png)): container configuration checks, image CVE scans, failed
  logins, pending updates, firewall and open-port findings, Tailscale key
  expiry, grouped by severity.
- **Actions:** Wake-on-LAN buttons, sent by a node's executor, and shutting down or
  rebooting a node from its tile or an action, once you turn that on.
- **Companion API:** device tokens, a compact status summary and a live
  event stream for apps and scripts.
- **Redundancy:** a primary hub and a read-only standby hub, so the dashboard
  stays up when one node is down. The standby only takes over when you tell it to.

## Design in brief

| Component | Runs on | Role |
|---|---|---|
| Primary hub | one node | Web UI, API, SQLite storage, update checks. The only hub that sends changes. |
| Standby hub | another node | Gets live data from the agents too and copies its setup from the primary; read-only, with manual takeover. Also runs the image scanner. |
| Agent | every node | Read-only. Reports containers, images, metrics and host findings. Connects out to the hub; opens no ports. |
| Executor | nodes with containers, or any node for power and Wake-on-LAN | Runs a short allowlist of signed commands (pull, redeploy, roll back, Wake-on-LAN, shut down, reboot) through the deploy backend or systemd. |

Stack: Python (FastAPI) and React for the hubs, Go for the agent and executor.

See [`PERMISSIONS.md`](PERMISSIONS.md) for exactly what each component may do.

## Repository layout

| Path | What |
|---|---|
| `hub/` | hub backend (Python, FastAPI, SQLite) |
| `web/` | dashboard (React, TypeScript) |
| `agent/` | node agent (Go, single static binary) |
| `docker/` | container image definitions |
| `docs/` | quick start, deployment guide, companion API |
| `scripts/` | repository checks (private terms, licences, SBOM, licence headers) |

## Development

```bash
# Hub
cd hub && python -m venv .venv && .venv/bin/pip install --require-hashes -r requirements-test.txt
.venv/bin/python -m pytest
OPS_DATA_DIR=./data OPS_ADMIN_PASSWORD_FILE=./pw .venv/bin/python -m ops_hub serve

# Web UI (proxies /api to the hub on 127.0.0.1:8080)
cd web && npm ci && npm run dev

# Agent
cd agent && go test ./... && go build ./cmd/ops-agent
```

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md). To report a vulnerability, see
[`SECURITY.md`](SECURITY.md). Install the hooks once per clone (needs [pre-commit](https://pre-commit.com)):

```bash
pre-commit install --hook-type pre-commit --hook-type commit-msg
```

This runs gitleaks and the private-terms check on every commit. CI runs the
same checks, plus an SBOM and licence check. See [`CLAUDE.md`](CLAUDE.md) for
the working rules.

## Licence

Ops is licensed under the [GNU Affero General Public License](LICENSE), version 3
or (at your option) any later version (SPDX: `AGPL-3.0-or-later`).
If you run a modified version of Ops as a network service, you must offer its
source code to the people who use it. Third-party software and assets are
listed in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
