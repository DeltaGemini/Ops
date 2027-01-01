# Ops

A self-hosted homelab dashboard, update manager and security audit in one
tool. Ops finds the containers on each of your machines, shows them with
each machine's health, tells you which images have updates, updates and rolls
them back when you ask, and checks the whole setup for security problems.

![The dashboard: two nodes with health charts and their containers, some with updates waiting](docs/screenshots/dashboard.png)

<sub>Screenshots use made-up demo data (`scripts/demo_data.py`).</sub>

> **Status:** pre-1.0 and in active use. Interfaces may still change between
> minor versions; read the release notes before upgrading.

**Contents:** [What it does](#what-it-does) ·
[How it works](#how-it-works) · [Requirements](#requirements) ·
[Install](#install) · [Optional parts](#optional-parts) ·
[Updating Ops](#updating-ops) · [Troubleshooting](#troubleshooting) ·
[Development](#development) · [Licence](#licence)

## What it does

- **Dashboard.** Every container on every machine appears as a tile with
  its state, ports, CPU, memory and network use. Machine tiles show CPU,
  memory, disks, temperatures, fans and uptime, with charts and outage
  history. Arrange tiles and sections by drag and drop (no YAML), choose
  how many tiles each section shows per row, add link tiles of your own,
  pick icons from the common homelab icon sets, and filter tiles with the
  search box (press `/`). Service widgets show figures from apps such as
  AdGuard Home and qBittorrent.
- **Updates.** Ops checks the registries every 6 hours (or when you press
  **Check now**) and lists containers with newer images, with release notes.
  Tick containers, check the preview (**Show More** has the exact
  commands), confirm, and Ops pulls, recreates, health-checks and, if
  something fails, rolls back.
  Containers of one compose stack update together. Optional per-container
  policies update patch releases, or everything, automatically, within a
  time window if you like. New images wait 3 days first, risky ones (new
  major version, breaking changes, new critical vulnerabilities) are held
  for you, and fixes for vulnerabilities under attack go straight through. Every job is
  on the **History** page.
- **Security audit.** Risky container settings, known vulnerabilities in
  your images (Trivy), failed SSH logins, pending OS updates, failing
  drives (SMART), firewall gaps, ports open to the network and Tailscale
  key expiry, sorted by severity, on the **Alerts** page ([screenshot](docs/screenshots/alerts.png)).
  Accept a finding to stop it counting, with a reason and an expiry if
  you like.
- **Control.** Start, stop and restart containers, shut down and reboot
  machines, and send Wake-on-LAN packets, from tiles or as named actions.
  All of these are off until you turn them on per machine.
- **Alerts.** Machines going offline, running hot or running out of disk space, containers that crash,
  keep restarting, turn unhealthy or stop answering on their web address, failed updates and new critical
  findings go to your own [ntfy](https://ntfy.sh) server, with
  optional daily or weekly summaries. Snooze a machine while you work on
  it. Back at the dashboard, **Since your last visit** lists what changed,
  and **Problems only** shows just the tiles that need attention.
- **Redundancy.** A second, read-only standby hub keeps the dashboard up
  when the first one's machine is down. It takes over only when you tell
  it to. Each hub also keeps a week of nightly database backups.
- **Companion API.** Device tokens, a compact status summary and a live
  event stream for phone apps and scripts
  ([`docs/companion-api.md`](docs/companion-api.md)).
- **Themes.** Light, Dark, the original sci-fi themes Jefferies,
  Occupation and Collective, Island Base (a light 1960s
  seaside-modern look), Vaporwave (neon over a sunset grid) and Sortie (an
  amber command room with hazard stripes), plus your own ([`docs/themes.md`](docs/themes.md)). Compact
  or comfortable tiles, and an optional background image.

Ops never sends telemetry and contacts nothing you haven't configured.
[`PERMISSIONS.md`](PERMISSIONS.md) lists every outbound destination.

## How it works

```mermaid
flowchart LR
  browser([Browser / companion app]) -->|"HTTP(S) :8080"| hubA
  subgraph nodeA[node-a]
    hubA[Primary hub]
    agentA[Agent] --> proxyA[Socket proxy<br/>GET only] --> dockerA[(Docker)]
    execA[Executor<br/>root, systemd] --> dockerA
    agentA <-->|Unix socket| execA
  end
  subgraph nodeB[node-b]
    hubB[Standby hub]
    agentB[Agent]
    worker[Scanner worker<br/>+ Trivy helper]
  end
  agentA -->|"wss :8443"| hubA
  agentA -->|"wss :8443"| hubB
  agentB --> hubA
  agentB --> hubB
  worker --> hubA
  hubB -->|check-in, setup copy| hubA
```

Ops is made of small parts with separate jobs. Reading and changing are
kept apart: the parts that read your machines can't change anything, and
the one part that can change things only runs a short list of signed
commands.

### Hub

The hub serves the dashboard and the REST API (`/api/v1`, with an OpenAPI
description) and stores everything in SQLite: the layout, the machines'
latest reports, metrics history (every sample for 48 hours, 5-minute
averages for 30 days), outages, update results and job history. It runs as
a container and **never holds the Docker socket or root**. It listens on
two ports:

| Port | What |
|---|---|
| 8080 | dashboard and API (plain HTTP by default; HTTPS with `OPS_WEB_TLS`) |
| 8443 | agent endpoint, always TLS; agents pin its certificate by fingerprint |

The first paint always comes from the hub's stored data, never from live
calls to machines, so the dashboard opens quickly even on a Raspberry Pi
and stays up when machines are offline. While a dashboard is open the hub
asks agents for live readings every 2 seconds.

The **primary hub** checks for image updates, sends commands and sends
alerts. An optional **standby hub** on another machine receives the agents'
reports too, so it has its own live data and history. It checks in with the
primary every minute and copies the primary's setup (layout, nodes,
widgets, actions) whenever it changes. Its
dashboard is read-only. If the primary is down you can choose **Take
over** on the standby: it becomes the hub in control and raises a *term*
number, so executors refuse anything the old primary sends. Control is
handed back by hand, never automatically.

### Agent

One agent runs on each machine (a *node*). It is **read-only**: it reads
Docker through a socket proxy that allows `GET` requests only, reads host
metrics from `/proc` and `/sys` (or from Glances, if you run it), and reads
the host's security facts. It **opens no ports**: it connects out to every
hub it is given, over TLS, authenticated by a per-node key. On machines
without Docker it runs as a static binary under systemd.

### Executor (optional)

The executor is the only part that changes anything. It is a static binary
that runs as root under systemd on the node, because the deploy tool needs
it. It opens no network port: the local agent hands it commands over a Unix
socket. Each command must carry a valid Ed25519 signature from a hub whose
public key is in the executor's config, be meant for this node, be recent,
never seen before, and come from the current term or a newer one. It then
runs only allowlisted commands:

| Command | What it does |
|---|---|
| `preview` | shows the exact compose commands an update would run (read-only) |
| `pull_image`, `redeploy_stack`, `rollback` | update one container's service and keep the previous image for rollback |
| `self_update` | updates Ops's own agent or hub, with a local health check and rollback |
| `start_container`, `stop_container`, `restart_container` | only if `container_control` is on |
| `shutdown`, `reboot` | the node itself; only if `power_control` is on |
| `wake` | sends one Wake-on-LAN packet to a private broadcast address |
| `host_report` | reads failed logins, pending updates and the firewall state (read-only) |

There is no shell passthrough and no general Docker access. Updates go
through your deploy backend, so your compose files stay yours: Ops **never
writes, edits or generates compose files**. Two backends:

- **OpenMediaVault** (`omv`): through the OpenMediaVault compose plugin.
- **Docker Compose** (`compose`): `docker compose pull` and `up -d` for one
  service, for projects under folders you list.

Every command and result goes to a local audit log on the node
(`/var/log/ops-executor/audit.log`) that no hub can change.

### Scanner worker (optional)

The worker scans the images your containers use with
[Trivy](https://trivy.dev) and port-scans each node's LAN address once a
night. It reads images straight from their registries, needs no Docker
access and opens no port. **Trivy is not bundled:** a small helper
container from the official Trivy image, pinned by you, copies the
`trivy` program into a shared volume, so you choose its version. The worker
refuses the compromised Trivy releases 0.69.4, 0.69.5 and 0.69.6. Scans
need memory, so run the worker on your strongest machine.

### What a typical setup looks like

| Machine | Runs |
|---|---|
| node-a (small, always on, for example a Raspberry Pi 4) | primary hub, agent, socket proxy, executor |
| node-b (stronger) | standby hub, agent, socket proxy, executor, scanner worker |
| desktop (no Docker) | agent as a systemd service; optionally an executor for shutdown, reboot and Wake-on-LAN |

One machine with just the hub and an agent is a complete setup too; add the
rest when you want it.

## Requirements

- Linux machines (arm64 or amd64). Docker with Compose v2 on the machine
  that runs the hub. A machine without Docker can still be monitored with
  the agent binary.
- The hub and agent are light enough for a Raspberry Pi 4. The scanner
  worker needs up to 2 GB of memory while scanning, and about 1 GB of disk
  for Trivy's database.
- Network: agents and the worker must reach the hub's port 8443; your
  browser must reach port 8080. Keep port 8080 on your LAN or VPN, or turn
  on HTTPS (see [HTTPS](#https)).
- To update containers from Ops: OpenMediaVault's compose plugin, or Docker
  Compose v2.17 or newer.

## Install

These steps set up the hub and an agent on one machine, then add more
machines. Replace the example values as you go:

| Example | Replace with |
|---|---|
| `OWNER` | the GitHub account that publishes the images |
| `0.26` | the current release (each release is also tagged `latest`) |
| `node-a`, `node-b` | your machines' names, as you want them in Ops |
| `192.0.2.10`, `192.0.2.11` | those machines' LAN addresses |
| `CHANGE_ME` | your own admin password |

If your platform manages compose files for you (OpenMediaVault, Portainer,
Dockge and so on), paste the YAML below into it instead of writing files.

### 1. Create the secret files

Ops reads secrets from files, never from environment variables. On the
machine that will run the hub:

```bash
sudo install -d -m 0750 /srv/ops-secrets

# The dashboard's admin password:
sudo sh -c 'umask 077; printf "%s" "CHANGE_ME" > /srv/ops-secrets/admin_password'

# The key that encrypts service API keys in the database:
sudo sh -c 'umask 077; python3 -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())" > /srv/ops-secrets/widget_secrets_key'

# The hub runs as uid 10001:
sudo chown 10001:10001 /srv/ops-secrets/admin_password /srv/ops-secrets/widget_secrets_key
```

### 2. Start the hub

```yaml
services:
  ops-hub:
    image: ghcr.io/OWNER/ops-hub:0.41
    container_name: ops-hub
    restart: unless-stopped
    environment:
      OPS_HUB_NAME: hub-a
      OPS_HUB_ROLE: primary
      OPS_ADMIN_PASSWORD_FILE: /run/secrets/admin_password
      OPS_SECRET_KEY_FILE: /run/secrets/widget_secrets_key
    ports:
      - "8080:8080"   # dashboard and API
      - "8443:8443"   # agent endpoint (TLS)
    volumes:
      - ops-hub-data:/data
      - /srv/ops-secrets/admin_password:/run/secrets/admin_password:ro
      - /srv/ops-secrets/widget_secrets_key:/run/secrets/widget_secrets_key:ro

volumes:
  ops-hub-data:
```

Check that it started: `docker logs ops-hub` shows `starting primary hub
'hub-a': web on 0.0.0.0:8080 …, agents on 0.0.0.0:8443 (TLS, sha256:…)`.

### 3. Register each machine

For every machine you want in Ops, including this one, run on the hub's
machine:

```bash
docker exec ops-hub ops-hub add-node node-a --address 192.0.2.10
```

It prints two things:

- the **agent key** (`opsn_…`), shown **once only**: save it straight away
  in the next step;
- the hub's **fingerprint** (`sha256:…`), which agents use to recognise the
  hub. `docker exec ops-hub ops-hub fingerprint` shows it again.

`--address` is the address the dashboard uses for links to that machine's
containers.

### 4. Add the agent (machines with Docker)

On the machine, save its key, readable by the agent's uid 65532:

```bash
sudo install -d -m 0750 /srv/ops-secrets
sudo sh -c 'umask 077; printf "%s" "opsn_PASTE_THE_KEY" > /srv/ops-secrets/agent_key'
sudo chown 65532:65532 /srv/ops-secrets/agent_key
```

Create the key file **before** starting the agent: if it doesn't exist,
Docker creates an empty directory in its place.

Then run the agent next to a socket proxy that allows reading only:

```yaml
services:
  ops-socket-proxy:
    image: wollomatic/socket-proxy:1.14.0@sha256:fead157c4de4092461267092be49c993c2e6dd296a54c89ed04b8c870016b045
    container_name: ops-socket-proxy
    restart: unless-stopped
    user: "0:0"       # to open the Docker socket; all capabilities are dropped
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    command:
      - '-listenip=0.0.0.0'
      # Requests to the loopback port below arrive from Docker's bridge gateway.
      - '-allowfrom=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16'
      # The only calls the agent makes. Every other path and method is refused.
      - '-allowGET=/(version|containers/json|images/json|containers/[a-zA-Z0-9][a-zA-Z0-9_.-]*/(json|stats|logs))'
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
    ports:
      - "127.0.0.1:2375:2375"   # reachable from this machine only

  ops-agent:
    image: ghcr.io/OWNER/ops-agent:0.41
    container_name: ops-agent
    restart: unless-stopped
    network_mode: host
    depends_on: [ops-socket-proxy]
    environment:
      OPS_NODE_NAME: node-a
      OPS_HUB_URLS: wss://192.0.2.10:8443
      OPS_HUB_FINGERPRINTS: sha256:PASTE_THE_FINGERPRINT
      OPS_AGENT_KEY_FILE: /run/secrets/agent_key
      OPS_DOCKER_HOST: tcp://127.0.0.1:2375
      OPS_HOST_ROOT: /host
    volumes:
      - /srv/ops-secrets/agent_key:/run/secrets/agent_key:ro
      - /etc/hostname:/host/etc/hostname:ro
      - /etc/os-release:/host/etc/os-release:ro
      - /:/host:ro   # optional: lets the agent chart your disks
```

On the hub's own machine, `OPS_HUB_URLS` can be `wss://127.0.0.1:8443`.

### 5. Add the agent (machines without Docker)

Download `ops-agent-linux-amd64` (or `-arm64`) and `SHA256SUMS` from the
release page, then on the machine:

```bash
sha256sum -c --ignore-missing SHA256SUMS
sudo install -m 0755 ops-agent-linux-amd64 /usr/local/bin/ops-agent
sudo install -d -m 0700 /etc/ops
sudo sh -c 'umask 077; printf "%s" "opsn_PASTE_THE_KEY" > /etc/ops/agent_key'
```

Create `/etc/systemd/system/ops-agent.service`:

```ini
[Unit]
Description=Ops agent (read-only)
After=network-online.target
Wants=network-online.target

[Service]
Environment=OPS_NODE_NAME=node-c
Environment=OPS_HUB_URLS=wss://192.0.2.10:8443
Environment=OPS_HUB_FINGERPRINTS=sha256:PASTE_THE_FINGERPRINT
Environment=OPS_DOCKER_HOST=off
LoadCredential=agent_key:/etc/ops/agent_key
Environment=OPS_AGENT_KEY_FILE=%d/agent_key
ExecStart=/usr/local/bin/ops-agent
DynamicUser=yes
# Lets the host report read failed SSH logins from the system journal.
SupplementaryGroups=systemd-journal
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
# AF_NETLINK: the agent asks the kernel for its LAN address (read-only).
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now ops-agent
journalctl -u ops-agent -n 20
```

### 6. Open the dashboard

Open `http://192.0.2.10:8080` and sign in with the admin password. Each
machine appears with its containers within a few seconds. Then:

- **Edit** (in the header) to group, reorder, resize and hide tiles, and
  to set how many tiles each section shows per row (Auto by default). The
  layout is stored on the hub, so every browser shows the same one.
- The theme menu picks the theme and the tile density: *Compact* packs
  tiles tightly, *Comfortable* adds each container's status line, and
  *Theme default* lets the theme decide (Jefferies is compact).
- The **Updates** page lists containers with newer images.
- The **Alerts** page lists outages and security findings.

That is a working setup. The optional parts below add updates from the
dashboard, the standby hub, image scans, alerts and HTTPS.

## Optional parts

Each part works on its own; add only what you want.
[`docs/deploy.md`](docs/deploy.md) has the full details for each.

### Updating containers from the dashboard (executor)

Install the executor on each machine whose containers Ops should update:

1. **Get the hubs' public keys** (not secrets). On each hub's machine:

   ```bash
   docker exec ops-hub ops-hub signing-key
   ```

2. **Install the binary and its unit** from the release (`arm64` or
   `amd64`), after checking them against `SHA256SUMS`:

   ```bash
   sudo install -m 0755 ops-executor-linux-amd64 /usr/local/bin/ops-executor
   sudo install -m 0644 ops-executor.service /etc/systemd/system/ops-executor.service
   ```

3. **Write `/etc/ops-executor/config.json`** (start from
   `executor.example.json` in the release):

   ```json
   {
     "node": "node-a",
     "hub_keys": {
       "hub-a": "PUBLIC_KEY_FROM_STEP_1",
       "hub-b": "PUBLIC_KEY_FROM_STEP_1"
     },
     "socket_gid": 65532,
     "backend": "compose",
     "compose_roots": ["/srv/stacks"]
   }
   ```

   `node` is the machine's name in Ops. `backend` is `omv` for
   OpenMediaVault, or `compose` with `compose_roots` listing the folders
   whose projects Ops may update. Add `"container_control": true` to allow
   start, stop and restart, and `"power_control": true` to allow shutdown
   and reboot.

4. **Check without changing anything,** then start it:

   ```bash
   sudo ops-executor check
   sudo ops-executor preview SOME_CONTAINER
   sudo systemctl daemon-reload && sudo systemctl enable --now ops-executor
   ```

5. **Let the agent reach it.** Add to the `ops-agent` service and redeploy
   it:

   ```yaml
       environment:
         OPS_EXECUTOR_SOCKET: /run/ops-executor/executor.sock
       volumes:
         - /run/ops-executor:/run/ops-executor
   ```

The Updates page then shows tick boxes for that machine's containers. For
a machine without Docker, an executor with `"backend": "none"` can shut it
down, reboot it and send Wake-on-LAN packets (see "An executor on a node
without Docker" in the deploy guide).

### Standby hub

On the primary, register the standby and note the **peer key** (shown
once):

```bash
docker exec ops-hub ops-hub add-peer hub-b
```

On the standby's machine, save the peer key to
`/srv/ops-secrets/peer_key`, and copy `admin_password` and
`widget_secrets_key` from the primary (all owned by 10001, mode 0400). Then
run the same image as a standby:

```yaml
services:
  ops-hub:
    image: ghcr.io/OWNER/ops-hub:0.41
    container_name: ops-hub
    restart: unless-stopped
    environment:
      OPS_HUB_NAME: hub-b
      OPS_HUB_ROLE: standby
      OPS_PRIMARY_URL: https://192.0.2.10:8443
      OPS_PRIMARY_FINGERPRINT: sha256:PRIMARY_FINGERPRINT
      OPS_PEER_KEY_FILE: /run/secrets/peer_key
      OPS_ADMIN_PASSWORD_FILE: /run/secrets/admin_password
      OPS_SECRET_KEY_FILE: /run/secrets/widget_secrets_key
    ports:
      - "8080:8080"
      - "8443:8443"
    volumes:
      - ops-hub-data:/data
      - /srv/ops-secrets/peer_key:/run/secrets/peer_key:ro
      - /srv/ops-secrets/admin_password:/run/secrets/admin_password:ro
      - /srv/ops-secrets/widget_secrets_key:/run/secrets/widget_secrets_key:ro

volumes:
  ops-hub-data:
```

Finally, list both hubs in every agent, with both fingerprints in the same
order, and add the standby's key to each executor's `hub_keys`:

```yaml
      OPS_HUB_URLS: wss://192.0.2.10:8443,wss://192.0.2.11:8443
      OPS_HUB_FINGERPRINTS: sha256:PRIMARY_FINGERPRINT,sha256:STANDBY_FINGERPRINT
```

### Image vulnerability scans (scanner worker)

Register the worker on the hub in control, and save its key on the machine
that will run it:

```bash
docker exec ops-hub ops-hub add-worker scanner
sudo sh -c 'umask 077; printf "%s" "opsw_PASTE_THE_KEY" > /srv/ops-secrets/worker_key'
sudo chown 65532:65532 /srv/ops-secrets/worker_key
```

```yaml
services:
  # Copies the Trivy program into the shared volume, then exits.
  # Pin the release you choose by digest: TRIVY_VERSION@sha256:DIGEST.
  ops-trivy:
    image: ghcr.io/aquasecurity/trivy:TRIVY_VERSION@sha256:DIGEST
    container_name: ops-trivy
    restart: "no"
    network_mode: none
    entrypoint: ["/bin/sh", "-c", "cp /usr/local/bin/trivy /scanner/trivy.new && mv -f /scanner/trivy.new /scanner/trivy"]
    volumes:
      - ops-scanner:/scanner

  ops-worker:
    image: ghcr.io/OWNER/ops-worker:0.41
    container_name: ops-worker
    restart: unless-stopped
    depends_on:
      ops-trivy:
        condition: service_completed_successfully
    environment:
      OPS_WORKER_NAME: scanner
      OPS_HUB_URLS: wss://192.0.2.10:8443,wss://192.0.2.11:8443
      OPS_HUB_FINGERPRINTS: sha256:PRIMARY_FINGERPRINT,sha256:STANDBY_FINGERPRINT
      OPS_WORKER_KEY_FILE: /run/secrets/worker_key
    volumes:
      - /srv/ops-secrets/worker_key:/run/secrets/worker_key:ro
      - ops-scanner:/scanner:ro
      - ops-worker-cache:/cache   # Trivy's database, about 1 GB
    mem_limit: 2g
    cpus: 2

volumes:
  ops-scanner:
  ops-worker-cache:
```

`ops-trivy` shows as stopped once it has copied Trivy; that is normal. Get
a release's digest with `docker pull ghcr.io/aquasecurity/trivy:VERSION`.
You can follow `latest` instead and update it from the Updates page; Ops
warns you that a compromised release would then be installed unchecked.

### Alerts through ntfy

Add to the hub (and the standby, so it can alert while the primary is
down):

```yaml
      OPS_NTFY_URL: https://ntfy.example.internal
      OPS_NTFY_TOPIC: ops-alerts
      # OPS_NTFY_TOKEN_FILE: /run/secrets/ntfy_token   # if your server needs one
```

Choose which kinds of notification you get on the Alerts page. Waiting
updates and new major versions are off until you turn them on.

### HTTPS

The dashboard is plain HTTP by default. That's fine on a network you trust
or over a VPN such as Tailscale; otherwise set `OPS_WEB_TLS` on the hub:

- `files`, with `OPS_WEB_TLS_CERT_FILE` and `OPS_WEB_TLS_KEY_FILE` pointing at
  a mounted certificate and key (for example from `tailscale cert` or an
  ACME client). Ops warns 14 days before it expires.
- `self-signed`: Ops makes its own certificate; each browser warns once.

Behind a reverse proxy, set `OPS_TRUSTED_PROXIES` to the proxy's address.
See "HTTPS for the dashboard" in the deploy guide.

### On your phone

The dashboard can be installed as an app: open it in Chrome or another
Chromium browser on Android (or Safari on iOS) and choose **Install app** or
**Add to Home screen**. It opens full screen with its own icon, and long-
pressing the icon offers Updates, Alerts and Actions. Browsers only install
it as a full app over HTTPS with a certificate they trust (see HTTPS above,
for example `tailscale cert`); over plain HTTP you get a home-screen
shortcut that opens in the browser. For notifications, subscribe to your
ntfy topic in the ntfy app.

### More

The deploy guide also covers service widgets with API keys, custom sensor
sources, update policies, host checks, port scans, the Tailscale device
check, Wake-on-LAN and power actions, icons, labels (`ops.name`, `ops.url`,
`ops.icon`, `ops.updates=off`) and every setting
([configuration reference](docs/deploy.md#configuration-reference)).

## Updating Ops

- **With an executor:** Ops lists its own hub, agent and worker on the
  Updates page. Tick them and confirm; the executor updates each one, checks
  that it starts and rolls it back by itself if it doesn't. Ops updates
  itself only when you ask, never automatically.
- **Without an executor:** pull the new images and recreate the containers
  in your compose tool. For an agent installed as a binary, install the new
  binary and `sudo systemctl restart ops-agent`.
- **Executors** are binaries: install the new one over the old (keep a copy)
  and `sudo systemctl restart ops-executor`.

Read the release notes first: they say which parts a release changes.

## Troubleshooting

| Symptom | What to check |
|---|---|
| A machine never appears | `docker logs ops-agent` (or `journalctl -u ops-agent`): a wrong key, a wrong fingerprint, or port 8443 blocked |
| The agent key file is a directory | Docker created it because the file didn't exist yet: `sudo rmdir` it, write the file, restart the agent |
| A machine shows offline | normal while it's down; Ops shows its last known data greyed out and records the outage |
| No tick boxes on the Updates page | the machine has no executor, or the agent lacks `OPS_EXECUTOR_SOCKET`; the page says which |
| An update is refused | the container isn't managed by your deploy backend (outside `compose_roots`, say) or is pinned by digest; the page shows the reason |
| See what an agent would send | `OPS_DOCKER_HOST=tcp://127.0.0.1:2375 ops-agent -once` |

Useful hub commands: `ops-hub list-nodes`, `ops-hub rotate-key NODE`,
`ops-hub remove-node NODE`, `ops-hub fingerprint` (each through
`docker exec ops-hub`).

## Security

- Exactly what each part may read, run, store and contact is in
  [`PERMISSIONS.md`](PERMISSIONS.md).
- To report a vulnerability, see [`SECURITY.md`](SECURITY.md).

## Development

| Path | What |
|---|---|
| `hub/` | hub backend (Python, FastAPI, SQLite) |
| `web/` | dashboard (React, TypeScript) |
| `agent/` | agent, executor and scanner worker (Go) |
| `docker/` | container image definitions |
| `config/` | executor unit and example config |
| `docs/` | deploy guide, quick start, themes, companion API |
| `scripts/` | repository checks (private terms, licences, SBOM, licence headers) |

```bash
# Hub
cd hub && python -m venv .venv && .venv/bin/pip install --require-hashes -r requirements-test.txt
.venv/bin/python -m pytest
OPS_DATA_DIR=./data OPS_ADMIN_PASSWORD_FILE=./pw .venv/bin/python -m ops_hub serve

# Web UI (proxies /api to the hub on 127.0.0.1:8080)
cd web && npm ci && npm run dev

# Agent, executor and worker
cd agent && go test ./... && go build ./cmd/...
```

See [`CONTRIBUTING.md`](CONTRIBUTING.md). Install the hooks once per clone
(needs [pre-commit](https://pre-commit.com)); they run gitleaks and the
private-terms check on every commit, and CI runs them too, plus an SBOM and
licence check:

```bash
pre-commit install --hook-type pre-commit --hook-type commit-msg
```

## Licence

Ops is licensed under the [GNU Affero General Public License](LICENSE),
version 3 or (at your option) any later version (SPDX:
`AGPL-3.0-or-later`). If you run a modified version of Ops as a network
service, you must offer its source code to the people who use it.
Third-party software and assets are listed in
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
