# Quick start: one node

This sets up Ops on a single Linux machine with Docker: the hub (dashboard)
and an agent that reports the machine's containers and health. It takes
about ten minutes. For more nodes, a standby hub, updates from the
dashboard or HTTPS, carry on with [`deploy.md`](deploy.md).

Values to replace: `192.0.2.10` (the machine's LAN address), `CHANGE_ME`
(your admin password) and `OWNER` (the GitHub account that publishes the
images).

## 1. The admin password

```bash
sudo install -d -m 0750 /srv/ops-secrets
sudo sh -c 'umask 077; printf "%s" "CHANGE_ME" > /srv/ops-secrets/admin_password'
sudo chown 10001:10001 /srv/ops-secrets/admin_password
```

## 2. Start the hub

Put this in your compose tool (or a `compose.yaml` of your own) and start it:

```yaml
services:
  ops-hub:
    image: ghcr.io/OWNER/ops-hub:0.41
    container_name: ops-hub
    restart: unless-stopped
    environment:
      OPS_HUB_NAME: hub-a
      OPS_ADMIN_PASSWORD_FILE: /run/secrets/admin_password
    ports:
      - "8080:8080"   # dashboard (plain HTTP: keep it to your LAN or VPN)
      - "8443:8443"   # agent endpoint (TLS)
    volumes:
      - ops-hub-data:/data
      - /srv/ops-secrets/admin_password:/run/secrets/admin_password:ro
volumes:
  ops-hub-data:
```

Register the machine as a node. The output shows an **agent key** (once)
and the hub's **fingerprint**:

```bash
docker exec ops-hub ops-hub add-node node-a --address 192.0.2.10
```

Store the key in a file straight away:

```bash
sudo sh -c 'umask 077; printf "%s" "opsn_PASTE_THE_KEY" > /srv/ops-secrets/agent_key'
sudo chown 65532:65532 /srv/ops-secrets/agent_key
```

## 3. Add the agent

Add these two services next to the hub and start them. The socket proxy
lets the agent read Docker and nothing else.

```yaml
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
      - "127.0.0.1:2375:2375"

  ops-agent:
    image: ghcr.io/OWNER/ops-agent:0.41
    container_name: ops-agent
    restart: unless-stopped
    network_mode: host
    depends_on: [ops-socket-proxy]
    environment:
      OPS_HUB_URLS: wss://127.0.0.1:8443
      OPS_HUB_FINGERPRINTS: sha256:PASTE_THE_FINGERPRINT
      OPS_AGENT_KEY_FILE: /run/secrets/agent_key
      OPS_DOCKER_HOST: tcp://127.0.0.1:2375
      OPS_HOST_ROOT: /host
    volumes:
      - /srv/ops-secrets/agent_key:/run/secrets/agent_key:ro
      - /etc/hostname:/host/etc/hostname:ro
      - /etc/os-release:/host/etc/os-release:ro
      - /:/host:ro          # optional: lets the agent chart your disks
```

The agent reads CPU, memory, temperatures and fans itself. If
[Glances](https://github.com/nicolargo/glances) runs on the machine in web
server mode, the agent uses it instead.

## 4. Open the dashboard

Open `http://192.0.2.10:8080` and log in. Your containers appear as tiles,
with the machine's health on its node tile. Next steps:

- **Edit** (in the header) to group, resize and hide tiles and set tiles per
  row for each section; the theme menu also picks compact or comfortable
  tiles.
- The **Updates** page lists containers with newer images (checked every 6
  hours).
- The **Alerts** page lists outages and security findings, such as risky
  container settings.
- [`deploy.md`](deploy.md) covers more nodes, ntfy alerts, service widgets,
  the standby hub, updating containers from the dashboard, image scans,
  Wake-on-LAN actions and HTTPS.
- [`../PERMISSIONS.md`](../PERMISSIONS.md) lists exactly what each part can
  do.
