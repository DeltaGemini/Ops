# Deploying Ops (phase 1)

This guide sets up a primary hub and an agent on each node. Every value
below is an example: replace `node-a`, `hub-a.example.internal` and
`192.0.2.x` with your own.

What runs where:

| Component | Where | How |
|---|---|---|
| Hub | one node (the primary) | container `ghcr.io/OWNER/ops-hub` |
| Agent | every node with containers | container `ghcr.io/OWNER/ops-agent`, plus a Docker socket proxy |
| Agent | nodes without Docker | the static `ops-agent` binary as a systemd service |

`OWNER` is the GitHub account that publishes the images.

## 1. Secrets

Ops reads secrets from files, never from environment variables. Create them
on the node, outside any git repository, readable only by the container
user:

```bash
sudo install -d -m 0750 /srv/ops-secrets
# Admin password for the dashboard (pick your own):
sudo sh -c 'umask 077; printf "%s" "CHANGE_ME" > /srv/ops-secrets/admin_password'
sudo chown 10001:10001 /srv/ops-secrets/admin_password   # the hub's uid
```

## 2. The hub

Example compose service. If your platform manages compose files for you
(for example OpenMediaVault's compose plugin), paste it there rather than
writing files by hand.

```yaml
services:
  ops-hub:
    image: ghcr.io/OWNER/ops-hub:0.1.0
    container_name: ops-hub
    restart: unless-stopped
    environment:
      OPS_HUB_NAME: hub-a
      OPS_HUB_ROLE: primary
      OPS_ADMIN_PASSWORD_FILE: /run/secrets/admin_password
    ports:
      - "8080:8080"   # web UI and API (plain HTTP: keep to your LAN or VPN)
      - "8443:8443"   # agent endpoint (TLS, pinned by fingerprint)
    volumes:
      - ops-hub-data:/data
      - /srv/ops-secrets/admin_password:/run/secrets/admin_password:ro
volumes:
  ops-hub-data:
```

Register each node. The key is printed once; store it straight into a file
on that node.

```bash
docker exec ops-hub ops-hub add-node node-a --address 192.0.2.10
```

The output contains the **agent key** and the hub's **fingerprint**
(`sha256:…`). `--address` is the address the dashboard uses for links to
that node's containers; you can change it later.

## 3. The agent (nodes with Docker)

Save the node's key, readable by the agent's uid (65532):

```bash
sudo sh -c 'umask 077; printf "%s" "opsn_PASTE_THE_KEY" > /srv/ops-secrets/agent_key'
sudo chown 65532:65532 /srv/ops-secrets/agent_key
```

Run the agent next to a socket proxy that allows `GET` requests only:

```yaml
services:
  ops-socket-proxy:
    image: tecnativa/docker-socket-proxy:v0.5.0@sha256:1f5038b54f06c3e18422902cf00ba21803d1c97805aae032e5e6673d532d3459
    container_name: ops-socket-proxy
    restart: unless-stopped
    environment:
      CONTAINERS: 1   # GET /containers/*
      VERSION: 1      # GET /version
      EVENTS: 0
      POST: 0         # no changes, ever
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
    ports:
      - "127.0.0.1:2375:2375"   # reachable from this host only

  ops-agent:
    image: ghcr.io/OWNER/ops-agent:0.1.0
    container_name: ops-agent
    restart: unless-stopped
    network_mode: host
    depends_on: [ops-socket-proxy]
    environment:
      OPS_NODE_NAME: node-a
      OPS_HUB_URLS: wss://hub-a.example.internal:8443
      OPS_HUB_FINGERPRINTS: sha256:PASTE_THE_FINGERPRINT
      OPS_AGENT_KEY_FILE: /run/secrets/agent_key
      OPS_DOCKER_HOST: tcp://127.0.0.1:2375
      OPS_HOST_ROOT: /host
    volumes:
      - /srv/ops-secrets/agent_key:/run/secrets/agent_key:ro
      - /etc/hostname:/host/etc/hostname:ro
      - /etc/os-release:/host/etc/os-release:ro
```

On the node running the hub itself, `OPS_HUB_URLS` can point at
`wss://127.0.0.1:8443`.

## 4. The agent (nodes without Docker)

Download `ops-agent-linux-amd64` (or `-arm64`) and `SHA256SUMS` from the
release, check them, and install:

```bash
sha256sum -c --ignore-missing SHA256SUMS
sudo install -m 0755 ops-agent-linux-amd64 /usr/local/bin/ops-agent
sudo install -d -m 0700 /etc/ops
sudo sh -c 'umask 077; printf "%s" "opsn_PASTE_THE_KEY" > /etc/ops/agent_key'
```

`/etc/systemd/system/ops-agent.service`:

```ini
[Unit]
Description=Ops agent (read-only)
After=network-online.target
Wants=network-online.target

[Service]
Environment=OPS_NODE_NAME=node-c
Environment=OPS_HUB_URLS=wss://hub-a.example.internal:8443
Environment=OPS_HUB_FINGERPRINTS=sha256:PASTE_THE_FINGERPRINT
Environment=OPS_DOCKER_HOST=off
LoadCredential=agent_key:/etc/ops/agent_key
Environment=OPS_AGENT_KEY_FILE=%d/agent_key
ExecStart=/usr/local/bin/ops-agent
DynamicUser=yes
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now ops-agent
journalctl -u ops-agent -n 20
```

## 5. Check

Open `http://hub-a.example.internal:8080`, log in with the admin password,
and each node appears with its containers. Use **Edit layout** to group,
reorder, resize and hide tiles; the layout is stored on the hub, so every
device shows the same one.

To see what an agent would report without connecting to a hub:

```bash
OPS_DOCKER_HOST=tcp://127.0.0.1:2375 ops-agent -once
```

## Node management

```bash
docker exec ops-hub ops-hub list-nodes
docker exec ops-hub ops-hub rotate-key node-a   # issue a new key, old one stops working
docker exec ops-hub ops-hub remove-node node-a
docker exec ops-hub ops-hub fingerprint
```

## Configuration reference

Hub:

| Variable | Default | Meaning |
|---|---|---|
| `OPS_HUB_NAME` | `hub` | name shown in the header |
| `OPS_HUB_ROLE` | `primary` | `primary` or `standby` (read-only) |
| `OPS_HUB_LISTEN` | `0.0.0.0:8080` | web UI and API |
| `OPS_AGENT_LISTEN` | `0.0.0.0:8443` | agent endpoint (TLS) |
| `OPS_DATA_DIR` | `/data` | database, keys, certificate |
| `OPS_ADMIN_PASSWORD_FILE` | – | file holding the admin password |
| `OPS_THEMES_DIR` | – | folder of custom theme token files |
| `OPS_OFFLINE_AFTER` | `90` | seconds of silence before a node shows offline |
| `OPS_AGENT_INTERVAL` | `10` | seconds between agent checks |

Agent:

| Variable | Default | Meaning |
|---|---|---|
| `OPS_HUB_URLS` | – | hubs to connect to, primary first, comma-separated |
| `OPS_HUB_FINGERPRINTS` | – | each hub's `sha256:` fingerprint, same order |
| `OPS_AGENT_KEY_FILE` | – | file holding this node's key |
| `OPS_NODE_NAME` | – | informational; the hub identifies nodes by key |
| `OPS_NODE_ADDRESS` | – | address for container links, if not set on the hub |
| `OPS_DOCKER_HOST` | `tcp://127.0.0.1:2375` | socket proxy, or `off` |
| `OPS_HOST_ROOT` | `/` | where the host's `/etc` is mounted |
| `OPS_POLL_INTERVAL` | from the hub (10 s) | seconds between checks |

Container labels Ops reads: `ops.name` (tile title), `ops.url` (link),
`ops.widget` (service type, for images it does not recognise).
