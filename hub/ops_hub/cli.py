# SPDX-License-Identifier: AGPL-3.0-or-later
"""Command line: run the hub, and manage nodes.

    ops-hub serve
    ops-hub add-node NAME [--address ADDRESS]
    ops-hub list-nodes
    ops-hub rotate-key NAME
    ops-hub remove-node NAME
    ops-hub fingerprint
    ops-hub add-peer NAME        (on the primary: let a standby check in and copy the setup)
    ops-hub rotate-peer-key NAME
    ops-hub remove-peer NAME
    ops-hub add-worker NAME      (let a scanner worker ask for images to scan)
    ops-hub tailscale-check      (list the tailnet's devices with the OAuth client; stores nothing)
    ops-hub rotate-worker-key NAME
    ops-hub remove-worker NAME

Node and peer keys are printed once and stored only as a hash. Manage nodes
on the primary: the standby copies its setup (nodes included) from there.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import secrets
import sqlite3
import sys
import time

from .config import ConfigError, Settings
from .db import Database
from .tlscert import ensure_certificate, fingerprint

NODE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def new_node_key() -> str:
    return "opsn_" + secrets.token_urlsafe(32)


def new_peer_key() -> str:
    return "opsp_" + secrets.token_urlsafe(32)


def _primary_only(settings: Settings) -> bool:
    from .control import acting_role

    if acting_role(settings.role, Database(settings.db_path)) == "primary":
        return True
    print(
        "This hub isn't in control; it copies its setup, nodes included, from the hub that is. "
        "Run this on the hub in control (normally the primary).",
        file=sys.stderr,
    )
    return False


def _print_peer(settings: Settings, name: str, key: str) -> None:
    cert, _ = ensure_certificate(settings.data_dir)
    print(f"Peer:                 {name}")
    print(f"Peer key:             {key}")
    print(f"Primary fingerprint:  {fingerprint(cert)}")
    print(f"Agent port:           {settings.agent_listen[1]}")
    print()
    print("Store the peer key as a secret file on the standby (OPS_PEER_KEY_FILE).")
    print("It is shown only once; use 'ops-hub rotate-peer-key' to issue a new one.")


def cmd_add_peer(settings: Settings, args: argparse.Namespace) -> int:
    if not _primary_only(settings):
        return 1
    if not NODE_NAME.match(args.name):
        print("Peer names use letters, digits, '.', '_' and '-' (max 64).", file=sys.stderr)
        return 2
    db = Database(settings.db_path)
    key = new_peer_key()
    try:
        db.add_peer(args.name, key)
    except sqlite3.IntegrityError:
        print(f"A peer called {args.name!r} already exists.", file=sys.stderr)
        return 1
    _print_peer(settings, args.name, key)
    return 0


def cmd_rotate_peer_key(settings: Settings, args: argparse.Namespace) -> int:
    if not _primary_only(settings):
        return 1
    db = Database(settings.db_path)
    key = new_peer_key()
    if not db.set_peer_key(args.name, key):
        print(f"No peer called {args.name!r}.", file=sys.stderr)
        return 1
    _print_peer(settings, args.name, key)
    return 0


def cmd_remove_peer(settings: Settings, args: argparse.Namespace) -> int:
    if not _primary_only(settings):
        return 1
    if not Database(settings.db_path).remove_peer(args.name):
        print(f"No peer called {args.name!r}.", file=sys.stderr)
        return 1
    print(f"Removed peer {args.name!r}. It can no longer check in or copy the setup.")
    return 0


def _print_enrolment(settings: Settings, name: str, key: str) -> None:
    cert, _ = ensure_certificate(settings.data_dir)
    print(f"Node:             {name}")
    print(f"Agent key:        {key}")
    print(f"Hub fingerprint:  {fingerprint(cert)}")
    print(f"Agent port:       {settings.agent_listen[1]}")
    print()
    print("Store the agent key as a secret file on the node. It is shown only once;")
    print("use 'ops-hub rotate-key' to issue a new one.")


def cmd_add_node(settings: Settings, args: argparse.Namespace) -> int:
    if not _primary_only(settings):
        return 1
    if not NODE_NAME.match(args.name):
        print("Node names use letters, digits, '.', '_' and '-' (max 64).", file=sys.stderr)
        return 2
    db = Database(settings.db_path)
    key = new_node_key()
    try:
        db.add_node(args.name, key, args.address)
    except sqlite3.IntegrityError:
        print(f"A node called {args.name!r} already exists.", file=sys.stderr)
        return 1
    _print_enrolment(settings, args.name, key)
    return 0


def cmd_rotate_key(settings: Settings, args: argparse.Namespace) -> int:
    if not _primary_only(settings):
        return 1
    db = Database(settings.db_path)
    key = new_node_key()
    if not db.set_node_key(args.name, key):
        print(f"No node called {args.name!r}.", file=sys.stderr)
        return 1
    _print_enrolment(settings, args.name, key)
    return 0


def cmd_remove_node(settings: Settings, args: argparse.Namespace) -> int:
    if not _primary_only(settings):
        return 1
    db = Database(settings.db_path)
    if not db.remove_node(args.name):
        print(f"No node called {args.name!r}.", file=sys.stderr)
        return 1
    print(f"Removed node {args.name!r}. Its agent can no longer connect.")
    return 0


def cmd_list_nodes(settings: Settings, args: argparse.Namespace) -> int:
    db = Database(settings.db_path)
    rows = db.list_nodes()
    if not rows:
        print("No nodes yet. Add one with: ops-hub add-node NAME")
        return 0
    for row in rows:
        seen = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row.last_seen)) if row.last_seen else "never"
        print(f"{row.name:<24} last seen {seen:<20} address {row.address or '-'}")
    for peer in db.list_peers():
        seen = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(peer["last_seen"])) if peer["last_seen"] else "never"
        print(f"{'peer ' + peer['name']:<24} last check-in {seen:<20}")
    return 0


def _print_worker(settings: Settings, name: str, key: str) -> None:
    cert, _ = ensure_certificate(settings.data_dir)
    print(f"Worker:           {name}")
    print(f"Worker key:       {key}")
    print(f"Hub fingerprint:  {fingerprint(cert)}")
    print(f"Agent port:       {settings.agent_listen[1]}")
    print()
    print("Store the worker key as a secret file next to the worker (OPS_WORKER_KEY_FILE).")
    print("The standby gets the registration with the setup, so the same key works there.")
    print("It is shown only once; use 'ops-hub rotate-worker-key' to issue a new one.")


def cmd_add_worker(settings: Settings, args: argparse.Namespace) -> int:
    from . import scans

    if not _primary_only(settings):
        return 1
    if not NODE_NAME.match(args.name):
        print("Worker names use letters, digits, '.', '_' and '-' (max 64).", file=sys.stderr)
        return 2
    key = scans.new_worker_key()
    if not scans.add_worker(Database(settings.db_path), args.name, key):
        print(f"A worker called {args.name!r} already exists.", file=sys.stderr)
        return 1
    _print_worker(settings, args.name, key)
    return 0


def cmd_rotate_worker_key(settings: Settings, args: argparse.Namespace) -> int:
    from . import scans

    if not _primary_only(settings):
        return 1
    key = scans.new_worker_key()
    if not scans.set_worker_key(Database(settings.db_path), args.name, key):
        print(f"No worker called {args.name!r}.", file=sys.stderr)
        return 1
    _print_worker(settings, args.name, key)
    return 0


def cmd_remove_worker(settings: Settings, args: argparse.Namespace) -> int:
    from . import scans

    if not _primary_only(settings):
        return 1
    if not scans.remove_worker(Database(settings.db_path), args.name):
        print(f"No worker called {args.name!r}.", file=sys.stderr)
        return 1
    print(f"Removed worker {args.name!r}. It can no longer ask for images to scan.")
    return 0


def cmd_tailscale_check(settings: Settings, args: argparse.Namespace) -> int:
    from . import tailscale

    if not settings.tailscale_client_id or not settings.tailscale_secret_file:
        print("Set OPS_TAILSCALE_CLIENT_ID and OPS_TAILSCALE_CLIENT_SECRET_FILE first.", file=sys.stderr)
        return 2
    try:
        secret = settings.tailscale_secret_file.read_text().strip()
        devices = tailscale.fetch(settings.tailscale_client_id, secret, settings.tailscale_tailnet)
    except OSError as exc:
        print(f"Can't read the client secret file: {exc.strerror or exc}", file=sys.stderr)
        return 1
    except tailscale.TailscaleError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"ok: {len(devices)} device(s)")
    for d in devices:
        if d["key_expiry_disabled"]:
            expiry = "key expiry disabled"
        elif d["expires"]:
            expiry = "key expires " + time.strftime("%Y-%m-%d", time.localtime(d["expires"]))
        else:
            expiry = "no expiry reported"
        extra = " (update available)" if d["update_available"] else ""
        print(f"  {d['name'] or d['hostname']}: {d['os']} {d['client_version']}{extra}, {expiry}")
    return 0


def cmd_fingerprint(settings: Settings, args: argparse.Namespace) -> int:
    cert, _ = ensure_certificate(settings.data_dir)
    print(fingerprint(cert))
    return 0


def cmd_serve(settings: Settings, args: argparse.Namespace) -> int:
    import uvicorn

    from .app import create_apps
    from .state import HubState

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("ops")
    state = HubState.create(settings)
    web_app, agent_app = create_apps(state)
    cert, key = ensure_certificate(settings.data_dir)
    from . import webtls

    web_cert = webtls.certificate(settings)
    if not state.password.configured:
        log.warning("OPS_ADMIN_PASSWORD_FILE is not set or missing: nobody can log in.")
    if state.notifier.configured:
        log.info("alerts go to ntfy on %s", state.notifier.server)
    else:
        log.info("ntfy is not configured: alerts are shown on the dashboard only")
    if state.replicator is not None:
        log.info(
            "standby: checking in with the primary at %s every %d s; the setup is copied when it changes",
            settings.primary_url, settings.peer_interval,
        )
    if state.updates is not None:
        if settings.update_interval:
            log.info("update checks: every %d h and on Check now", settings.update_interval // 3600)
        else:
            log.info("update checks: only on Check now (OPS_UPDATE_INTERVAL=0)")
    window = settings.scan_window
    log.info("image rescans: daily, %s", f"between {window[0]:02d}:00 and {window[1]:02d}:00" if window else "at any time")
    log.info(
        "starting %s hub %r: web on %s:%d (%s), agents on %s:%d (TLS, %s)",
        settings.role, settings.hub_name, *settings.web_listen,
        "plain HTTP" if web_cert is None else f"HTTPS, {settings.web_tls} certificate",
        *settings.agent_listen, fingerprint(cert),
    )

    common = {"log_level": "info", "proxy_headers": False, "server_header": False}
    web = uvicorn.Server(
        uvicorn.Config(
            web_app,
            host=settings.web_listen[0],
            port=settings.web_listen[1],
            **({"ssl_certfile": str(web_cert[0]), "ssl_keyfile": str(web_cert[1])} if web_cert else {}),
            **common,
        )
    )
    agents = uvicorn.Server(
        uvicorn.Config(
            agent_app,
            host=settings.agent_listen[0],
            port=settings.agent_listen[1],
            ssl_certfile=str(cert),
            ssl_keyfile=str(key),
            ws_max_size=2 * 1024 * 1024,
            ws_ping_interval=30,
            ws_ping_timeout=30,
            **common,
        )
    )

    from .monitor import Monitor

    async def run() -> None:
        monitor = Monitor(state)
        background = [asyncio.create_task(monitor.run()), asyncio.create_task(state.widgets.run())]
        if state.services is not None:
            background.append(asyncio.create_task(state.services.run(monitor)))
        if state.live is not None:
            background.append(asyncio.create_task(state.live.run()))
        if state.jobs is not None:
            background.append(asyncio.create_task(state.jobs.resume()))
            background.append(asyncio.create_task(state.jobs.probe()))
        if state.replicator is not None:
            background.append(asyncio.create_task(state.replicator.run()))
        if state.updates is not None:
            background.append(asyncio.create_task(state.updates.run()))
        try:
            await asyncio.gather(web.serve(), agents.serve())
        finally:
            for task in background:
                task.cancel()

    asyncio.run(run())
    return 0


def cmd_signing_key(settings: Settings, args: argparse.Namespace) -> int:
    """Print what an executor's config needs to trust this hub's commands.
    The private key stays in the data directory; this is the public half."""
    from .commands import KEY_FILE, load_signing_key, public_key_b64

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    key = load_signing_key(settings.data_dir / KEY_FILE)
    print(json.dumps({settings.hub_name: public_key_b64(key)}))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ops-hub", description="Ops hub")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the hub (default)")
    p = sub.add_parser("add-node", help="register a node and print its agent key")
    p.add_argument("name")
    p.add_argument("--address", help="address used for links to this node's containers")
    p = sub.add_parser("rotate-key", help="issue a new agent key for a node")
    p.add_argument("name")
    p = sub.add_parser("remove-node", help="remove a node")
    p.add_argument("name")
    sub.add_parser("list-nodes", help="list nodes")
    sub.add_parser("fingerprint", help="print the agent endpoint's certificate fingerprint")
    sub.add_parser("signing-key", help="print this hub's public command-signing key for executor configs")
    p = sub.add_parser("add-peer", help="let a standby hub check in and copy this hub's setup; prints its key")
    p.add_argument("name")
    p = sub.add_parser("rotate-peer-key", help="issue a new key for a standby hub")
    p.add_argument("name")
    p = sub.add_parser("remove-peer", help="stop a standby hub checking in and copying this hub's setup")
    p.add_argument("name")
    p = sub.add_parser("add-worker", help="let a scanner worker ask for images to scan; prints its key")
    p.add_argument("name")
    p = sub.add_parser("rotate-worker-key", help="issue a new key for a scanner worker")
    p.add_argument("name")
    p = sub.add_parser("remove-worker", help="stop a scanner worker asking for images to scan")
    p.add_argument("name")
    sub.add_parser("tailscale-check", help="check the Tailscale OAuth client: list devices and key expiry; stores nothing")
    args = parser.parse_args(argv)

    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    handlers = {
        None: cmd_serve,
        "serve": cmd_serve,
        "add-node": cmd_add_node,
        "rotate-key": cmd_rotate_key,
        "remove-node": cmd_remove_node,
        "list-nodes": cmd_list_nodes,
        "fingerprint": cmd_fingerprint,
        "signing-key": cmd_signing_key,
        "add-peer": cmd_add_peer,
        "rotate-peer-key": cmd_rotate_peer_key,
        "remove-peer": cmd_remove_peer,
        "add-worker": cmd_add_worker,
        "rotate-worker-key": cmd_rotate_worker_key,
        "remove-worker": cmd_remove_worker,
        "tailscale-check": cmd_tailscale_check,
    }
    return handlers[args.command](settings, args)
