# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fill a hub data folder with made-up nodes, for screenshots and demos.

Usage (from the repository root, with the hub's virtualenv):

    hub/.venv/bin/python scripts/demo_data.py /tmp/ops-demo

then start a hub on that folder with OPS_DATA_DIR=/tmp/ops-demo. The script
keeps running and refreshes the nodes so they stay online; stop it with
Ctrl-C. Every name is invented. The nodes' address is 127.0.0.1, where the
script answers HTTP on each demo container's port so the tiles show the
services as up.
"""

from __future__ import annotations

import hashlib
import math
import random
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hub"))

from ops_hub import metrics  # noqa: E402
from ops_hub.db import Database  # noqa: E402
from ops_hub.registry import parse_ref  # noqa: E402
from ops_hub.updates import SETTING as UPDATES_SETTING  # noqa: E402
from ops_hub.updates import image_key  # noqa: E402

# Made-up registry answers: (status, newer tags, major tags).
UPDATES = {
    "jellyfin": ("update", [], []),
    "sonarr": ("current", ["4.0.12", "4.0.13"], []),
    "paperless": ("current", ["2.14"], []),
    "immich-server": ("current", [], ["v2.0.0"]),
}

NODES = {
    "node-a": ("127.0.0.1", "arm64", [
        ("adguard", "adguard/adguardhome:v0.107.55", [3000]),
        ("homeassistant", "ghcr.io/home-assistant/home-assistant:2026.11", [8123]),
        ("syncthing", "syncthing/syncthing:1.29", [8384]),
        ("uptime-kuma", "louislam/uptime-kuma:1.23.16", [3001]),
        ("ntfy", "binwiederhier/ntfy:v2.11.0", [8090]),
    ]),
    "node-b": ("127.0.0.1", "amd64", [
        ("jellyfin", "jellyfin/jellyfin:10.10.3", [8096]),
        ("immich-server", "ghcr.io/immich-app/immich-server:v1.122.0", [2283]),
        ("paperless", "ghcr.io/paperless-ngx/paperless-ngx:2.13", [8000]),
        ("sonarr", "lscr.io/linuxserver/sonarr:4.0.11", [8989]),
        ("radarr", "lscr.io/linuxserver/radarr:5.15.1", [7878]),
        ("prowlarr", "lscr.io/linuxserver/prowlarr:1.27.0", [9696]),
        ("qbittorrent", "lscr.io/linuxserver/qbittorrent:5.0.2", [8080]),
        ("vaultwarden", "vaultwarden/server:1.32.5", [8081]),
    ]),
}


def local_id(name: str) -> str:
    return "sha256:" + hashlib.sha256(name.encode()).hexdigest()


def update_results() -> dict:
    images = {}
    for _, arch, apps in NODES.values():
        for name, image, _ in apps:
            ref = parse_ref(image)
            status, newer, major = UPDATES.get(name, ("current", [], []))
            remote = local_id(name) if status == "current" else local_id(name + "-new")
            images[image_key(ref, arch)] = {
                "image": ref.name, "registry": ref.registry, "repository": ref.repository, "tag": ref.tag,
                "arch": arch, "checked_at": time.time() - 1800, "ids": {arch: remote},
                "newer": newer, "major": major, "error": None}
    return {"checked_at": time.time() - 1800, "duration": 4.2, "requests": 26, "manifest_gets": 13, "images": images}


def container(name: str, image: str, ports: list[int], node: str) -> dict:
    risky = name in ("qbittorrent", "homeassistant")
    return {
        "id": f"{node}-{name}", "name": name, "image": image, "image_id": local_id(name), "state": "running",
        "status": "Up 3 days (healthy)" if name in ("jellyfin", "vaultwarden") else "Up 3 days",
        "labels": {}, "ports": [{"private": p, "public": p, "type": "tcp", "ip": "0.0.0.0"} for p in ports],
        "config": {"privileged": name == "homeassistant", "user": "" if risky else "1000",
                   "network_mode": "host" if name == "homeassistant" else "bridge", "pid_mode": "",
                   "ipc_mode": "private", "cap_add": [], "security_opt": [],
                   "memory": 0 if risky else 1 << 30, "nano_cpus": 0, "cpu_quota": 0, "mounts": []},
        # Made-up resource use, steady per container.
        "stats": {"cpu": round((sum(map(ord, name)) % 70) / 10, 1), "mem_used": (sum(map(ord, name)) % 900 + 40) << 20,
                  "mem_limit": 0 if risky else 1 << 30, "rx_rate": float(sum(map(ord, name)) % 50 * 1000),
                  "tx_rate": float(sum(map(ord, name)) % 20 * 800)},
    }


START = time.time()


def snapshot(node: str) -> dict:
    addr, arch, apps = NODES[node]
    return {"type": "snapshot", "collected_at": time.time(),
            "host": {"hostname": node, "os": "Debian GNU/Linux 13 (trixie)", "kernel": "6.12.48",
                     "arch": arch, "uptime": 9 * 86400 + 3600 + time.time() - START},
            "docker": {"available": True, "version": "28.5.1"},
            "containers": [container(n, i, p, node) for n, i, p in apps]}


class _Answer(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"demo")

    def log_message(self, *args: object) -> None:
        pass


def answer_ports() -> None:
    for _, _, apps in NODES.values():
        for _, _, ports in apps:
            for port in ports:
                try:
                    srv = ThreadingHTTPServer(("127.0.0.1", port), _Answer)
                except OSError as exc:
                    print(f"port {port}: {exc}")
                    continue
                threading.Thread(target=srv.serve_forever, daemon=True).start()


def reading(node: str, t: float) -> dict:
    day = math.sin(t / 86400 * 2 * math.pi)
    jitter = random.uniform(-0.6, 0.6) + 1.5 * math.sin(t / 2400)
    if node == "node-a":
        temps = [{"label": "cpu_thermal 0", "value": round(52 + 6 * day + jitter, 1), "unit": "C", "max": 0}]
        fans = [{"label": "Case fan", "value": round(38 + 8 * day + jitter), "unit": "%"}]
        cpu, mem, total = 9 + 5 * day + jitter, 41 + jitter, 4 << 30
    else:
        temps = [{"label": "Package id 0", "value": round(47 + 8 * day + jitter, 1), "unit": "C", "max": 105},
                 {"label": "Composite", "value": round(39 + 3 * day, 1), "unit": "C", "max": 84.8}]
        fans = [{"label": "nct6798 fan2", "value": round(820 + 160 * day + 20 * jitter), "unit": "rpm"}]
        cpu, mem, total = 18 + 10 * day + 2 * jitter, 57 + jitter, 16 << 30
    used = int(total * mem / 100)
    return {"type": "metrics", "collected_at": t, "sources": ["host"], "cpu": round(max(cpu, 1), 1),
            "mem_percent": round(mem, 1), "mem_total": total, "mem_used": used, "load1": 0.6,
            "temps": temps, "fans": fans,
            "disks": [{"mount": "/", "device": "/dev/sda2", "fs_type": "ext4", "total": 120 << 30,
                       "used": 46 << 30, "percent": 38.3},
                      {"mount": "/srv/data", "device": "/dev/sdb1", "fs_type": "ext4", "total": 4000 << 30,
                       "used": 2900 << 30, "percent": 72.5}]}


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    db = Database(Path(sys.argv[1]) / "ops.db")
    now = time.time()
    for node, (addr, _, _) in NODES.items():
        if not db.get_node(node):
            db.add_node(node, f"demo-key-{node}", addr)
        # Demo nodes have an executor, so the tiles show their container menu.
        db.set_agent_info(node, {"agent_version": "demo", "executor": True})
        for i in range(24 * 120, 0, -1):  # the last 24 hours, every 30 s
            t = now - i * 30
            metrics.record(db, node, reading(node, t), now=t)
        db.set_snapshot(node, snapshot(node))
    db.set_setting(UPDATES_SETTING, update_results())
    answer_ports()
    print("demo data written; refreshing every 20 s (Ctrl-C to stop)")
    try:
        while True:
            time.sleep(20)
            for node in NODES:
                metrics.record(db, node, reading(node, time.time()))
                db.set_snapshot(node, snapshot(node))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
