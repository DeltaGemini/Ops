# Permissions

Everything each Ops component is allowed to do. Every pull request that
changes what a component can access must update this file in the same PR.

Status: **phase 3** (hub, agent, dashboard, node health, service widgets,
alerts, standby hub). Components not built yet are marked as such.

## Agent

Runs on every node. **Read-only**: it never changes anything on the node.

- **Docker API**, through a socket proxy that allows `GET` only. The agent
  itself sends only `GET` requests (there is no code path for any other
  method) to exactly these endpoints:
  - `GET /version`
  - `GET /containers/json?all=1`
  - `GET /containers/{id}/json` (inspect), once per container and again
    every 30 minutes, for the security checks
  - `GET /containers/{id}/stats?stream=false&one-shot=true`, for running
    containers only, every 30 seconds, at most four at a time: CPU,
    memory and network counters for the tiles
  - `GET /images/json?shared-size=1`, only when a hub asks (someone opened
    the image cleanup report), at most once a minute however many hubs
    ask: each image's ID, tags, creation time, size and the part of it
    shared with other images. Image labels and configuration are not
    decoded
  - `GET /containers/{id}/logs?stdout=1&stderr=1&timestamps=1&tail=N`,
    only when the node's owner sets `OPS_CONTAINER_LOGS=on` (off by
    default) and a hub asks for one container's log (someone pressed
    **Show log**): never followed, at most 1,000 lines and 2 MB read, at
    most two at a time, only for a container the agent itself reports

  The recommended socket proxy, `wollomatic/socket-proxy`, is set up in
  `docs/deploy.md` to allow `GET` on exactly the paths above and refuse
  every other path and method. With `tecnativa/docker-socket-proxy` instead,
  use `CONTAINERS=1`, `IMAGES=1` (for the image cleanup report),
  `VERSION=1` (on by default), `POST=0`, everything else off; that allows
  every `GET` under `/containers` and `/images`, including reading files out
  of containers (`/containers/{id}/archive` and `/export`). Either way,
  anything that can reach the proxy can read container environment variables
  and logs, whatever `OPS_CONTAINER_LOGS` says, so keep the proxy bound to
  `127.0.0.1`. To rule out logs, remove `|logs` from the wollomatic
  allowlist. The socket proxy is the only component
  that mounts `/var/run/docker.sock`, read-only.
- **What it reports per container:** id (first 12 characters), name, image,
  image id, state, status text, creation time, published ports, and only
  these labels: `com.docker.compose.project`, `com.docker.compose.service`,
  `org.opencontainers.image.source`, `org.opencontainers.image.version`,
  `org.opencontainers.image.title` and `ops.*`. For the security checks it
  also reports, from each container's inspect data: privileged, user,
  read-only root filesystem, network, PID and IPC mode, added
  capabilities, security options, memory and CPU limits, PID limit, the
  number of devices, and its mounts (type, host path, container path,
  writable). From the statistics it reports only CPU use, memory in use
  and its limit, and network bytes received and sent per second. It never reads or sends environment variables (they are not
  even decoded) or commands.
- **On request from a hub** (answered over the existing connection, kept
  nowhere on the node):
  - the node's image list, as above, for the image cleanup report;
  - with `OPS_CONTAINER_LOGS=on` only, the last lines (100 to 1,000) of one
    container's output, stdout and stderr, with Docker's timestamps.
    Terminal colour codes and other control characters are removed, lines
    are cut at 2,000 characters and the answer at 256 KB (newest lines
    kept). The agent never writes log lines to its own log. Logs can hold
    secrets, which is why this is off unless the node's owner turns it on;
    the hello message tells the hubs whether it is.
- **Host metrics**, every 30 s (`OPS_METRICS_INTERVAL`), from the kernel
  or with `GET` requests to addresses the node's owner configured. While a
  hub asks for live readings (someone has its dashboard open), the agent
  also reads the same sources every 1 to 10 seconds, as the hub asks
  (2 by default), and sends them over its existing connection; a request
  lasts at most 60 seconds unless renewed, so the readings stop by
  themselves. Nothing new is opened or read:
  - **Built in** (`OPS_HOST_METRICS`: `auto`, the default, when Glances
    doesn't answer or is `off`; `on` always; `off` never): reads
    `/proc/stat`, `/proc/meminfo`, `/proc/loadavg`, `/proc/self/mountinfo`,
    `/sys/class/hwmon/*` (temperatures, critical points, fan speeds) and
    `/sys/class/thermal/thermal_zone*`, and calls `statfs` on each mount
    under `OPS_HOST_ROOT` for its size. Read only; no programs run.
  - **Glances** REST API at `OPS_GLANCES_URL` (default
    `http://127.0.0.1:61208`, `off` to disable): `GET /api/5/{cpu,mem,load,fs,sensors}`
    (or `/api/4/…` and `/api/3/…` on older Glances). Reported: CPU %, memory, load,
    filesystem usage per mount (pseudo and container filesystems dropped),
    temperatures and fan speeds.
  - **Custom HTTP sources** listed in `OPS_METRIC_SOURCES` (JSON), for
    sensors Glances can't see, such as a fan controller: one `GET` each,
    one number picked out of the JSON reply. URLs may not contain
    credentials. Redirects are not followed and replies are capped at 1 MB.
- **Read-only mounts** (container deployment): the host's `/etc/hostname`
  and `/etc/os-release`, under `OPS_HOST_ROOT`. Its key file, read-only.
  Optional: host folders mounted read-only under `OPS_HOST_ROOT` (for
  example the host's `/` at `/host`) so built-in metrics can show those
  disks' usage. The agent only reads their sizes; it never lists or reads
  files in them, but whatever you mount is readable by the agent's user,
  so mount only what you want charted.
- **Host files read:** `/proc/uptime`, `/proc/sys/kernel/osrelease`, and,
  only while no hub is reachable, `/proc/net/route` and
  `/sys/class/net/*/operstate`, to record whether the node's own network was
  up during the outage. That record (start, end, up/down) is sent to the hub
  when it reconnects.
- **Listening sockets and LAN address**, with every report, for the
  exposure checks: `/proc/net/tcp`, `tcp6`, `udp` and `udp6` (listening TCP
  sockets, and bound UDP sockets outside the ephemeral range in
  `/proc/sys/net/ipv4/ip_local_port_range`; loopback ones dropped),
  `/proc/net/route` (which interface carries the default route), that
  interface's addresses (read from the kernel over netlink, as `ip addr` does; a
  systemd unit must allow `AF_NETLINK`), and
  whether `/sys/class/net/docker0` exists. Reported: protocol, address and
  port of each socket (no process names: those would need root), the
  private IPv4 addresses of the default-route interface, and whether a
  Docker bridge exists. Nothing is connected to or sent anywhere else.
- **Host networking:** used in the container deployment so the agent sees
  the host's name and listening sockets, and can reach a socket proxy bound
  to `127.0.0.1`.
- **Host report** (only when the agent runs directly on the host, not in a
  container; `OPS_HOST_REPORT=auto`, the default, or `on`/`off`): every 6
  hours, the same fixed commands as the executor's `host_report` that an
  unprivileged user can run: `journalctl` for the SSH units (only with the
  `systemd-journal` supplementary group; otherwise the report says it
  couldn't read them), `apt-get --simulate dist-upgrade` and `apt-get indextargets` or `checkupdates`
  (which downloads the package databases from your mirrors into a private
  temporary copy and leaves the system's alone), and `systemctl is-active`
  for ufw, firewalld and nftables. It reads `/etc/ufw/ufw.conf`,
  `/etc/default/ufw` (enabled, default incoming policy),
  `/var/log/pacman.log` and `/run/reboot-required`. It doesn't run
  `iptables` (that needs root). The report goes to every hub as a
  `host_report` message.
- **Host commands run:** none in a container. Directly on the host, only
  the host report's commands above.
- **Runs as:** a non-root user (uid 65532 in the image).
- **Executor relay (optional):** with `OPS_EXECUTOR_SOCKET` set and
  `/run/ops-executor` mounted, the agent passes signed `exec` messages from
  a hub to the local executor's socket and sends the answer back. It
  can't create or change commands (the executor checks every signature
  itself), and envelopes over 32 KB are refused. Without it, the agent
  answers that the node has no executor.
- **Listening ports:** none. The agent only connects out to a hub.
- **Several hubs:** the agent opens one outgoing connection to every hub
  listed in `OPS_HUB_URLS` (with the matching fingerprint in
  `OPS_HUB_FINGERPRINTS`) and sends each the same reports. It collects once
  and shares the result, so a second hub does not double the reads of
  Docker or the host.

## Executor

Optional. Runs on nodes whose containers Ops may update, as a systemd
service (`config/ops-executor.service`). Without it, Ops only looks.

- **Runs as:** root, as a systemd service on the host (OpenMediaVault only
  lets an administrator run compose commands, Docker Compose needs the
  Docker socket, and the host report reads root-only logs; this way no
  OpenMediaVault password is stored anywhere). The unit adds systemd sandboxing:
  `NoNewPrivileges`, `ProtectSystem=full`, `ProtectHome`, `PrivateTmp`.
- **Command allowlist:** `preview` (read-only: the backend's dry run of the
  exact compose command), `pull_image`, `redeploy_stack` and `rollback`,
  each for one container, resolved to one stack and service,
  `self_update` (only for Ops's own `ops-agent` and `ops-hub` containers),
  `start_container`, `stop_container` and `restart_container` (only when
  the config sets `"container_control": true`; refused otherwise),
  `host_report` (read-only, names no container), `wake` (one
  Wake-on-LAN packet, names no container), and `shutdown` and `reboot` of
  the node (only when the config sets `"power_control": true`; refused
  otherwise; name no container). Anything else is refused.
  There is no shell passthrough and no general Docker API.
- **`self_update`** (same signature checks as every command; audited)
  updates one of Ops's own containers (image named `ops-agent` or
  `ops-hub`, not pinned by digest). It pulls the image and keeps the
  current one as a rollback copy, exactly like `pull_image`, and answers.
  About 3 seconds later, so the answer reaches the hub before the
  connection drops, the executor recreates the container through the
  deploy backend (the same command as `redeploy_stack`), then checks it
  with `docker container inspect --format ... -- NAME` every 3 seconds for
  up to 3 minutes until it is running (and healthy, if it has a health
  check). If it doesn't come up, the executor tags the kept image back
  and recreates the container again, by itself, without any hub. Each
  outcome is written to the audit log as a second `self_update` entry
  (recreated, or rolled back with the reason). Other commands wait while
  this runs. It refuses any other image.
- **`start_container`, `stop_container`, `restart_container`** (off unless
  `container_control` is true in the executor's config; same signature
  checks as every command; audited) run `docker container start|stop|restart
  -- NAME` for one container, and only for a container the deploy backend
  manages (an OpenMediaVault stack, or a Compose project under
  `compose_roots`), found the same way as for an update. Nothing is pulled,
  recreated or written. The executor refuses to stop Ops's own agent or hub
  (images named `ops-agent` or `ops-hub`): nothing could start them again
  from Ops. A stopped container stays stopped until someone starts it,
  unless its restart policy is `always`.
- **Containers sharing a network** (`network_mode: service:X` or
  `container:X`, such as clients behind a VPN container): when
  `redeploy_stack` or `rollback` recreates a container, the executor first
  lists the containers whose network mode is `container:<its id>` (`docker
  container ls --all --quiet --no-trunc`, then `docker container inspect
  --format ...`), and afterwards recreates each of them from its unchanged
  definition (`up -d --no-deps --force-recreate` for that one service,
  through the deploy backend that manages it), so they join the new
  container's network. After `start_container` or `restart_container` it
  restarts them (`docker container restart`). Only containers the deploy
  backend manages are touched; the others are named in the result so you
  can recreate them yourself. The preview of the `up` step names them.
- **`shutdown`, `reboot`** (off unless `power_control` is true in the
  executor's config; same signature checks as every command; audited)
  answer first, then about 5 seconds later run `systemctl poweroff` or
  `systemctl reboot`, with fixed arguments and nothing from the request.
  They are refused while an update, rollback or container action runs on
  the node, and no update starts once one is accepted. If systemd refuses,
  that is written to the audit log as a second entry. They are sent from a
  node's tile or by a named action (see Hub), only by the hub in control,
  and are recorded with the action runs.
- **Backend `none`:** an executor on a node with no containers to update
  (a desktop without Docker, say) can be set to `"backend": "none"`. It
  then refuses every container command and only answers `host_report`,
  `wake`, and `shutdown` and `reboot` when power control is on.
- **`wake`** (only when someone runs a Wake-on-LAN action; same signature
  checks as every command; audited, with the MAC address) sends one UDP
  datagram, the 102-byte magic packet, to the action's broadcast address on
  port 9. The executor accepts only `255.255.255.255` or a private IPv4
  address as the destination, so a packet can't be aimed at the internet.
  It reads nothing and touches no container or file.
- **`host_report`** (the hub in control asks every 6 hours; same signature
  checks as every command; audited) runs only these, with fixed arguments:
  `journalctl --no-pager --quiet --output=short-unix --since=-7d
  --unit=ssh.service --unit=sshd.service` (failed logins: counts, and the 5
  busiest source addresses), `apt-get --simulate -o Debug::NoLocking=1
  dist-upgrade` (pending and security updates, at most 30 package names; it
  installs nothing), `apt-get indextargets --no-release-info "Created-By:
  Packages"` (which package lists apt is configured to download, to spot
  sources it has no list for; it downloads nothing), or `checkupdates` on pacman systems, `iptables -S
  INPUT`, `iptables -S DOCKER-USER`, `ip6tables -S INPUT` (policies and rule
  counts only: no rules are sent), `systemctl is-active` for ufw and
  firewalld, and, for drive health, `smartctl --scan-open --json` and then
  `smartctl --json --info --health --attributes --device=TYPE DEVICE` for
  each drive it lists (at most 16; device names and types are checked
  against a strict pattern first). Only the verdict, model, a few error
  counters, wear, temperature and power-on hours are sent; serial numbers
  are not. It reads the modification times of
  `/var/lib/apt/periodic/update-stamp` and `update-success-stamp`,
  `/var/lib/apt/lists/*Release` (and whether each configured list exists), `/var/log/pacman.log` and whether
  `/run/reboot-required` exists. `ops-executor host-report` prints the same
  report locally. The unit allows `AF_NETLINK` for `iptables`.
- **Checks on every command:** an Ed25519 signature by a hub whose public
  key is in `/etc/ops-executor/config.json` (`hub_keys`); the payload names
  that same hub and this node; issued within `max_skew_seconds` (120 s) of
  the node's clock; a nonce not seen before; a term number at least as high
  as the highest seen. Refusals are answered and logged.
- **Deploy backend calls (OpenMediaVault):** `omv-rpc -u admin Compose
  getFileList` (to confirm the stack is one of OpenMediaVault's),
  `Compose doServiceCommand` with the fixed commands `pull`, `up -d` and,
  for containers sharing a recreated container's network, `up -d --no-deps
  --force-recreate` for that one service, `Exec getOutput` / `Exec isRunning` to follow the
  background job, and `omv-compose-run --dry-run` for previews.
  OpenMediaVault doesn't restrict which compose command is sent, so the
  executor builds these values itself and never takes them from a request.
  Containers whose compose file isn't an OpenMediaVault stack are refused.
  The executor never writes compose files.
- **Deploy backend calls (plain Docker Compose, `"backend": "compose"`):**
  `docker compose --project-name P --project-directory D --file F…
  [--env-file E…] pull -- SERVICE` and `… up -d -- SERVICE` (`… up -d
  --no-deps --force-recreate -- SERVICE` for containers sharing a recreated
  container's network), plus the same
  with `--dry-run` for previews. P, D, F, E and SERVICE come from the labels
  Docker Compose put on the container, and are accepted only when every
  folder and file lies under one of `compose_roots` in the executor's
  config, the files exist, and the names pass strict patterns. Containers
  outside those folders, or not started by Compose, are refused. Compose
  reads the project's files itself; the executor never writes, edits or
  generates them. Compose may read registry credentials and `.env` files
  the project uses. Because the unit sets `ProtectHome=yes`, stacks under
  `/home` and credentials in `/root/.docker` aren't visible unless you
  relax that (see the deploy guide).
- **Compose fallback (`"backend": "omv"` with `compose_roots`, optional):**
  a container OpenMediaVault doesn't manage is then handled exactly like the
  plain Docker Compose backend above (same commands, same checks), but only
  when its project lies under `compose_roots`. Without `compose_roots`,
  such containers are refused as before. Each container goes through the
  backend that recognised it.
- **Docker CLI calls:** `docker container inspect` (the container's compose
  labels and image, and the network mode of each container), `docker
  container ls --all --quiet` (container IDs, to find containers sharing a
  network), `docker container start|stop|restart` (container control only,
  see above), `docker image inspect` (image IDs), and `docker image
  tag`: before an update replaces an image, the old one is tagged
  `ops-rollback/<container>:previous` so it isn't pruned; a rollback tags it
  back to the container's image reference and redeploys. `docker image
  rm ops-rollback/<container>:previous` (no `--force`, and only tags of
  exactly that form): once an hour the executor releases rollback copies
  older than `rollback_keep_days` (7 by default; `0` keeps them until the
  next update) for containers that run their newer image and are running
  and healthy. Docker deletes the image only when no container uses it and
  it has no other name. Each release goes to the audit log as
  `expire_rollback`; it is the executor's own action, not a hub command.
  If Docker no longer has the image a container runs (it was force-removed
  while the container kept running), nothing can be kept: the preview says
  so before you confirm, the update keeps no copy, and any older rollback
  point for that container is forgotten.
- **Files:**
  - `/etc/ops-executor/config.json` (read): node name, hub public keys,
    paths, backend, `compose_roots` (compose backend, or the compose
    fallback), whether container
    control is on, and how many days rollback copies are kept. No secrets.
  - `/var/lib/ops-executor/state.json` (mode 0600): highest term seen,
    recent nonces, one rollback point per container (image reference and
    old image ID).
  - `/var/log/ops-executor/audit.log` (mode 0600, JSON lines): every
    command received and its result, including refusals. Hubs can't read or
    change it.
  - `/run/ops-executor/executor.sock`: Unix socket, mode 0660, owned by
    root and the group in `socket_gid` (the agent container's, 65532). The
    directory is bind-mounted into the agent container.
- **Listening ports:** none. Commands arrive through the local agent over
  the Unix socket, one envelope per connection.
- **Outbound:** none of its own. Pulls are made by Docker, through
  OpenMediaVault, from the registries the stacks name.

## Hubs (primary and standby)

- **Listening ports:**
  - web UI and API: `8080/tcp` (`OPS_HUB_LISTEN`). Plain HTTP by default:
    keep it to the LAN or a VPN. With `OPS_WEB_TLS` it serves HTTPS instead,
    with a self-signed certificate the hub makes or your own certificate
    files (read at start, read-only mount). The security list shows a low
    finding while it's plain HTTP, and warns before your own certificate
    expires.
  - agent endpoint: `8443/tcp`, TLS with a self-signed certificate that
    agents pin by fingerprint (`OPS_AGENT_LISTEN`). It serves only
    `/agent/v1/connect`, the scanner worker's `/worker/v1/*` (answered only
    by the hub in control; see Scanner worker) and, on the primary,
    `/peer/v1/checkin` and `/peer/v1/setup` (below).
- **Live tiles:** while a browser has the dashboard open (the
  `/api/v1/live` event stream, admin login only), the hub asks each
  connected agent for readings every `OPS_LIVE_INTERVAL` seconds (2 by
  default, `0` turns it off), renewing the request every 10 seconds. The
  readings go straight to the open dashboards and only the latest one per
  node is kept, in memory; they are never written to `ops.db`.
- **Since your last visit:** the dashboard asks `GET /api/v1/timeline`
  (admin login only, read-only, at most 30 days back) for outages, finished
  update and container jobs, actions and new security findings since the
  browser's last visit. It is worked out from what the hub already keeps;
  nothing new is stored on the hub. The browser keeps the time of its last
  visit in its own local storage (`ops.lastVisit`).
- **Image cleanup report:** `GET /api/v1/images` and
  `POST /api/v1/images/refresh` (admin login only, read-only, allowed on a
  standby too). A refresh asks every connected agent for its image list, at
  most every 30 seconds, and compares it with the containers that node
  reports. The lists are kept in memory only, never in `ops.db`, and are
  gone after a restart. Ops never removes an image.
- **Container logs:** `GET /api/v1/nodes/{node}/containers/{name}/logs`
  (admin login only; device tokens can't; read-only, allowed on a standby
  too) asks that node's agent for the last lines of one container's log and
  passes them to the browser with `Cache-Control: no-store`. Nothing is
  stored and the lines never reach the hub's own log, which records only
  who read which container's log and how many lines. Refused unless the
  node's agent has `OPS_CONTAINER_LOGS=on`.
- **Docker socket and root:** none. The hub never touches Docker and runs as a
  non-root user (uid 10001 in the image).
- **Data directory** (`OPS_DATA_DIR`, `/data` in the image):
  - `ops.db`: SQLite database: layout, theme, tile density, the optional background
    image you upload (PNG, JPEG or WebP, at most 3 MB, copied to a standby
    with the setup), tile icons you upload (PNG or WebP only, checked by
    content, at most 256 KB each and 3 MB in all, copied to a standby with
    the setup and served only to a logged-in admin), nodes and their chart
    settings, last snapshot and metrics per node, metrics history (CPU,
    memory, temperatures, fans and each disk's used space; every sample for
    48 hours, 5-minute averages for 30 days), outage history
    (one year), widget settings, registered standby hubs, term number,
    each container's update policy and which image an automatic update
    last tried, which compose stacks update one container at a time, which role the hub acts in and any takeover (who, when,
    term, when the last takeover copy arrived), the last 200 update and rollback jobs (steps, results, image IDs and
    up to 8 KB of output per step), named actions (for Wake-on-LAN: the
    machine's MAC address, the broadcast address and which nodes send it;
    for shutdown and reboot: the node) and their last 50 runs, which also
    record shutdowns and reboots sent from a node's tile (who, when, which
    node, the result). On a
    standby, the setup part (see below) is replaced by the primary's copy;
    live data and history are its own, from what agents report to it.
  - `backups/ops-YYYY-MM-DD.db`: daily copies of `ops.db` made with
    SQLite's backup API (folder mode 0700, files 0600), the newest
    `OPS_BACKUP_KEEP` (7) kept, older ones deleted. Listed, made and
    downloaded through `GET`/`POST /api/v1/backups` and
    `GET /api/v1/backups/{name}` (admin login only). Widget credentials
    inside stay encrypted; the key below is not copied.
  - `widget-secrets.key`: the key that encrypts widget credentials (mode
    0600), created on first start unless `OPS_SECRET_KEY_FILE` names a file
    you provide.
  - `session.key`: random key that signs login sessions (mode 0600).
  - `sessions.json`: the session generation and the IDs of sessions ended
    by Log out, until they would have expired (mode 0600). No passwords or
    cookies. Kept per hub; a standby doesn't copy it.
  - `command-signing.key`: Ed25519 key that signs commands to executors
    (mode 0600). `ops-hub signing-key` prints its public half for the
    executors' config. Each hub has its own; a standby never sends
    commands.
  - `agent-tls.key` / `agent-tls.crt`: the agent endpoint's key (mode 0600)
    and certificate.
  - `web-tls.key` / `web-tls.crt` (only with `OPS_WEB_TLS=self-signed`): the
    dashboard's key (mode 0600) and certificate, remade when
    `OPS_WEB_TLS_NAMES` changes.
- **Stored hashed:** node agent keys, standby peer keys and device tokens
  (SHA-256). The plain key or token is shown once when it is issued and
  never stored or logged. Device tokens (with their names and scopes) are
  part of the setup a standby copies; when each was last used is kept per
  hub.
- **Device tokens** let companion apps use part of the API with an
  `Authorization: Bearer` header, limited by scope: `read` (the status
  summary, the event stream and the list of actions, without MAC
  addresses), `actions` (run named actions) and `updates` (the image update
  list and Check now). A token never reaches the admin pages, the setup or
  other tokens. At most 20 event streams are open at once.
- **Stored encrypted:** service widget credentials (API keys; AdGuard Home's
  username and password, and qBittorrent's for versions before 5.2), with Fernet (AES-128-CBC and HMAC-SHA256) using
  the widget secrets key above. The API never returns them, only whether a
  tile has them. Keep the key file out of database copies you store
  elsewhere; a standby hub needs the same file.
- **Secrets read:** the admin password (`OPS_ADMIN_PASSWORD_FILE`), the ntfy
  access token if any (`OPS_NTFY_TOKEN_FILE`, read for each alert, never
  logged), the widget secrets key (`OPS_SECRET_KEY_FILE`), the Tailscale
  OAuth client secret if any (`OPS_TAILSCALE_CLIENT_SECRET_FILE`, read for
  each check, never logged or stored; the device list it returns is kept as
  a setting and copied to the standby) and, on a standby, its peer key
  (`OPS_PEER_KEY_FILE`).
- **Own icons (optional):** with `OPS_APP_ICONS_DIR` set, the hub reads
  five fixed file names from that folder (`favicon.svg`, `ops-180.png`,
  `ops-192.png`, `ops-512.png`, `ops-maskable-512.png`) and serves them in
  place of its own icons. Nothing else in the folder is read or served;
  mount it read-only.
- **Setup copies (primary → standby):** the primary serves two endpoints on
  its agent endpoint to hubs registered with `ops-hub add-peer`, each with
  its own key, at most one request per peer and endpoint every 5 s:
  - `GET /peer/v1/checkin`: the standby's name, check-in interval, setup
    version, role and term (and when it took over, if it did) in; the
    primary's name, version, role, term, setup version and the version of
    the last takeover copy it took in, out. The primary records when each
    standby last checked in. If the standby reports that it took over with
    a higher term, the primary becomes read-only (see Takeover below).
  - `GET /peer/v1/setup`: the **setup**: settings (layout, links, theme, tile density,
    the latest image update results, update policies),
    node registrations (name, key hash so the standby can accept agents,
    address, chart settings) and widget settings with their credentials
    still encrypted (the standby needs the same widget secrets key to use
    them). No live data, metrics history or outages. It never includes the
    admin password, the session key, the widget secrets key or the TLS key,
    which are files outside the database.
  - `POST /peer/v1/takeover-copy`: only while the standby is in control
    after a takeover, and only accepted while this primary is read-only
    because of it: the standby's setup (as above) and the update jobs run
    since the takeover, from a term at least as high as the primary's own.
    At most 16 MB.
  A standby answers none of them, and the primary doesn't serve its setup
  while it is read-only.
- **Standby → primary:** every `OPS_PEER_INTERVAL` seconds (default 60),
  the standby connects to `OPS_PRIMARY_URL`, checks the certificate against
  `OPS_PRIMARY_FINGERPRINT` **before** sending its key, and checks in. It
  fetches the setup when the primary's setup version differs from its own,
  and at least once a day, then applies it in one transaction. With the
  request it sends a short digest of each setting it holds
  (`X-Ops-Have-Settings`), so the primary leaves out the unchanged ones. It sends
  nothing else to the primary and never writes to it, except while it is
  in control after a takeover: then it sends its setup and update history
  to `POST /peer/v1/takeover-copy` instead of copying the primary's, and
  only when the primary's copy is out of date.
- **Takeover and hand-back (manual only):** the admin can **take over** on
  the standby (`POST /api/v1/control/take-over`, with a confirmation). It
  raises the standby's term above every term it has seen, and the standby
  then acts as primary: it checks for updates, runs automatic updates,
  sends commands to executors, accepts changes and sends every alert.
  Executors refuse commands from older terms from then on, so the old
  primary can't change anything even before it learns of the takeover.
  When the primary is back it learns of the takeover at the standby's next
  check-in and becomes read-only. Control returns only when the admin
  **takes control back** on the primary
  (`POST /api/v1/control/hand-back`, with a confirmation). That raises the
  term again, and the standby returns to standby at its next check-in. A
  hub never raises its own role: it only steps down on seeing a higher
  term. Which hub acts in which role, the term, and when a takeover
  happened are kept in each hub's database. Jobs run during a takeover
  are marked as such in the update history. ntfy gets an alert for each
  takeover and hand-back.
- **Service widgets:** every minute the hub sends `GET` requests to each
  running, discovered service on an online node, at its discovered address
  or the address set on its tile. Without credentials it only checks the
  service answers. With credentials it reads:
  - Jellyfin: `/System/Info/Public`, `/Items/Counts`, `/Sessions`
  - Immich: `/api/server/ping`, `/api/server/version`,
    `/api/server/statistics` (admin keys) or `/api/assets/statistics`
  - AdGuard Home: `/control/status`, `/control/stats`
  - qBittorrent: `/api/v2/app/version`, `/api/v2/transfer/info`,
    `/api/v2/torrents/info` (filtered to downloading, stalled and errored
    torrents). With an API key (qBittorrent 5.2 or later, sent as
    `Authorization: Bearer`) these are the only requests. With a username and password
    instead, its API needs a session: the one exception to GET only, each
    check first POSTs them to `/api/v2/auth/login` and ends with a POST to
    `/api/v2/auth/logout`. Nothing in qBittorrent is changed. After a
    refused login the hub waits an hour before trying the same credentials
    again, so it never runs into qBittorrent's ban on repeated failed
    logins.
  - Sonarr, Radarr (`/api/v3`), Lidarr, Readarr, Prowlarr (`/api/v1`):
    `/ping`, `system/status`, `queue`, `wanted/missing` (`indexer` for
    Prowlarr), `health`

  Requests time out after 5 s, follow no redirects, ignore proxy settings
  and cap replies at 2 MB. Certificates are checked unless a tile's
  "accept a self-signed certificate" switch is on. Saved credentials go
  only to an address you set for the tile, or to the container's own node:
  an `ops.url` label pointing at another host gets no credentials until you
  set the widget's address. An `ops.url` label is used only if it is an
  `http://` or `https://` address.
- **Service checks:** every minute each hub sends one `GET` to the web
  address of every running container with one, on online nodes: the
  address set on its tile, or the one Ops worked out from its published
  ports or `ops.url` label (`http://` and `https://` only). No credentials
  or cookies are sent, redirects aren't followed, at most 4 KB of the reply
  is read, requests time out after 5 s and certificates aren't checked
  (only whether something answers). Answer times are kept in memory only,
  never in `ops.db`. An address that answered and then fails three checks
  in a row raises a `services` alert. `OPS_SERVICE_CHECKS=off` stops them.
- **Image update checks (primary only):** every `OPS_UPDATE_INTERVAL`
  seconds (6 hours by default; `0` turns the schedule off) and when you
  press Check now (at most once a minute), the primary asks the registry of
  each image a container uses (Docker Hub, GHCR, Quay, lscr.io and so on)
  what its tag points to:
  - anonymously: it fetches a short-lived pull token from the token service
    the registry names (HTTPS only) and sends no username, password or other
    credential, so private images show as "couldn't check";
  - `HEAD` on the tag's manifest every time; `GET` on the manifest list and
    the node's platform manifest only when the tag moved since the last
    check; for version tags (`1.27`, `v2.3.1`), the tag list
    (`/v2/<repo>/tags/list`, at most 20 pages);
  - up to 6 images at a time, at most 2 on any one registry, each image
    asked about once however many node architectures use it; connections
    stay open for the length of one check and are closed after it; an
    `https_proxy` from the hub's environment is used if set;
  - requests time out after 15 s, carry `User-Agent: ops-hub/<version>`,
    cap replies at 4 MB (8 MB per tag list page), check certificates, and
    follow redirects only to `https://` addresses, without sending the
    token to another host;
  - registry hosts come from the image names the nodes report, so the hub
    first checks where a host (and every redirect and token service)
    resolves to: never this machine, link-local addresses (where cloud
    metadata services live) or other unusual addresses, and private
    networks (10/8, 172.16/12, 192.168/16, 100.64/10, fc00::/7) only for
    hosts you list in `OPS_PRIVATE_REGISTRIES`. Images from a refused host
    show as "couldn't check" and aren't scanned.

  Results (image names, tags, digests, newer tags) are stored in the
  database and copied to a standby with the setup; a small digest cache is
  kept in the database too. Nothing is pulled or changed. A container with
  the label `ops.updates=off` is skipped. A standby never contacts
  registries.
- **Commands to executors (primary only):** when you confirm an update or
  rollback on the Updates page, the primary signs each command and sends it
  to the node's agent over its existing connection; nothing new is
  opened. An update is `preview` (before you confirm), then `pull_image`,
  `redeploy_stack`, and a wait of up to 2 minutes for the agent to report
  the container running and not unhealthy (for 30 seconds in a row when it
  has no health check). If that fails and the image had changed, the hub
  sends `rollback` for it. One command at a time per node.
  A failure or unhealthy result sends an ntfy alert if ntfy is set up.
  Ops's own agent and hub containers (images named `ops-agent` or
  `ops-hub`) are updated only when you tick and confirm them, with one
  `self_update` command instead (see the executor): they go last, agents
  after everything else on their node, then hubs one at a time, the hub's
  own container at the very end. The hub then waits up to 5 minutes for
  the agent to report the container running on the new image ID. When the
  hub updates its own container, the job is saved first and finished by
  the restarted hub. Rolling these back from Ops is refused; the executor
  does it by itself when the new image doesn't start.
- **Which containers can be updated (primary only):** when an executor
  refuses a preview because its deploy backend doesn't manage a container
  (or the image is pinned by digest), the hub remembers that for the
  container's current ID and stops offering it on the Updates page. Every
  15 minutes the primary sends a read-only `preview` for containers with an
  update that it hasn't asked about yet (once per container ID), so this
  is known before you tick anything.
- **Start, stop and restart (primary only):** when you confirm one of these
  from a container tile's menu, the primary signs one `start_container`,
  `stop_container` or `restart_container` command for that container, then
  waits up to 2 minutes for the agent to report it running and healthy (or,
  for a stop, no longer running). The job is kept in the same history as
  updates (History page) and a failure sends an ntfy alert if ntfy is set
  up. The hub refuses these for its own hub container and refuses to stop
  its own agent; the executor refuses them all unless its config turns
  container control on.
- **Automatic updates (primary only, opt-in per container):** a container's
  update policy is `manual` by default, which never changes anything. With
  `auto-patch` (only tags that name a version, such as `10.11`) or
  `auto-all` (any tag, including `latest`), the primary runs the same
  commands as a confirmed update, without anyone confirming, when the
  registry has a new image for the tag the container already uses and the
  safety checks allow it (looked at after each update check and every ten
  minutes): a waiting period, 3 days by default, shorter for security
  fixes, and holding new major versions, breaking changes and new critical
  vulnerabilities for you. For these checks the hub reads the new image's
  config (its version label) from its registry, the project's releases
  from GitHub, and CISA's list of exploited vulnerabilities, and compares
  the stored scans; when each image was first seen and what was found is
  kept in the hub's database, not copied to a standby. The same is looked
  up for the containers you tick when you open the update preview. Just
  before updating, it checks that the tag still points to the image it
  checked. It first runs `preview` and skips the container
  if the preview fails or no rollback copy could be kept. Each new image is
  tried once. The job appears in the update history marked automatic and
  can be rolled back; ntfy gets a low-priority note for each automatic
  update and the usual alert when one fails. Automatic updates never change
  a tag or a compose file, never touch Ops's own agent or hub, and never
  run on a standby (the policies are copied to it with the setup and used
  only after a takeover).
- **Release notes (either hub, on request):** when you open a container's
  release notes on the Updates page, the hub you're using sends one
  anonymous `GET https://api.github.com/repos/<owner>/<repo>/releases` for
  the project named in the image's `org.opencontainers.image.source` label
  (GitHub projects only), and keeps the answer in memory for an hour. Same
  limits as the registry checks (15 s timeout, 4 MB cap, certificates
  checked). Besides that,
  only the update preview and automatic updates fetch them. The notes are shown as
  text: HTML in them is dropped, links must be `http(s)`, and images become
  links, so the browser loads nothing from GitHub unless you click a link.
- **Security findings (container configuration):** worked out on each hub
  from what the agents already report; nothing extra is fetched or sent.
  Accepted findings (with an optional reason and expiry) are kept as a
  setting and copied to a standby with the setup; when each finding was
  first seen, and the number of open findings per day for the last 8 weeks,
  are kept in each hub's database.
  The hub in control sends one ntfy alert when new findings of medium
  severity or worse appear (not for accepted ones, and not for what is
  already there when a hub first runs the checks). Each finding links to
  Docker's documentation; the browser opens that link only when you click
  it.
- **Alerts:** a primary hub posts to ntfy (`OPS_NTFY_URL`, `OPS_NTFY_TOPIC`)
  when a node goes offline for about a minute, comes back, or runs within
  5 % of its temperature maximum, when new security findings appear, when its standby stops copying the
  database, when an update or container action fails or containers are
  updated automatically, when an automatic update is held or an urgent
  security update needs you, for a takeover or hand-back, for a shutdown or
  reboot sent from Ops, and when you press "Send a test alert". If you turn
  them on, it also posts when new updates are waiting and when a new major
  version appears, and a daily or weekly summary (all off by default). Each kind can be turned off on the
  Alerts page. A node's offline, back and running-hot alerts can be snoozed
  for up to 30 days from its tile (`PUT /api/v1/nodes/{name}/snooze`,
  admin only; kept as a setting, which the standby copies). A standby posts only when it can't reach the primary, and
  when the primary is back.
- **Login:** one local admin. Sessions are signed, `HttpOnly`,
  `SameSite=Lax` cookies (`Secure` over HTTPS) valid for 90 days and renewed,
  at most once a day, while they are used; with "Keep me signed in" unticked
  the browser drops the cookie when it closes. Lax (not Strict) lets the
  browser send the cookie when you follow a link to the dashboard from
  another page; other sites still can't make changes, because every change
  is a POST, PUT, PATCH or DELETE request, which Lax never sends from
  another site, and no GET request changes anything. Each hub signs its own
  sessions, so you sign in to the primary and the standby separately.
  Repeated failed logins lock the client out for 60 s.
- **A standby hub** (and a primary made read-only by a takeover) serves
  everything read-only and refuses every change, including the node and
  peer commands of `ops-hub` (run those on the hub in control). Service widgets are still checked from the standby, so its tiles
  stay live.

## Scanner worker

The worker (`ops-worker` image) scans container images for known
vulnerabilities with Trivy. Run it on one node with memory to spare. Trivy
is not in the Ops image: a helper container from the official Trivy image
(pinned by digest in your compose file, no network) copies the `trivy`
program into a volume the worker mounts read-only at `/scanner`.

- **Listening ports:** none. The worker only connects out to the hubs.
- **Docker socket and root:** none. It never talks to Docker or the host:
  images are read straight from their registries (`--image-src remote`), so
  it sees only what any anonymous `docker pull` would. It runs as uid 65532
  on a distroless base with no shell.
- **Credentials:** its worker key (`OPS_WORKER_KEY_FILE`, from
  `ops-hub add-worker`); the hub keeps only a hash of it, in the setup, so
  the standby accepts it after a takeover. No registry credentials: private
  images are not scanned.
- **What it asks and sends:** `POST /worker/v1/poll` on the hub in control
  (a hub that isn't answers 409 and the worker asks the other one), which
  returns at most one image as `registry/repository@sha256:…` and a
  platform; after the scan, `POST /worker/v1/results` with severity counts
  and the critical and high vulnerabilities (ID, package, installed and
  fixed versions, title, link). `ops-worker check` uses
  `POST /worker/v1/hello`, which only checks the key.
- **Commands it runs:** only `trivy version` and `trivy image` with fixed
  arguments. The image reference is checked against a strict pattern (a
  digest reference only) before it reaches the command line, behind `--`.
  Trivy's update check and telemetry are off
  (`TRIVY_SKIP_VERSION_CHECK`, `TRIVY_DISABLE_TELEMETRY`).
- **Scanner version:** your choice, in your compose file. Pinned by digest
  (recommended), it changes only when you change it. Following a tag, it
  can be given an automatic update policy like any container; the Updates
  page then warns that each release is installed unchecked (scanner images:
  `aquasec/trivy`, `aquasecurity/trivy`, `anchore/grype`). The worker refuses to run, and the
  hub refuses results from, the compromised releases 0.69.4, 0.69.5 and
  0.69.6 (CVE-2026-33634). The worker only executes the program in
  `/scanner`, which it cannot write.
- **Port scans of the nodes** (`OPS_PORT_SCAN`, on by default on both the
  hub and the worker; `off` on either switches them off): when no image is
  due, `POST /worker/v1/poll` may instead return one node's name and LAN
  address, as its agent reported it. The worker tries a TCP connection to
  every port, 1 to 65535, of that address (256 at a time, 1.5 s each) and
  closes each connection as soon as it opens: nothing is sent or read. It
  refuses any address that isn't private IPv4 (10/8, 172.16/12,
  192.168/16), so it can't be pointed at the internet. Then
  `POST /worker/v1/ports` reports the open ports and how many were refused
  or got no answer. The hub hands out one scan per node a day, inside
  `OPS_SCAN_WINDOW`, and keeps the results in the `port_scans` setting
  (copied to the standby with the setup).
- **Storage:** `/cache` (a named volume): Trivy's vulnerability database
  (about 1 GB once unpacked) and its layer cache.
- **On the hub:** results are kept in the `image_scans` setting, by image
  digest, and copied to the standby with the setup. An image a container
  still runs after its tag moved on keeps being scanned, to compare the new
  one with. Images no longer in use
  are dropped at the next result.

## Outbound network access

| Component | Destination | Purpose |
|---|---|---|
| Agent | the hubs listed in `OPS_HUB_URLS` | report status (WebSocket over TLS); while on a later hub, a TLS handshake with each earlier one every minute |
| Agent | the Docker socket proxy (`OPS_DOCKER_HOST`, normally `127.0.0.1`) | read containers; images and one container's log only when a hub asks |
| Agent | Glances (`OPS_GLANCES_URL`, normally `127.0.0.1`) | read host metrics |
| Agent | each URL in `OPS_METRIC_SOURCES` | read one sensor value each |
| Agent running directly on a pacman host | the mirrors in `/etc/pacman.d/mirrorlist` | `checkupdates`, every 6 hours, for the host report |
| Scanner worker | the hubs listed in `OPS_HUB_URLS` (HTTPS, pinned) | ask for images to scan and report results |
| Scanner worker | each node's LAN address as its agent reports it (private IPv4 only), every TCP port | the daily port scan: a TCP handshake per port, closed at once, nothing sent (`OPS_PORT_SCAN=off` to stop) |
| Scanner worker | the registry of each image it scans (for example `registry-1.docker.io` and `auth.docker.io`, `ghcr.io`, `lscr.io`) and the CDN hosts they redirect to | read the image's manifests and layers: anonymous, read-only |
| Scanner worker | `mirror.gcr.io` and `ghcr.io` (and the hosts they redirect to) | download Trivy's vulnerability database (and, for images with Java packages, its Java database); Trivy checks for a newer one before a scan when its copy is older than its next scheduled update |
| Hub | each discovered service's address on your network | service widgets (reachability, and stats once credentials are set) |
| Either hub | each running container's web address (its tile's address, or the one Ops worked out) | service checks: one GET a minute, nothing sent, answer time kept in memory (`OPS_SERVICE_CHECKS=off` to stop) |
| Hub | your ntfy server (`OPS_NTFY_URL`), if configured | alerts |
| Hub in control (the primary, or the standby after a takeover) | the registry of each image in use (for example `registry-1.docker.io` and `auth.docker.io`, `ghcr.io`, `lscr.io`, `quay.io`) and the CDN hosts they redirect to | image update checks: anonymous, read-only, every 6 hours by default and on Check now |
| Executor (when a Wake-on-LAN action runs) | the action's broadcast address on your network (`255.255.255.255` or a private address), UDP port 9 | one magic packet per run; nothing is received |
| Hub in control | `api.tailscale.com`, only if `OPS_TAILSCALE_CLIENT_ID` is set | Tailscale device checks every 4 hours: an OAuth token (client credentials), then the device list. The OAuth client should have only the devices read scope; Ops never changes anything in your tailnet |
| Either hub | `api.github.com` | release notes, when you open them or an update preview on the Updates page, and for new images of containers that update automatically; anonymous, cached for an hour |
| Hub in control | `raw.githubusercontent.com` | CISA's public list of exploited vulnerabilities, whole, every 12 hours while updates are waiting and a scanner worker is registered; nothing about your images is sent (`OPS_EXPLOITED_LIST=off` to stop) |
| Standby hub | the primary's agent endpoint (`OPS_PRIMARY_URL`) | copy the setup (TLS, pinned); while in control after a takeover, send its setup and update history there instead |
| Web UI | the hub it was loaded from | API calls |
| Web UI (your browser) | the icon CDN, `https://cdn.jsdelivr.net` by default (`OPS_ICON_CDN`; `off` switches it off) | tile icons, and the icon lists the icon picker searches. Requests carry no cookies and no referrer, but the CDN can see your browser's IP address and which icons it asks for. Nothing else is loaded from outside: no third-party scripts or fonts (the Jefferies and Occupation themes' font is bundled), and the page's Content-Security-Policy allows only this one origin for images and fetches |

## What Ops never does

- No telemetry, analytics or usage reporting. The hub's web framework
  (FastAPI) includes optional OpenTelemetry instrumentation; Ops switches all
  of it off in code, ignores the `OTEL_*` / `FASTAPI_OTEL_*` environment
  variables, and installs no exporter.
- No phoning home. The only outside lookups are the image registry checks,
  the release notes and the list of exploited vulnerabilities listed above (plus the optional Tailscale
  device check, which talks only to Tailscale's API with your own client); Ops never checks for
  updates to itself on any other server.
- No data leaves your network except the outbound calls listed in the table above.
  The hub itself never contacts the icon CDN; only browsers showing the
  dashboard do, as with other homelab dashboards.
