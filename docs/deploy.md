# Deploying Ops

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
# Key that encrypts service API keys in the database. Keeping it outside the
# data folder means a copy of the database alone reveals nothing.
sudo sh -c 'umask 077; python3 -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())" > /srv/ops-secrets/widget_secrets_key'
sudo chown 10001:10001 /srv/ops-secrets/widget_secrets_key
```

If you leave out `OPS_SECRET_KEY_FILE`, the hub creates
`widget-secrets.key` in its data folder on first start instead.

## 2. The hub

Example compose service. If your platform manages compose files for you
(for example OpenMediaVault's compose plugin), paste it there rather than
writing files by hand.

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
      # Optional alerts through your own ntfy server (see section 6):
      # OPS_NTFY_URL: https://ntfy.example.internal
      # OPS_NTFY_TOPIC: ops-alerts
    ports:
      - "8080:8080"   # web UI and API (plain HTTP unless OPS_WEB_TLS is set)
      - "8443:8443"   # agent endpoint (TLS, pinned by fingerprint)
    volumes:
      - ops-hub-data:/data
      - /srv/ops-secrets/admin_password:/run/secrets/admin_password:ro
      - /srv/ops-secrets/widget_secrets_key:/run/secrets/widget_secrets_key:ro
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

### HTTPS for the dashboard

By default the dashboard is plain HTTP, so your password, session and
device tokens cross the network unencrypted. That's fine on a network you
trust or over a VPN such as Tailscale, which encrypts traffic itself;
otherwise switch on HTTPS with `OPS_WEB_TLS`. The port stays the same, so
open `https://` instead of `http://` afterwards.

- **Your own certificate** (recommended): `OPS_WEB_TLS: files` with
  `OPS_WEB_TLS_CERT_FILE` and `OPS_WEB_TLS_KEY_FILE` pointing at a mounted,
  read-only certificate (full chain) and key, for example from
  `tailscale cert hub-a.example.ts.net` or an ACME client. The hub reads them
  when it starts, so restart it after renewing; the security list warns 14
  days before the certificate expires.

  ```yaml
      environment:
        OPS_WEB_TLS: files
        OPS_WEB_TLS_CERT_FILE: /run/secrets/web.crt
        OPS_WEB_TLS_KEY_FILE: /run/secrets/web.key
      volumes:
        - /srv/ops-secrets/web.crt:/run/secrets/web.crt:ro
        - /srv/ops-secrets/web.key:/run/secrets/web.key:ro
  ```

  The key file must be readable by the container's user (UID 65532).

- **Self-signed:** `OPS_WEB_TLS: self-signed` makes a certificate in the
  data folder, valid for `localhost`, `127.0.0.1`, the hub's name and any
  names or addresses you list in `OPS_WEB_TLS_NAMES` (comma-separated, such
  as `hub-a.example.internal,192.0.2.10`). Traffic is encrypted, but nobody
  vouches for the certificate, so each browser warns once until you accept
  it.

The agent endpoint (8443) is unaffected: agents keep pinning its own
certificate. The session cookie is marked `Secure` over HTTPS.

#### Behind a reverse proxy

If a reverse proxy (Caddy, Traefik, nginx) serves the dashboard, tell the
hub which address the proxy connects from:

```yaml
    environment:
      OPS_TRUSTED_PROXIES: 192.0.2.5        # or a network, 172.16.0.0/12
```

Only a listed proxy is believed about the visitor's address, scheme and
host (`X-Forwarded-For`, `X-Forwarded-Proto`, `X-Forwarded-Host`). Without
it every request seems to come from the proxy, so five wrong passwords from
anyone lock everyone out for a minute, and the session cookie isn't marked
`Secure`. If the proxy can't send `X-Forwarded-Proto`, set
`OPS_COOKIE_SECURE: "on"`.

Changes (anything but reading) made with the session cookie must come from
the dashboard's own address: a page on another port or another host of the
same site can't make them. If the address in the browser differs from what
reaches the hub and the proxy doesn't pass `X-Forwarded-Host`, list it in
`OPS_ALLOWED_ORIGINS` (for example `https://ops.example.internal`).

#### Signing out

**Log out** (the button at the top right) ends that browser's session on
the hub as well, so a copied cookie stops working. **Log out everywhere**
ends every session on this hub. Changing the admin password file does the
same. Sessions are per hub: sign out on each hub you use.

### Install on a phone

The dashboard is an installable web app. In Chrome (or another Chromium
browser) on Android, open the dashboard and choose **Install app** or **Add
to Home screen**; on iOS, Safari's **Share → Add to Home Screen**. It then
opens full screen with its own icon, the status bar takes the theme's
header colour, and long-pressing the icon offers Updates, Alerts and
Actions.

Browsers install it as a full app only from a secure origin: HTTPS with a
certificate the phone trusts, such as one from `tailscale cert` (above).
Over plain HTTP, or with a self-signed certificate, you get a shortcut that
opens in a browser tab instead. Each hub is its own app (its own address);
install the primary's, and the standby's too if you want it at hand while
the primary is down.

Notifications come from ntfy (section 6): subscribe to your topic in the
ntfy app. Ops itself sends no push notifications and the installed app
does no background work.

### Your own icon

To use your own favicon and app icon instead of Ops's, put the files in a
folder on the hub's host and mount it read-only, pointing
`OPS_APP_ICONS_DIR` at it:

```yaml
    environment:
      OPS_APP_ICONS_DIR: /app-icons
    volumes:
      - /path/on/host/app-icons:/app-icons:ro
```

The hub serves only these names from the folder; any you leave out keep
Ops's own icon:

| File | Used for |
|---|---|
| `favicon.svg` | browser tab (an SVG; it may embed a PNG) |
| `ops-180.png` | iPhone and iPad home screen (180 × 180 px) |
| `ops-192.png` | Android home screen (192 × 192 px) |
| `ops-512.png` | install dialog and splash screen (512 × 512 px) |
| `ops-maskable-512.png` | Android adaptive icon (512 × 512 px, the artwork inside the central 80 %) |

Phones keep an installed app's icon: remove the app from the home screen
and install it again to pick up a new one.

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
      - "127.0.0.1:2375:2375"   # reachable from this host only

  ops-agent:
    image: ghcr.io/OWNER/ops-agent:0.41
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
      OPS_GLANCES_URL: http://127.0.0.1:61208   # or off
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
Environment=OPS_GLANCES_URL=http://127.0.0.1:61208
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

## 5. Check

Open `http://hub-a.example.internal:8080`, log in with the admin password,
and each node appears with its containers. Use **Edit** (in the header,
next to the hub's name) to group,
reorder, resize and hide tiles; the layout is stored on the hub, so every
device shows the same one.

The resize button cycles a tile through small, medium and large. Node tiles
have a fourth size, **strip**: one slim tile per node with CPU, RAM,
temperature and uptime, for a row of nodes across the top of a dashboard.

By default every section uses the same columns: six on a desktop, then
four, two and one as the screen narrows. A small tile takes one column, a
medium one two (node tiles start medium, so three nodes share a row) and a
large one three (a whole row at four columns). So a tile of a given size is
the same width in every section, and stays that width while you edit the
layout. The last row of a section may be partly filled.

A section can instead set its own number of tiles per row (1 to 8): while
editing, choose it in the menu next to the section's name ("Auto per row"
is the default above). Its tiles then share the row equally, a medium tile
still takes two columns and a large tile the whole row. On a narrow screen
the section shows fewer per row, so tiles never get too small to read.

**Tile density.** The theme menu has a **Tiles** choice: *Compact* packs
tiles tightly, with small icons, names in Title Case, the state on the name
line, boxed stats and a short chart legend (*+N more* shows the rest). The
container's status and ports move to the tooltip on its name, and a widget
that doesn't answer shows a bar where its stats go, with the reason in its
tooltip. *Comfortable* is the roomier layout with the status line. *Theme
default* leaves it to the theme: Jefferies is compact, the others are
comfortable. The choice is stored on the hub, like the theme.

While editing, the header holds **Save**, **Cancel** and **Add** (a group, a
link, the Updates or Security widget). On a phone, Actions, History, the
theme and Log out are in the ⋮ menu next to Updates and Alerts, and
container tiles show only their name and state until you turn on tile
details with the chart button next to **Edit** (lit while on, crossed out
while off; remembered per browser). The section chips scroll along over
the tiles on a frosted, translucent bar, so the tiles and background stay
faintly visible behind them. A page left open after the hub is updated
says so and offers **Reload**. On a computer the search box has the focus
when the dashboard opens, so you can type a name straight away (`/` jumps
back to it later). Search also works while you edit the layout, hidden
tiles included, so you can find one tile to change it; a search you typed
before clicking **Edit** stays. Dragging a match moves only that tile, and
the tiles the search leaves out stay where they were.

**Problems only.** The funnel button next to **Edit** shows just the
tiles that need attention: nodes that are offline or running hot, disks
over 90 % full or forecast to fill within 30 days, unhealthy, restarting or
paused containers, services that don't answer, and the Security widget
while critical or high findings are open. Sections with nothing to show
are left out. It works with search, is off while you edit, and is
remembered per browser, so a phone can open on problems while a computer
shows everything.

To see what an agent would report without connecting to a hub:

```bash
OPS_DOCKER_HOST=tcp://127.0.0.1:2375 ops-agent -once
```

## 6. Node health, alerts and service widgets

**Disk forecast.** The hub keeps each disk's used space with the other
metrics, and once an hour fits a straight line through the last two weeks.
A disk that will be full within 60 days shows "full in N d" on its node's
tile (the summary notification lists those within 30 days). Disks that
aren't growing, or have less than two days of history, get no forecast.

**Metrics.** The agent reads CPU, memory, load, disks, temperatures and fan
speeds itself, from the kernel (`/proc` and `/sys`), so nothing else needs to
run on the node. With the default `OPS_HOST_METRICS=auto` it uses
[Glances](https://github.com/nicolargo/glances) instead when Glances answers
at `OPS_GLANCES_URL`, and falls back to its own reading when it doesn't.
`OPS_HOST_METRICS=on` always uses the built-in reading; `off` never does.

In a container, the built-in reading sees the host's CPU, memory and
sensors without extra mounts. To chart disks, mount the host folders whose
disks you want under `OPS_HOST_ROOT`, read-only. The simplest is the whole
host:

```yaml
    volumes:
      - /:/host:ro
```

or only the mounts you care about, such as `- /srv:/host/srv:ro`. Disks
are shown under their host paths (`/srv/data`, not `/host/srv/data`). The
agent reads only each filesystem's size; whatever you mount is still
readable by the agent's user, so mount no more than you want charted. An
agent running directly on the host (section 4) sees every mount.

If Glances runs on the node in web server mode (`glances -w`, port 61208),
check it answers (`/api/5` is Glances 5; use `/api/4` on Glances 4):

```bash
curl -s http://127.0.0.1:61208/api/5/sensors
```

Glances 5 listens on `127.0.0.1` only by default. In a container with a
published port that means nothing answers from outside it; add
`-B 0.0.0.0` to its options (for example `GLANCES_OPT=-w -B 0.0.0.0`).

If Glances runs in a container with the host's root mounted at `/rootfs`,
`/hostfs`, `/host` or `/mnt/root`, the agent shows host paths (`/srv/data`
rather than `/mnt/root/srv/data`) and hides the files Docker mounts into
every container (`/etc/hostname` and friends). Nodes without temperature or
fan sensors chart CPU and memory use instead.

Single-board computers often report a shutdown point (110 °C on a Raspberry
Pi) rather than where they throttle, so on arm the temperature scale stops at
85 °C unless the sensor reports something lower or you set it in **Chart
settings**.

For a sensor Glances can't see, such as a fan driven by its own controller,
add a custom source. Each one is a `GET` to a JSON endpoint and a dot path to
one number in the reply:

```yaml
      OPS_METRIC_SOURCES: >-
        [{"name": "Case fan", "kind": "fan", "unit": "%",
          "url": "http://127.0.0.1:5000/status", "field": "fan.duty"}]
```

`kind` is `fan` (unit `rpm` or `%`) or `temperature` (unit `C` or `F`;
Fahrenheit is converted). An optional `max` sets the sensor's maximum.

**Charts.** A node tile at medium size or larger shows temperature and fans
for the last 2 hours, 24 hours or 7 days. Temperature is scaled to the
sensor's critical point, or 85 °C on ARM and 100 °C otherwise until you set
it. Linux doesn't report rated fan speeds, so each fan is scaled to the
highest speed seen until you set its maximum under **Chart settings**.
There you can also switch off temperature sensors and fans you don't care
about (for example a disconnected fan header reading 0 rpm): they are then
not shown on the tile, charted or used for temperature alerts. Their
history is still recorded, so switching one back on brings its chart back.

**Outages.** When the hub hears nothing from a node for about a minute it
records an outage. When the agent reconnects it adds its own account: how
long it couldn't reach the hub, and whether the node's own network link and
default route were up. Both appear on the Alerts page.

**Alerts.** Point the hub at your own [ntfy](https://ntfy.sh) server with
`OPS_NTFY_URL` and `OPS_NTFY_TOPIC`. If the server needs an access token,
put it in a file and set `OPS_NTFY_TOKEN_FILE`. Only the primary hub sends
alerts (a standby only while it can't reach the primary). Use **Send a test
alert** on the Alerts page to check.

Under **Send a notification when** on the Alerts page, tick the kinds you
want. The standby follows the same choices.

| Kind | Default |
|---|---|
| A node goes offline (for about a minute) or comes back | on |
| A hub goes offline or comes back | on |
| A hub takes over or hands control back | on |
| A node is within 5 % of its temperature maximum | on |
| A disk is nearly full (90 %), critically full (97 %) or filling up fast (full within 3 days at its current rate) | on |
| New security findings of medium severity or worse | on |
| An update or container action fails | on |
| Containers are updated automatically | on |
| An automatic update is held for you, or an urgent security update needs you | on |
| A shutdown or reboot is sent from Ops | on |
| New updates are waiting (ones Ops can apply and won't apply by itself) | off |
| A new major version is available | off |
| Daily summary, at 08:00 | off |
| Weekly summary, Mondays at 08:00 | off |

Disk alerts use the same percentage as `df`, so space reserved for root
counts as used: at 100 % nothing but root can write, and containers start
failing. Each disk alerts once per level, and again only after it has
dropped below 85 %. A critically full disk also shows as a banner on the
dashboard.

A summary lists nodes online, outages in the period, updates waiting, new
major versions, open security findings and disks over 85 % full. 08:00 is
the hub's local time: set `TZ` on the hub container (for example
`TZ: Asia/Tokyo`) if it runs on UTC. The first one comes at the next
08:00 after you turn it on.

**Snoozing a node.** While you work on a node, open the menu on its
status chip and choose **Snooze alerts** for 8 hours, a day or a week.
Its offline, back-online and running-hot notifications stop until then;
outages are still recorded and shown. The tile shows how long is left, and
**Resume alerts** in the same menu ends the snooze early. A snooze is a
setting, so the standby follows it too.

Each waiting update and major version is announced once. When you turn
either on, what is already waiting isn't announced again: only what turns up
after that.

**Service widgets.** Every discovered service gets a reachability check.
For Jellyfin, Immich, AdGuard Home, qBittorrent, Sonarr, Radarr, Lidarr,
Readarr and Prowlarr, open **Edit**, press the key button on the tile and
paste an API key (AdGuard Home: the username and password of its web
interface). The hub must be able to reach each service at the address
shown; set another one on the tile if not. Credentials are stored
encrypted and never shown again.

qBittorrent shows download and upload speed, torrents downloading, and
stalled or errored torrents and a firewalled connection when there are
any. With qBittorrent 5.2 or later, use an API key: **Tools → Options →
Web UI → API Key**, press **Generate API key** and copy it (Ops 0.41.2 or later; 0.41.1
sent the key in a header qBittorrent ignores). Older versions
have no API key: leave it empty and enter the Web UI's username and
password. That API needs a session, so every minute the hub logs in,
reads, and logs out again; qBittorrent bans an address after a few failed
logins, so after a refused password the hub waits an hour before trying it
again (saving a new one tries straight away). If qBittorrent's **Bypass
authentication for clients in whitelisted IP subnets** covers the hub,
any username and password will do.

### Container alerts and service checks

**Container alerts.** The hub watches each node's container list and sends
a `containers` alert when a container turns unhealthy for two minutes (and
again when it's healthy), restarts twice within ten minutes or stays stuck
restarting, or stops with an error exit code. Exit codes 0, 130 and 143
mean a container was asked to stop and stay quiet. Containers unhealthy or
restarting right now are also listed under **Live** on the Alerts page.

**Service checks.** Once a minute each hub sends one `GET` to the web
address each running container's tile opens. The tile shows how long it
took ("Web 42 ms"). An address that has answered and then fails three
checks in a row shows **Not answering** and sends a `services` alert, and
another once it answers. Login pages (401, 403) and missing pages (404)
count as answering; only server errors (5xx) and no answer count as down.
Addresses that have never answered are left alone: Ops guesses some from
published ports, and a database port never answers HTTP. Set your own
address on a tile if Ops guessed the wrong one, or `OPS_SERVICE_CHECKS=off`
to stop the checks.

### Since your last visit

When you come back to the dashboard after at least 15 minutes away, a card
at the top lists what changed meanwhile: nodes and hubs that went offline
or came back, updates and container jobs (and which failed), actions such
as a wake or a reboot, and new security findings. **Dismiss** hides it
until something new happens. Each browser remembers its own last visit,
so a phone and a desktop each see what they missed. Nothing is shown on
a browser's first visit.

### Container logs (optional)

With `OPS_CONTAINER_LOGS=on` in a node's agent, container tiles on that
node get **Show log…** in their state menu: the last 100 to 1,000 lines of
the container's output, read from the node when you ask (every 5 seconds
with **Follow**), with lines from the error stream marked and a filter. The
lines go from the agent through the hub to your browser and are never
stored or written to any log; the hub only logs who read which
container's log. It is off by default because logs can hold passwords and
tokens. The socket proxy must allow `GET /containers/{id}/logs`, as the
example in section 3 does (`CONTAINERS: 1` on `tecnativa/docker-socket-proxy`).
For a log viewer that keeps history, run one in your deploy backend and
link it from a tile.

### Live tiles

While the dashboard is open, CPU, memory, temperature and disk readings on
the tiles update every 2 seconds (`OPS_LIVE_INTERVAL` on the hub). The hub
asks the agents for these quick readings only while someone is watching,
over the connection they already hold, and passes them straight to the
browser without storing them. Charts, outages and alerts keep using the
stored metrics (`OPS_METRICS_INTERVAL` on the agent, 30 seconds by
default). Agents before 0.16 ignore the request, so their tiles update
with the stored metrics as before. Container CPU and memory still update
with each container snapshot.

## 7. Image updates

The primary hub checks every image your containers use against its
registry: every 6 hours, and when you press **Check now** on the Updates
page (the download arrow in the header; its badge counts what's waiting).
It only looks: nothing is pulled or recreated. It checks up to 6 images
at a time (2 per registry) and the Check now button counts them as it
goes, for example "Checking (12 of 40)…". Version tags such as
`1.27` or `11.4.5` are also compared with higher versions of the same shape. Updating containers from
Ops comes in a later version.

| Status | Meaning |
|---|---|
| Update: new image for this tag | the tag (for example `latest` or `0.3`) now points to a newer image than the one the container runs |
| New tag: `1.29` available | the container runs the newest `1.27`, and a higher version tag of the same shape exists (`1.29`, not `1.29-alpine` or `latest`). Listed under **Newer tags available** and not counted as waiting: Ops can't change a tag, so you move to it in your deploy backend |
| Major: `17` available | only a higher **major** version exists (the first number changed, for example a database from 14 to 17). Listed separately and not counted as waiting: major upgrades often need steps of their own, such as a data migration |
| Update: pulled, not recreated | a newer image was pulled but the container still runs the old one: recreate it (in OpenMediaVault, **Up** on the stack) |
| Couldn't check | image built locally or private (registries answer both the same way), registry unreachable or rate limit reached; the reason is shown |
| Up to date | the container runs the newest image for its tag |

Some images offer more than one build for an architecture, such as amd64
v2 and v3 builds for newer processors, and Docker pulls the one that suits
the node. A container running any of them counts as up to date.

Checks are anonymous and light: one `HEAD` request per image and node
architecture, which Docker Hub doesn't count against its pull limit;
manifests are fetched only when a tag moved. The standby shows the
primary's results, copied with the setup, and never contacts registries.

- Change the schedule with `OPS_UPDATE_INTERVAL` (seconds; `0` for Check
  now only).
- Skip a container with the label `ops.updates=off`.
- Show a summary on the dashboard: **Edit**, then **Add** → **Updates
  widget**. Container tiles show an **Update** badge either way.
- **Release notes** appear when the image says where its source lives (the
  `org.opencontainers.image.source` label). For GitHub projects they open
  in a dialog: the releases newer than the version the container runs when
  the image reports it (`org.opencontainers.image.version`, as linuxserver
  images do), otherwise the latest few. The hub fetches them from GitHub
  only when you open them (anonymous; GitHub allows 60 requests an hour)
  and keeps them for an hour. Other projects get a plain link.
  Releases whose notes mention breaking changes, removals or a required
  migration get a **Possibly breaking** box with those lines, and a note
  at the top of the dialog. It is only a hint: notes that don't say so
  can still change something you rely on.

### Image cleanup

Updates leave old images behind. Under **Image cleanup** at the bottom of
the Updates page, Ops lists, per node, the images no container uses
(stopped containers count as users) and how much space removing them
would free. It reads each node's image list when you open the section or
press **Read again**, through the agent's socket proxy (`GET` only, which
needs `/images/json` allowed on the proxy, or `IMAGES: 1` on
`tecnativa/docker-socket-proxy`), and keeps the lists in memory only. A node
that is offline shows the last list read, greyed out.

- **Untagged** images are older versions an update replaced:
  `docker image prune` on the node removes them all.
- **Tagged** images no container uses: remove single ones with
  `docker image rm NAME:TAG`.
- **Rollback copies kept by Ops** (`ops-rollback/NAME:previous`) are listed
  apart: removing one takes away the rollback of that container's last
  update. `docker image prune -a` removes them too. The executor releases
  each one by itself 7 days after the update, once the container runs the
  new image and is healthy (see "Rollback copies" below).

Apart from releasing its own rollback copies, Ops never removes an image. Sizes count layers shared with other
images only once where Docker says how much each image shares, so the
total is a range; it is "up to" a size when Docker doesn't say.

## 8. Standby hub (optional)

A second hub on another node keeps the dashboard up when the primary's node
is down. Agents report to both hubs at once, so each has the live state and
keeps its own history. The standby copies only the **setup** from the
primary: layout, links and theme, node registrations and chart settings,
and widget settings. Changes are made on the primary; the standby's
dashboard is read-only. It never takes over by itself; see
[Taking over](#taking-over-and-handing-back) below.

Every `OPS_PEER_INTERVAL` seconds (60 by default) the standby checks in
with the primary. The check-in tells each hub the other is alive and
carries a version of the primary's setup; the standby fetches the setup
when that version changes, and at least once a day. It says which settings
it already holds, so only the ones that changed travel (an update check
doesn't send the background image again); the daily copy is complete.

**On the primary**, register the standby. The key is printed once:

```bash
docker exec ops-hub ops-hub add-peer hub-b
```

Store the **peer key** in a file on the standby node, readable only by uid
10001, and give the standby the **same widget secrets key file** as the
primary, so it can use the service credentials in the copied setup:

```bash
sudo install -d -m 0750 /srv/ops-secrets
read -rsp "peer key: " k && echo && printf '%s' "$k" | sudo tee /srv/ops-secrets/peer_key >/dev/null
sudo chown 10001:10001 /srv/ops-secrets/peer_key && sudo chmod 0400 /srv/ops-secrets/peer_key
```

Copy `admin_password` and `widget_secrets_key` from the primary the same
way (same owner and mode).

**On the standby node**, deploy the same image in standby mode:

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
      OPS_PRIMARY_FINGERPRINT: sha256:CHANGE_ME_PRIMARY_FINGERPRINT
      OPS_PEER_KEY_FILE: /run/secrets/peer_key
      OPS_ADMIN_PASSWORD_FILE: /run/secrets/admin_password
      OPS_SECRET_KEY_FILE: /run/secrets/widget_secrets_key
      # Optional: the same ntfy settings as the primary, so the standby can
      # alert while the primary is unreachable.
      # OPS_NTFY_URL: https://ntfy.example.internal
      # OPS_NTFY_TOPIC: ops-alerts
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

Check it: `docker logs ops-hub` shows "copied the setup from hub-a", and the
standby's dashboard says it "copies its setup from hub-a (last copy just
now)".

**Agents:** list both hubs, with both fingerprints in the same order. Get
the standby's with `docker exec ops-hub ops-hub fingerprint` on the
standby. The agent reports to every hub listed, each over its own
connection.

```yaml
      OPS_HUB_URLS: wss://192.0.2.10:8443,wss://192.0.2.11:8443
      OPS_HUB_FINGERPRINTS: sha256:CHANGE_ME_PRIMARY,sha256:CHANGE_ME_STANDBY
```

**Alerts:** the primary sends them. The standby records outages too, but
only sends alerts while it can't reach the primary: then it says so once,
and covers node alerts until the primary is back. The primary likewise
alerts if the standby stops checking in. If both hubs lose sight of each
other but both still run, both send alerts for that time.

**Cost:** a check-in is a few hundred bytes; the setup is a few kB and is
fetched only when it changes or once a day. Each agent sends its reports
twice, once per hub. Each hub keeps its own history, so on each node the
database grows as it did with one hub.

### Taking over and handing back

When the primary is down and you need to make changes (or updates to run),
log in to the standby and choose **Take over…** in its banner, then
confirm. The standby raises its term and becomes the hub in control: it
checks for updates, runs automatic updates, accepts changes and sends every
alert. Executors refuse commands from the old term from then on.

When the primary comes back it learns of the takeover at the standby's next
check-in (within `OPS_PEER_INTERVAL`) and becomes read-only. Its banner says
who took over and when, and from then on it receives a copy of the
standby's setup and of the updates run during the takeover at every
check-in. Nothing is handed back by itself: when you're ready, log in to the
primary and choose **Take control back…**. The primary starts a new term and
the standby returns to standby at its next check-in. If the standby isn't
checking in at that moment, changes made on it since the last copy are lost;
the dialog says when that copy arrived.

Both hubs need Ops 0.5.5 or later for this.

## 9. Updating containers from Ops (executor, optional)

Without an executor Ops only looks. With one, the primary hub can update a
container you tick on the Updates page: it shows a preview (the exact
commands are under **Show More**), and after you confirm it pulls the
image, recreates just that service, waits for it to be healthy, and keeps
the old image so you can roll back. See `PERMISSIONS.md` for everything the executor can do.

The executor is a host service, not a container: it runs as root under
systemd so it can run the deploy tool without a stored password. It has two
deploy backends, set with `backend` in its config:

- `omv` (default): OpenMediaVault's compose plugin, for containers that
  belong to one of its stacks.
- `compose`: the plain Docker Compose command line (`docker compose`, v2.17
  or newer for previews), for any node with Docker. It updates a container
  through the project its compose labels name, using that project's own
  files, and only when the project lies under one of the folders listed in
  `compose_roots`:

  ```json
    "backend": "compose",
    "compose_roots": ["/srv/stacks"],
  ```

  The executor never edits your compose files: keep editing them as you do
  now; Ops only runs `pull` and `up -d` for one service. The unit sets
  `ProtectHome=yes`, so for stacks under `/home`, or images from a private
  registry whose login is in `/root/.docker`, add a drop-in
  (`systemctl edit ops-executor`) with `ProtectHome=read-only`.

- `omv` with `compose_roots`: OpenMediaVault first, and plain Docker
  Compose for containers OpenMediaVault doesn't manage, such as a project
  you started yourself with `docker compose up` from its own folder, when
  that folder lies under one of `compose_roots`:

  ```json
    "backend": "omv",
    "compose_roots": ["/srv/projects"],
  ```

  `ops-executor check` then shows `compose fallback: on`. The same rules as
  the `compose` backend apply to those containers. Leave `compose_roots`
  out to keep the executor on OpenMediaVault only.

On each node whose containers Ops should update:

1. **Get the hubs' public keys.** On each hub's node (primary and standby):

   ```sh
   docker exec ops-hub ops-hub signing-key
   ```

   It prints `{"<hub name>": "<public key>"}`. These are public keys, not
   secrets.

2. **Install the binary and unit** from the release (pick `arm64` or
   `amd64`), and check the checksums against `SHA256SUMS`:

   ```sh
   install -m 0755 ops-executor-linux-arm64 /usr/local/bin/ops-executor
   install -m 0644 ops-executor.service /etc/systemd/system/ops-executor.service
   ```

3. **Write `/etc/ops-executor/config.json`** from
   `config/executor.example.json`: `node` must be the node's name in Ops
   (as in `ops-hub list-nodes`), and `hub_keys` holds both hubs' lines from
   step 1. `socket_gid` is the group of the agent container (65532 in the
   image).

4. **Check, change nothing:**

   ```sh
   ops-executor check
   ops-executor preview <container name>
   ops-executor host-report
   ```

   `preview` prints the stack, service and the two commands an update would
   run (with the compose backend, also Compose's own dry run). `host-report` prints what the hub will be sent every 6 hours:
   failed SSH logins, pending updates, whether a restart is needed, and the
   firewall's policy.

5. **Start it:** `systemctl daemon-reload && systemctl enable --now
   ops-executor`, then `journalctl -u ops-executor` should say "waiting for
   commands".

6. **Let the agent reach it.** Add to the agent's compose service, then
   redeploy the agent stack through your deploy backend:

   ```yaml
       environment:
         OPS_EXECUTOR_SOCKET: /run/ops-executor/executor.sock
       volumes:
         - /run/ops-executor:/run/ops-executor
   ```

   The Updates page then shows tick boxes for that node's containers.

Updates run one at a time per node (a stack's containers as one group, see
below); nodes run in parallel. When you update several containers, the
preview offers **Stop at the first failure**: nodes then run one after
another, and once an update fails, everything not started yet is left as
it is and listed as skipped in the history. A container the
backend doesn't manage (not an OpenMediaVault stack, or outside
`compose_roots`) is refused with a reason. An
update that fails or leaves the container unhealthy is reported on the
page (and through ntfy, if configured); use **Roll back** to return to the
previous image. Data the newer version changed, such as a migrated
database, isn't rolled back, so read the release notes first for major
versions. Each rollback copy is a tagged image
(`ops-rollback/<container>:previous`) that uses disk space.

### Rollback copies

The executor keeps one rollback copy per container: the image it ran
before its last update. Once an hour it releases copies that are older
than 7 days, but only for a container that runs its newer image and is
running and healthy (or has no health check). A container that is
stopped, restarting, unhealthy or was rolled back keeps its copy.
Releasing removes the `ops-rollback/<container>:previous` tag with
`docker image rm` (never `--force`), so Docker deletes the image only
when nothing else uses or names it. Each release is written to the
executor's audit log. After that, **Roll back** for that update says no
earlier image is kept.

To keep copies longer, or until the next update, set the number of days
in `/etc/ops-executor/config.json` and restart the executor (`0` keeps
every copy until the container's next update; at most 365):

```json
  "rollback_keep_days": 14,
```

```sh
systemctl restart ops-executor && ops-executor check
```

### Stacks update together

Containers from one compose stack on one node (the same
`com.docker.compose.project` label, such as an app's server and its
machine-learning container) update as one group by default:

1. every image in the group is pulled first; if one pull fails, nothing in
   the stack restarts;
2. the group is redeployed in the stack's start order (from Compose's
   `depends_on` labels), then health-checked together;
3. if any of them fails or isn't healthy, every member whose image changed
   is rolled back, so the stack is never left half updated.

Ticking one container on the Updates page also ticks the rest of its stack
that has updates (untick any you want to leave out), and the preview names
the group. Containers in the stack without a new image aren't touched, so
images pinned by digest (an app's database, for example) stay as they are.
Updates that need compose changes, as some major versions do, are still
made in your deploy backend first.

Containers that share another container's network (`network_mode:
service:vpn`, typical for apps behind a VPN container) lose their network
when that container is recreated. The executor (0.30 or later) notices
them, recreates them straight after it, even when they have no update of
their own, and restarts them after a start or restart; the preview
names them, and the health check covers them too. With an older
executor, recreate them yourself afterwards (in OpenMediaVault, **Down**
then **Up** on the stack).

If a stack's containers are unrelated, choose **Update this stack one at a
time from now on** in the preview; the choice is saved on the hub (and
copied to a standby), and the link there switches it back.

With automatic policies, a stack that updates together waits until every
member with an update is allowed to update automatically; set them all to
the same policy if you want the stack to update by itself.

### Start, stop and restart from the dashboard (optional)

Off by default. To turn it on for a node, add one line to its
`/etc/ops-executor/config.json` and restart the executor:

```json
  "container_control": true,
```

```sh
systemctl restart ops-executor && ops-executor check
```

`check` then says `container control: on`. Each container tile on that
node shows its state as a chip in the top right corner (such as
**Running** or **Healthy**); press it for **Start**, **Stop** or **Restart**,
depending on its state. Each one asks you to confirm, runs `docker container start`,
`stop` or `restart` for that one container (nothing is pulled or
recreated, and the compose file isn't touched), waits for the container to
be healthy (or stopped), and appears on the History page. Only containers
the deploy backend manages can be controlled. Ops won't stop its own agent
(nothing could start it again from Ops) and doesn't control its own hub.
A container you stop stays stopped, also after the node restarts, unless
its restart policy is `always`.

### Shut down and reboot from the dashboard (optional)

Off by default. To turn it on for a node, add one line to its
`/etc/ops-executor/config.json` and restart the executor:

```json
  "power_control": true,
```

```sh
systemctl restart ops-executor && ops-executor check
```

`check` then says `power control: on`. The state chip on the node's tile
(**Online**) then opens **Reboot** and **Shut down**. Each asks you to confirm; the executor
answers, then about 5 seconds later runs `systemctl reboot` or
`systemctl poweroff`. It refuses while an update runs on the node. The
result shows on the tile and with the runs on the Actions page, and ntfy
says so if configured. A node that is shut down stays off until its power
button, or Wake-on-LAN if the machine supports it, starts it again; a
single-board computer usually can't be woken over the network. If a
Wake-on-LAN action names the node as the one it wakes (see "Wake-on-LAN"),
the same menu offers **Wake** while the node is off. If an Ops hub runs on
the node, use the other hub while it is down.

You can also make a named action for it (**Actions → Add action → Reboot
a node** or **Shut down a node**), which companion apps with the actions
scope can run.

### Update policies

Each container on the Updates page has a policy:

| Policy | What the primary does after each update check |
|---|---|
| Manual (default) | Nothing: the update is listed and waits for you. |
| Auto: patch | Updates it when its tag names a version (`10.11`, `16-alpine`, `v2`) and that tag has a new image. |
| Auto: all | Updates it whenever its tag has a new image, including `latest` and `stable`. |

An automatic update is the same pull, redeploy and health check as one you
confirm (the container must be running again; a one-shot helper such as
`ops-trivy`, which had finished with exit code 0, must finish with exit
code 0 again), and appears under Recent updates marked automatic, with Roll back.
It is skipped (and says so) when no rollback copy could be kept. Each new
image is tried once, so a failed automatic update waits for you. Automatic
updates follow the tag in the compose file and never change it: moving to a
newer tag, such as a new major version, is still done in your deploy
backend. Only the primary runs them; a standby keeps the policies for a
takeover. Ops's own agent and hub always stay manual.

**Before an automatic update.** No check can prove an update is safe;
these hold back the riskier ones. The Updates page says why each one waits
or is held, and the preview shows the same points at the top.

| What Ops finds | What happens |
|---|---|
| Nothing special | It waits 3 days from when the hub first saw the image (0 to 30, set on the Updates page). A newer image starts the wait again, but after three waits in all, 12 hours is enough. |
| It fixes a vulnerability attackers are known to use ([CISA's list](https://www.cisa.gov/known-exploited-vulnerabilities-catalog)) | No wait. |
| It fixes another critical vulnerability and adds none | It waits 1 day: most images fix some critical vulnerability in most releases, so skipping the wait would skip it for nearly everything. |
| A new major version, release notes that mention breaking changes, or critical vulnerabilities the running image doesn't have | Held until you update it yourself, even when it is also urgent. |
| The scanner worker couldn't scan it, or there is no scan to compare with | Never counts as urgent; held once the wait is over. |

An urgent update that is held, waits for the time window or belongs to a
container on the manual policy sends a high-priority alert at once; other
held updates send one when their wait is over. An urgent update takes along
the containers of its stack that are only waiting. Without the scanner
worker there are no scans to compare, so only the wait, versions and release
notes count, and nothing is treated as a security fix. Versions come from
the image's version label and notes from GitHub releases; images without
them aren't held for those reasons.

If an updated container isn't running and healthy within 2 minutes (one
without a health check must keep running for 30 seconds), Ops puts its
previous image back. That doesn't undo changes the new version made to its
data, so keep containers with important data on manual.

**Time window.** Under the check schedule on the Updates page, choose
"only between" and two hours (hub local time, for example 03:00 and 05:00,
or 23:00 and 02:00 across midnight) to keep automatic updates to a quiet
time. Outside the window they wait; once it opens, the hub starts them
within ten minutes. Containers on a snoozed node wait until the snooze
ends, window or not.

The same goes for updates you tick: a container whose only news is a newer
tag (marked **New tag**, for example `11.8.10` while it uses `11.4.12`)
can't be ticked, because updating from Ops would pull the tag it already
uses. Change the tag in your deploy backend and redeploy there; read the
release notes first, since a jump between release series can need extra
steps.

### Updating Ops itself

Ops's own agent and hub containers (`ops-agent`, `ops-hub`) are updated
from the Updates page too, but only when you tick them (they always stay
on the manual policy). This needs executor 0.14 or later on the node; an
older executor refuses and the page says to update it. Use a tag such as
`latest` or `0.14` in the compose file: an image pinned by digest can't be
moved this way.

Recreating the agent cuts the connection the update runs through, and
recreating a hub stops the process running the job, so the executor
handles these by itself: it pulls the image, keeps the current one, answers
the hub, and then recreates the container. It waits up to 3 minutes for it
to run (and pass its health check, if it has one). If it doesn't, the
executor puts the previous image back and recreates the container again,
without waiting for any hub. Both steps are in the executor's audit log.

Ops's own containers go last in a job: agents after everything else on
their node, then hubs one at a time, the hub you are using at the very end.
The page may lose its connection for a moment while that hub restarts; the
restarted hub finishes the job once its container reports the new image.
Nodes without an executor (an agent installed as a systemd service, say)
are still updated by installing the new binary.

### An executor on a node without Docker

A node whose agent runs as a systemd service (a desktop without Docker,
say) can have an executor just for Wake-on-LAN, the host report, and
shutting down or rebooting. Install it as in steps 1 to 5 above, with
this config:

```json
{
  "node": "node-c",
  "hub_keys": {
    "hub-primary": "CHANGE_ME_public_key_from_ops-hub_signing-key",
    "hub-standby": "CHANGE_ME_public_key_from_ops-hub_signing-key"
  },
  "socket_gid": 990,
  "backend": "none",
  "power_control": true
}
```

The agent reaches the executor's socket through a group. Create one
(`groupadd --system ops-executor`), put its number in `socket_gid`
(`getent group ops-executor`), and add to the agent's unit:

```ini
Environment=OPS_EXECUTOR_SOCKET=/run/ops-executor/executor.sock
SupplementaryGroups=systemd-journal ops-executor
```

then `systemctl daemon-reload && systemctl restart ops-agent`.

### Containers Ops can't update

Some containers can't be updated through the deploy backend: ones started
outside it (a compose file the OpenMediaVault plugin doesn't manage, or a
project outside `compose_roots`), and images pinned by digest. The hub
learns this from the executor's read-only preview, once per container (it
asks on its own every 15 minutes for containers with an update), and then
shows the reason instead of a tick box. They are listed in a folded
section, **Can't update from Ops**, and don't count towards the Updates
badge. Ops asks again when the container is recreated (it gets a new ID),
after a day, or when you press Check now, so a change to the executor's
config (such as adding `compose_roots`) is picked up.

For an image pinned by digest, the Updates page shows the reference with
the digest its tag points to now, with a Copy button: paste it over the
`image:` line in your deploy backend once you have checked the release.

## 10. Security findings

The Alerts page lists security findings for every running container,
worked out from what the agents report (agents 0.6.0 or later; older agents
only give the published-ports check):

| Severity | Examples |
|---|---|
| High | runs privileged; Docker socket mounted; shares the host's processes; the host's whole filesystem mounted writable; capabilities such as `SYS_ADMIN` |
| Medium | uses the host's network; security profile off (`seccomp=unconfined`); system folders such as `/etc` mounted writable; `NET_ADMIN`; a socket proxy's socket |
| Low | runs as root; no memory or CPU limit; ports published on every interface (Docker's own firewall rules skip the host firewall's INPUT chain; filter them in `DOCKER-USER` or bind to one address) |

Each finding says why it matters and links to Docker's documentation.
**Accept** a finding you've decided to live with: it stays listed, faded,
and stops alerting. You can add a reason (shown with the finding) and
choose how long it holds: until you undo it, 30 days, 90 days or a year.
When the time runs out the finding is open again and counts as before.
Critical and high findings count towards the Alerts
badge and send one ntfy alert when they first appear; medium and low ones
wait on the Alerts page for review. **Review by type** groups the open
findings by kind, so you can accept every finding of one kind at once (for
example every container without limits), with the same reason and time
for all of them. Filter the list by node or by kind when it gets long.

Findings are grouped **by container**: one line per container (and one per
node for findings about the node itself), worst first, with its open
findings counted by severity and their kinds listed. Click a line to see
its findings. **All findings** switches back to one list sorted by
severity; the browser remembers the choice.
Above the list, a line compares today's open findings with a week ago
(the hub keeps one count per day for 8 weeks). The **Security**
widget (Edit → Add → Security widget) shows the counts and the worst
findings on the dashboard.

### Image vulnerabilities (scanner worker, optional)

The scanner worker checks the images your containers use for known
vulnerabilities with Trivy. It reads images straight from their registries:
it needs no Docker access and opens no port. Scans take memory and a few
minutes each, so run it on the node with the most to spare, not on a
Raspberry Pi hub.

Trivy is not part of the Ops image. A small helper container from the
official Trivy image, pinned by digest in your compose file, copies the
`trivy` program into a shared volume and exits; the worker runs it from
there, read-only. So **you** choose the Trivy version, and change it when
you decide to, without waiting for an Ops release.

Register the worker on the hub in control and save its key next to the worker:

```bash
docker exec ops-hub ops-hub add-worker scanner
sudo sh -c 'umask 077; printf "%s" "opsw_PASTE_THE_KEY" > /srv/ops-secrets/worker_key'
sudo chown 65532:65532 /srv/ops-secrets/worker_key
```

Create the key file **before** you start the stack: if it doesn't exist,
Docker creates an empty directory in its place, and the worker can't read
it (remove the directory with `sudo rmdir`, then write the file). Copy the
key from a line that isn't wrapped: a key is `opsw_` and 43 more
characters, 48 in all, and `ops-worker check` warns about a shorter one.

```yaml
services:
  # Copies the pinned Trivy release into the shared volume, then exits.
  ops-trivy:
    image: ghcr.io/aquasecurity/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb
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
      # The same hub addresses and fingerprints as the agents use.
      OPS_HUB_URLS: wss://hub-a.example.internal:8443,wss://hub-b.example.internal:8443
      OPS_HUB_FINGERPRINTS: sha256:PASTE_HUB_A,sha256:PASTE_HUB_B
      OPS_WORKER_KEY_FILE: /run/secrets/worker_key
    volumes:
      - /srv/ops-secrets/worker_key:/run/secrets/worker_key:ro
      - ops-scanner:/scanner:ro
      - ops-worker-cache:/cache
    mem_limit: 2g
    cpus: 2

volumes:
  ops-scanner:
  ops-worker-cache:
```

**Pinned or automatic: your choice.** The example pins Trivy by digest, so
it only changes when you change it. If you'd rather Trivy update itself,
make `ops-trivy` follow a tag instead (for example
`ghcr.io/aquasecurity/trivy:latest`, without `@sha256:…`) and give it an
automatic update policy on the Updates page. Ops then reruns the helper
with each new release, and the worker uses it from its next scan. The
Updates page warns you when you do this: a compromised release, as happened
with Trivy 0.69.4 to 0.69.6, would be installed without anyone checking it.
Ops still refuses those known compromised releases, but it can't recognise
a new one.

**Changing a pinned Trivy version.** The Updates page lists `ops-trivy` like
any other container and shows when a newer Trivy release exists. When you
decide to move to it:

1. Read its release notes. Never use the compromised releases 0.69.4,
   0.69.5 or 0.69.6 (CVE-2026-33634); the worker refuses to run them anyway.
2. Get the new release's digest on the node:
   `docker pull ghcr.io/aquasecurity/trivy:NEW_VERSION` prints
   `Digest: sha256:…`.
3. Change the `image:` line of `ops-trivy` to `NEW_VERSION@sha256:…` in your
   deploy backend and redeploy the stack. The helper copies the new program
   in; the worker uses it from its next scan, and the Alerts page shows the
   new version.

The vulnerability **data** needs none of this: Trivy downloads a fresh
database (republished about every 6 hours) before a scan whenever its copy
is due an update, whatever Trivy version you run. The Alerts page warns if
the worker's database is more than 2 days old.

Check it with `docker exec ops-worker /ops-worker check`: it runs the
scanner (and says so if the helper hasn't copied it in) and confirms each hub accepts the key (the hub that isn't in control
says so). The first scan downloads Trivy's vulnerability database (several
hundred MB) into the `ops-worker-cache` volume.

What gets scanned: for each image in use, the image its tag points to now,
as found by the image update check (so private images, and containers with
`ops.updates=off`, aren't scanned). An image is scanned once whichever
containers use it; new images are scanned straight away, and each is
rescanned daily inside `OPS_SCAN_WINDOW` (01:00 to 06:00 hub time by
default), because new vulnerabilities are published every day.

Only critical and high vulnerabilities make a finding, one per container:

| Finding | When |
|---|---|
| Critical | a critical vulnerability with a fixed version available |
| High | a critical vulnerability with no fix yet, or a high one with a fix |
| Medium | only high vulnerabilities with no fix yet |

Show vulnerabilities sums them up per package (or group of packages
found together, such as a browser and its libraries): how many critical
and high each has, and the version that fixes them all. A scanner worker
0.42 or later counts every critical and high vulnerability for this; an
older one only the ones it lists, and the finding says so. **Show each
vulnerability** lists them one by one, fixable ones first, with the version
that fixes each. A fix usually arrives as a newer image from the maintainer, so
the remedy is an update. When a container runs an older image than its tag
points to, the finding says so: update it first.

**Export vulnerabilities (.txt)**, beside the scanner's status on the
Alerts page, saves a plain-text report of every scanned image (**View**
opens the same text in a new tab): the
containers that use it, when and with which Trivy version and database it
was scanned, the count for each severity (and how many are fixable), and
for critical and high ones the ID, package, installed and fixed version,
title and link. Ops keeps only counts for medium and low vulnerabilities,
so the report lists those as numbers. The file is made from what the hub
already has; nothing is scanned or fetched to make it.

The report starts with one line per container that has critical or high
vulnerabilities, worst first, with the packages most of them are in, and
each image's section sums them up per package before listing them.

How the report counts and orders things (workers 0.21 and later):

- **One line per vulnerability.** A vulnerability found in several packages
  of the same image (Debian splits one library into several packages, for
  example) is counted once and listed once, with the packages
  comma-separated.
- **Kernel packages are counted apart.** Vulnerabilities found only in
  kernel headers or kernel packages (`linux-libc-dev`, `linux-headers-*`,
  `linux-image-*` and the like) are left out of the totals and findings
  and shown as a separate count: a container runs on the host's kernel,
  not the one its image ships headers for. Keep the host's kernel updated.
- **Sorted by what you can fix:** images with the most fixable critical
  vulnerabilities first, then fixable high, then the rest.
- **Pinned images with fixable criticals are listed first.** A container
  pinned by digest, or to a version tag such as `11.4.2` or `v0.3.0`, never
  receives a rebuilt image by pulling again, so the update checker can only
  flag it once a newer tag exists. The report (and the finding) names any
  newer tags; with none, check whether the maintainer publishes rebuilt
  images under another tag.
- **No operating system means unverified, not clean.** The report says what
  Trivy found to check (`os-pkgs (debian)`, `lang-pkgs (python-pkg)` and so
  on). When it found no operating system and nothing else it could read,
  zero findings proves nothing, and the image is marked **UNVERIFIED**:
  usually a minimal image, but also packages installed in a way Trivy
  can't read.

Results from an older worker are merged and kernel packages left out of
the listed lines, but their counts stay as that worker made them until the
next nightly rescan with a 0.21 worker; update the worker from the Updates
page.

### Host checks (failed logins, updates, firewall, drive health)

Every 6 hours each node sends a **host report**: failed SSH logins over the
last 7 days and where they came from, pending package updates and which are
security updates, whether a restart is needed, whether a firewall
filters incoming traffic and, from an executor, each drive's SMART health.

- On nodes with an **executor** (0.7 or later), the hub in control asks it
  with the signed, read-only `host_report` command; it reads everything as
  root. Executors installed before 0.7 need the new unit file: it allows
  `AF_NETLINK`, which `iptables -S` needs. Until then the report says the
  firewall couldn't be read.
- An **agent running directly on the host** (the systemd unit above) reads
  the report itself. Give it `SupplementaryGroups=systemd-journal` to read
  failed logins; it reads ufw's settings files instead of the firewall
  rules. On Arch-based systems it needs `checkupdates` (pacman-contrib).
- Agents in containers don't read host reports (`OPS_HOST_REPORT=auto`).
- **Drive health** needs root, so only an executor reads it, with
  `smartctl` from smartmontools (OpenMediaVault installs it; elsewhere
  `apt install smartmontools`). Without it the report says so. Many USB
  drive adapters don't pass SMART through; the Alerts page lists drives
  that gave none ("no SMART from /dev/sda").

| Finding | When |
|---|---|
| SSH logins tried from the internet | failed logins from internet addresses (high): SSH is reachable from outside |
| Many failed SSH logins | 20 or more in a day from your own network (medium); fewer is low |
| N security updates waiting | apt: updates from the security archive (high); other updates are low |
| Package lists not refreshed | apt hasn't refreshed its lists for 7 days (medium), judged by apt's own record of its last successful refresh |
| Security updates can't be seen / N package sources not read | a configured apt source has no package list, so its updates are invisible: high when it's a security source, else medium. `apt-get update` only warns when a source fails, so run it and read its warnings |
| N package updates waiting | pacman: medium when the last full upgrade is over 30 days old, else low |
| Restart needed | `/run/reboot-required` exists (medium) |
| No host firewall | incoming traffic is accepted (low) |
| Drive failing | SMART's own verdict is "failed", or an NVMe drive reports spare space, reliability or read-only trouble (critical) |
| Drive errors | reallocated, pending or uncorrectable sectors, or NVMe media errors (high) |
| SSD nearly worn out | an NVMe drive has used 90 % or more of its rated write life (medium) |
| Part of the host report couldn't be read | says what, and how to fix it (low) |

### What each node exposes (port scans)

With a scanner worker (0.7 or later), Ops also checks which TCP ports of
each node answer from elsewhere on your network. Once a day, inside
`OPS_SCAN_WINDOW`, the worker tries a connection to every port of each
node's LAN address and closes it straight away, sending nothing. The agent
(0.7 or later) reports that address, the interface carrying the default
route, and what the node listens on. Only private IPv4 addresses are ever
scanned.

Ops compares the two and raises:

| Finding | When |
|---|---|
| Port N (*service*) is reachable from the network | a port usually used by something that shouldn't be open to the whole network answers: the Docker API (high, or medium through a socket proxy), databases, Redis, Telnet (high); FTP, VNC, Remote Desktop, Ollama, FlareSolverr, a Dozzle agent (medium); rpcbind (low) |
| Port N gets past the firewall | the node's firewall blocks most ports, yet a port a container publishes answers: Docker's rules skip the firewall's INPUT chain, so filter it in `DOCKER-USER` or bind it to one address (medium). On a node where Docker runs but the agent can't see it, any reachable port gets this as low: either the firewall allows it, or a container publishes it |
| N TCP ports reachable from the network | always, low: the list of open ports and who answers on each (a container, the host, or `?`). Accepting it hides it until the list changes |

A node "blocks most ports" when most ports gave no answer at all (a
firewall drops them), or when something listening on every address didn't
answer. Switch scans off with `OPS_PORT_SCAN=off` on the hub or the worker.

Some networks watch for port scans; the scan comes from the worker's own
address, once a day per node. If a node's firewall logs dropped packets, a
scan adds a burst of those entries.

### Tailscale devices (optional)

If your nodes use Tailscale, the hub in control can list the tailnet's
devices every 4 hours and warn before a device's key expires: when it does,
the device drops off the tailnet until someone logs it in again, which is
awkward for a server you reach over Tailscale.

1. In the Tailscale admin console, under **Settings → OAuth clients**,
   generate a client with only the **Devices: Read** scope (core devices,
   read). Ops needs nothing else and never changes your tailnet.
2. Put the client secret in a file on **both hubs** (mode 0600, readable by
   the hub's user), next to the other secret files, and mount it into the
   container.
3. Set on both hubs:

   ```bash
   OPS_TAILSCALE_CLIENT_ID=CHANGE_ME
   OPS_TAILSCALE_CLIENT_SECRET_FILE=/run/secrets/tailscale-client-secret
   ```

4. Check it:

   ```bash
   docker exec ops-hub ops-hub tailscale-check
   ```

   It lists each device with its client version and key expiry, and
   stores nothing. The first stored check runs within a minute of the hub
   starting.

| Finding | When |
|---|---|
| Tailscale key expired | a device's key has expired (critical) |
| Tailscale key expires in N days | within 14 days (medium), within 3 days (high). Devices with key expiry disabled never get this |
| Tailscale device waiting for approval | it joined but isn't approved (medium) |
| Tailscale client update available | Tailscale reports a newer client for it (low) |
| Tailscale device unused for a month | not seen for 30 days (low) |

Devices shared into your tailnet from someone else's are skipped. The
Alerts page shows when the last check ran, or why it failed.

## 11. Actions (Wake-on-LAN, shut down, reboot)

The power button in the header opens **Actions**: named buttons that do
one thing. **Wake-on-LAN** starts a machine on your network; **Shut down a
node** and **Reboot a node** go to that node's executor and need power
control turned on there (see "Shut down and reboot from the dashboard").

The hub runs in a container on Docker's own network, and Linux doesn't
pass broadcasts from there onto your LAN, so a node's **executor** (0.8 or
later) sends the wake-up packet: the signed, audited `wake` command. Each
action lists the nodes that may send it, in order; the first whose
executor is online sends it. Only the hub in control runs actions.

1. On the machine to wake: switch on Wake-on-LAN in its firmware (BIOS or
   UEFI) and for its network card (on Linux, for example,
   `ethtool -s eth0 wol g`, made permanent with your network manager).
   Note its MAC address (`ip link`).
2. In Ops: **Actions → Add action → Wake-on-LAN**. Give it a name, the MAC
   address, the broadcast address (`255.255.255.255` works on most
   networks; your network's own broadcast address, such as `192.0.2.255`,
   also works) and the nodes that may send it. If the machine is one of
   your nodes, choose it under **Node it wakes**: its tile then offers
   **Wake** from its state chip (**Offline**) while it is off, next to Reboot and Shut down
   while it is on.
3. Press **Run**. The result, and every earlier run, shows on the page.

The executor only sends to `255.255.255.255` or a private address, never to
the internet. Executors installed before 0.8 refuse `wake`: install the new
binary first.

## Node management

```bash
docker exec ops-hub ops-hub list-nodes
docker exec ops-hub ops-hub rotate-key node-a   # issue a new key, old one stops working
docker exec ops-hub ops-hub remove-node node-a
docker exec ops-hub ops-hub fingerprint
docker exec ops-hub ops-hub tailscale-check     # test the Tailscale OAuth client
docker exec ops-hub ops-hub add-peer hub-b          # let a standby check in and copy the setup
docker exec ops-hub ops-hub rotate-peer-key hub-b
docker exec ops-hub ops-hub remove-peer hub-b
docker exec ops-hub ops-hub add-worker scanner       # let a scanner worker ask for images
docker exec ops-hub ops-hub rotate-worker-key scanner
docker exec ops-hub ops-hub remove-worker scanner
```

Run these on the primary. On a standby they are refused: its setup is
copied from the primary and would be replaced at the next copy.

## Backups

Every night after 03:00 (`OPS_BACKUP_HOUR`, hub local time) each hub copies
its database with SQLite's backup API to `backups/ops-YYYY-MM-DD.db` in its
data volume, and keeps the newest seven (`OPS_BACKUP_KEEP`; `0` turns
backups off). **Hub backups** on the Actions page lists them, makes one on
request and downloads them. A copy holds the layout, settings, node
registrations and history; widget credentials in it stay encrypted with
`widget-secrets.key`, which isn't in the copy, so keep that key (or your
`OPS_SECRET_KEY_FILE`) too.

### Restoring a backup

1. Stop the hub container.
2. In its data volume, move `ops.db`, `ops.db-wal` and `ops.db-shm` aside,
   and copy the backup in as `ops.db`.
3. Start the hub. A standby copies the restored setup from the primary at
   its next check-in.

## Configuration reference

Hub:

| Variable | Default | Meaning |
|---|---|---|
| `OPS_HUB_NAME` | `hub` | name shown in the header |
| `OPS_HUB_ROLE` | `primary` | `primary` or `standby` (read-only) |
| `OPS_HUB_LISTEN` | `0.0.0.0:8080` | web UI and API |
| `OPS_AGENT_LISTEN` | `0.0.0.0:8443` | agent endpoint (TLS) |
| `OPS_WEB_TLS` | `off` | dashboard HTTPS: `off`, `self-signed` or `files` (see "HTTPS for the dashboard") |
| `OPS_WEB_TLS_CERT_FILE` / `OPS_WEB_TLS_KEY_FILE` | – | your certificate (full chain) and key, with `files` |
| `OPS_WEB_TLS_NAMES` | – | extra host names and addresses for the `self-signed` certificate, comma-separated |
| `OPS_DATA_DIR` | `/data` | database, keys, certificate |
| `OPS_ADMIN_PASSWORD_FILE` | – | file holding the admin password |
| `OPS_THEMES_DIR` | – | folder of custom theme token files (see [themes.md](themes.md)) |
| `OPS_APP_ICONS_DIR` | – | folder with your own favicon and app icons (see "Your own icon") |
| `OPS_ICON_CDN` | `https://cdn.jsdelivr.net` | where browsers load tile icons from: an `https://` origin serving jsDelivr's paths (for example a mirror), or `off` for letters only |
| `OPS_OFFLINE_AFTER` | `60` | seconds of silence before a node shows offline and an outage is recorded |
| `OPS_AGENT_INTERVAL` | `10` | seconds between agent checks |
| `OPS_LIVE_INTERVAL` | `2` | seconds between live tile readings while a dashboard is open (1 to 10; `0` turns live tiles off and the tiles update with the stored metrics) |
| `OPS_TRUSTED_PROXIES` | – | reverse proxies (addresses or networks, comma-separated) believed about the visitor's address, scheme and host; see "Behind a reverse proxy" |
| `OPS_COOKIE_SECURE` | `auto` | the session cookie's `Secure` flag: `auto` (when reached over HTTPS), `on` or `off` |
| `OPS_ALLOWED_ORIGINS` | – | extra dashboard addresses allowed to make changes, comma-separated, such as `https://ops.example.internal` |
| `OPS_PRIVATE_REGISTRIES` | – | registry hosts on your own network the update checker may contact, comma-separated (for example `registry.example.internal`); others on private addresses are refused |
| `OPS_SECRET_KEY_FILE` | `/data/widget-secrets.key` | key that encrypts widget credentials |
| `OPS_NTFY_URL` | – | your ntfy server, for alerts |
| `OPS_NTFY_TOPIC` | – | ntfy topic to post alerts to |
| `OPS_NTFY_TOKEN_FILE` | – | file holding an ntfy access token, if needed |
| `OPS_PRIMARY_URL` | – | standby only: the primary's agent endpoint, `https://HOST:8443` |
| `OPS_PRIMARY_FINGERPRINT` | – | standby only: the primary's `sha256:` fingerprint |
| `OPS_PEER_KEY_FILE` | – | standby only: file holding the key from `ops-hub add-peer` |
| `OPS_PEER_INTERVAL` | `60` | standby only: seconds between check-ins with the primary (15 to 3600) |
| `OPS_UPDATE_INTERVAL` | `21600` | primary only: seconds between image update checks (3600 to 604800), or `0` for Check now only |
| `OPS_SCAN_WINDOW` | `01-06` | hours (hub local time) when images are rescanned, for example `22-05`; `any` for any time. Images never scanned are scanned at once |
| `OPS_PORT_SCAN` | `on` | hand the scanner worker a daily port scan of each node's LAN address (inside the scan window); `off` to stop |
| `OPS_BACKUP_KEEP` | `7` | daily database copies kept in the data volume's `backups` folder (0 to 60); `0` turns backups off |
| `OPS_BACKUP_HOUR` | `3` | hour (hub local time, 0 to 23) after which the day's copy is made |
| `OPS_SERVICE_CHECKS` | `on` | check once a minute that each running container's web address answers (shown on its tile, alert when it stops); `off` to stop |
| `OPS_EXPLOITED_LIST` | `on` | download CISA's list of exploited vulnerabilities every 12 hours, to spot urgent updates; `off` to stop (nothing then skips the wait) |
| `OPS_TAILSCALE_CLIENT_ID` | – | Tailscale OAuth client ID (devices read scope), to check the tailnet's devices |
| `OPS_TAILSCALE_CLIENT_SECRET_FILE` | – | file holding that client's secret |
| `OPS_TAILSCALE_TAILNET` | `-` | the tailnet to check; `-` means the client's own tailnet |

Agent:

| Variable | Default | Meaning |
|---|---|---|
| `OPS_HUB_URLS` | – | hubs to report to, comma-separated; the agent reports to every hub listed at once |
| `OPS_HUB_FINGERPRINTS` | – | each hub's `sha256:` fingerprint, same order |
| `OPS_AGENT_KEY_FILE` | – | file holding this node's key |
| `OPS_NODE_NAME` | – | informational; the hub identifies nodes by key |
| `OPS_NODE_ADDRESS` | – | address for container links, if not set on the hub |
| `OPS_DOCKER_HOST` | `tcp://127.0.0.1:2375` | socket proxy, or `off` |
| `OPS_HOST_ROOT` | `/` | where host files are mounted: `/etc/hostname`, `/etc/os-release`, and folders whose disks to chart |
| `OPS_HOST_METRICS` | `auto` | built-in metrics from `/proc` and `/sys`: `auto` (when Glances doesn't answer), `on` (always, Glances unused) or `off` |
| `OPS_POLL_INTERVAL` | from the hub (10 s) | seconds between checks |
| `OPS_GLANCES_URL` | `http://127.0.0.1:61208` | Glances web server, or `off` |
| `OPS_METRIC_SOURCES` | – | JSON list of custom sensor sources (section 6) |
| `OPS_METRICS_INTERVAL` | `30` | seconds between metrics (10 to 60) |
| `OPS_CONTAINER_LOGS` | `off` | `on` lets the dashboard show the last lines of a container's log, read when asked and never stored (section 6) |

Scanner worker:

| Variable | Default | Meaning |
|---|---|---|
| `OPS_HUB_URLS` | – | the hubs' agent endpoints, as for agents (`wss://` or `https://`); the worker asks each in turn and works for the one in control |
| `OPS_HUB_FINGERPRINTS` | – | each hub's `sha256:` fingerprint, same order |
| `OPS_WORKER_KEY_FILE` | – | file holding the key from `ops-hub add-worker` |
| `OPS_WORKER_NAME` | – | informational; the hub identifies the worker by key |
| `OPS_SCAN_TIMEOUT` | `15` | minutes one scan may take (1 to 120) |
| `OPS_CACHE_DIR` | `/cache` | Trivy's database and cache |
| `OPS_TRIVY` | `/scanner/trivy` | where the helper container puts the Trivy program |

Container labels Ops reads: `ops.name` (tile title), `ops.url` (link; an
`http://` or `https://` address, and a widget sends saved credentials to it
only when it points at the container's own node),
`ops.icon` (icon name), `ops.widget` (service type, for images it does not
recognise), `ops.updates=off` (skip image update checks).

### Icons and links

Tiles show icons from four public icon sets, loaded by the browser from the
icon CDN (Ops bundles none). Names follow the convention other homelab
dashboards use, so names from an existing dashboard config work unchanged:

| Name | Set |
|---|---|
| `sonarr`, `sonarr.svg`, `sonarr.webp` | [Dashboard Icons](https://github.com/homarr-labs/dashboard-icons) (PNG unless a format is given) |
| `sh-immich`, `sh-immich.svg` | [selfh.st icons](https://github.com/selfhst/icons) (PNG unless a format is given) |
| `mdi-router` | [Material Design Icons](https://pictogrammers.com/library/mdi/), drawn in the theme's colour |
| `si-github` | [Simple Icons](https://simpleicons.org/), drawn in the theme's colour |

Each container gets a default icon from the service Ops recognised or its
image name; nodes get one from their operating system. A tile shows its
first letter when no icon by that name exists. To change a tile's name, icon
or the address it opens, use **Edit** and the pencil button on the
tile. **Add** → **Link** (or the + beside a group's name) creates a link tile with
a name, address, optional description and icon. Links are saved with the
layout, so the standby shows them too.

A node's tile name is the node's name everywhere in Ops: on container tiles,
on every page and in notifications. Leave it empty to show the name the node
was registered with. That registered name stays what the agent, executor and
`ops-hub` commands use, so renaming the tile needs no change on the node.

If none of the sets has an icon you like, **Upload icon…** in the icon
picker adds your own: PNG or WebP, at most 256 KB each, up to 100 icons and
3 MB in all. Ops checks the file's contents, not just its name, and refuses
anything else (SVG is refused because it can carry scripts). Uploaded icons
are stored in the hub's database, copied to the standby with the setup,
shown even when `OPS_ICON_CDN` is `off`, and listed under **Your icons**,
where × removes one. Their names start with `up-`.

Without `ops.url`, the link (and the "Not responding" check) uses the node's
address and a published port: the service's known web port if Ops recognises
the image, otherwise container port 80, then a TLS port (443, 8443, 9443),
then the lowest other port. Ports published only on `127.0.0.1` or `::1` are
skipped, and services without a web UI (Tailscale, Watchtower, the socket
proxy, MQTT brokers) get no link and no check. If a tile still points at the
wrong port, set its address with the key button or an `ops.url` label.

A container that shares another container's network (`network_mode:
service:vpn` or `container:…`, typical for a download client behind a VPN
container) publishes no ports of its own, so its link uses the ports that
container publishes. A container on the host's network publishes nothing
either; its link uses the service's usual web port, so set `ops.url` if
you changed that port.
