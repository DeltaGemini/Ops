# Permissions

Everything each Ops component is allowed to do. Every pull request that
changes what a component can access must update this file in the same PR.

Status: **phase 1** (hub, agent, dashboard). Components not built yet are
marked as such.

## Agent

Runs on every node. **Read-only**: it never changes anything on the node.

- **Docker API**, through a socket proxy that allows `GET` only. The agent
  itself sends only `GET` requests (there is no code path for any other
  method) to exactly these endpoints:
  - `GET /version`
  - `GET /containers/json?all=1`

  Recommended socket proxy settings: `CONTAINERS=1`, `VERSION=1` (on by
  default), `POST=0`, everything else off. The socket proxy is the only
  component that mounts `/var/run/docker.sock`, read-only.
- **What it reports per container:** id (first 12 characters), name, image,
  image id, state, status text, creation time, published ports, and only
  these labels: `com.docker.compose.project`, `com.docker.compose.service`,
  `org.opencontainers.image.source`, `org.opencontainers.image.version`,
  `org.opencontainers.image.title` and `ops.*`. It never reads environment
  variables, mounts, commands or logs.
- **Read-only mounts** (container deployment): the host's `/etc/hostname`
  and `/etc/os-release`, under `OPS_HOST_ROOT`. Its key file, read-only.
- **Host files read:** `/proc/uptime`, `/proc/sys/kernel/osrelease`.
- **Host networking:** used in the container deployment so the agent sees
  the host's name and can reach a socket proxy bound to `127.0.0.1`.
- **Host commands run:** none.
- **Runs as:** a non-root user (uid 65532 in the image).
- **Listening ports:** none. The agent only connects out to a hub.

## Executor

_Not built yet (phase 5)._ Runs on nodes that host containers, as a systemd
service.

- **Runs as:** _not yet decided_
- **Command allowlist:** _none yet_
- **Deploy backend calls:** _none yet_
- **Audit log location:** _not yet decided_
- **Listening ports:** none. Commands arrive through the local agent.

## Hubs (primary and standby)

- **Listening ports:**
  - web UI and API: `8080/tcp`, plain HTTP (`OPS_HUB_LISTEN`). Keep it to the
    LAN or a VPN; put a TLS reverse proxy in front if you need HTTPS.
  - agent endpoint: `8443/tcp`, TLS with a self-signed certificate that
    agents pin by fingerprint (`OPS_AGENT_LISTEN`). It serves only
    `/agent/v1/connect`.
- **Docker socket and root:** none. The hub never touches Docker and runs as a
  non-root user (uid 10001 in the image).
- **Data directory** (`OPS_DATA_DIR`, `/data` in the image):
  - `ops.db`: SQLite database (layout, theme, nodes, last snapshot per node,
    term number).
  - `session.key`: random key that signs login sessions (mode 0600).
  - `agent-tls.key` / `agent-tls.crt`: the agent endpoint's key (mode 0600)
    and certificate.
- **Stored hashed:** node agent keys (SHA-256). The plain key is shown once
  when a node is added and never stored.
- **Stored encrypted:** nothing yet. Widget API keys arrive in phase 2 and
  will be stored encrypted.
- **Secrets read:** the admin password, from the file named by
  `OPS_ADMIN_PASSWORD_FILE`.
- **Login:** one local admin. Sessions are signed, `HttpOnly`,
  `SameSite=Strict` cookies valid for 30 days. Repeated failed logins lock the
  client out for 60 s.
- **A standby hub** serves everything read-only and refuses every change.

## Scanner worker

_Not built yet (phase 6)._

- **Access:** _none yet_
- **Listening ports:** none. The worker only connects out to a hub.

## Outbound network access

| Component | Destination | Purpose |
|---|---|---|
| Agent | the hubs listed in `OPS_HUB_URLS` | report status (WebSocket over TLS) |
| Agent | the Docker socket proxy (`OPS_DOCKER_HOST`, normally `127.0.0.1`) | read containers |
| Hub | none | |
| Web UI | the hub it was loaded from | API calls; no third-party scripts, fonts or images |

## What Ops never does

- No telemetry, analytics or usage reporting. The hub's web framework
  (FastAPI) includes optional OpenTelemetry instrumentation; Ops switches all
  of it off in code, ignores the `OTEL_*` / `FASTAPI_OTEL_*` environment
  variables, and installs no exporter.
- No phoning home, no update checks to servers other than the ones listed above.
- No data leaves your network except the outbound calls listed in the table above.
