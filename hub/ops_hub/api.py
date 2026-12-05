# SPDX-License-Identifier: AGPL-3.0-or-later
"""The versioned REST API under /api/v1, used by the web UI and any client."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse

from . import metrics as history
from .dashboard import build_alerts, build_dashboard, build_nodes, hub_info, saved_layout, update_summary
from .commands import (
    MAX_ITEMS,
    SELF_ROLLBACK_REASON,
    control_why_not,
    is_self_image,
    policy_fixed,
    policy_warning,
    split_key,
)
from .models import (
    AcceptBody,
    AcceptManyBody,
    OpacityBody,
    ActionBody,
    ApplyBody,
    ConfirmBody,
    ControlBody,
    KeysBody,
    Layout,
    LoginBody,
    NodePatch,
    PolicyBody,
    RollbackBody,
    StackModeBody,
    ThemeBody,
    TokenBody,
    WidgetConfigBody,
)
from . import audit, background, control
from .policies import auto_note, get_policies, policy_for, set_policy
from . import guard
from .security import SESSION_COOKIE
from .stacks import modes as stack_modes
from .stacks import project_of, set_together, together
from .state import HubState
from .themes import list_themes


def get_state(request: Request) -> HubState:
    return request.app.state.hub


def require_admin(request: Request, state: HubState = Depends(get_state)) -> None:
    if not state.sessions.valid(request.cookies.get(SESSION_COOKIE)):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login required")


class Caller:
    """Who is calling: the admin (session cookie) or a device token."""

    def __init__(self, kind: str, name: str, scopes: tuple[str, ...]):
        self.kind, self.name, self.scopes = kind, name, scopes

    @property
    def admin(self) -> bool:
        return self.kind == "admin"

    def label(self, request: Request) -> str:
        return f"admin ({_client(request)})" if self.admin else f"device {self.name}"


def get_caller(request: Request, state: HubState = Depends(get_state)) -> Caller:
    if state.sessions.valid(request.cookies.get(SESSION_COOKIE)):
        return Caller("admin", "admin", ("read", "actions", "updates"))
    auth = request.headers.get("authorization", "")
    if auth[:7].lower() == "bearer " and state.tokens is not None:
        record = state.tokens.verify(state.db, auth[7:].strip())
        if record is not None:
            return Caller("token", record["name"], tuple(record["scopes"]))
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login or a device token required",
                        headers={"WWW-Authenticate": "Bearer"})


def need(scope: str):
    """The admin, or a device token with this scope."""

    def check(caller: Caller = Depends(get_caller)) -> Caller:
        if scope not in caller.scopes:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"This device token lacks the {scope} scope")
        return caller

    return check


def require_writable(state: HubState = Depends(get_state)) -> None:
    if not state.writable:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This hub is a read-only standby. Make changes on the primary hub.",
        )


def _client(request: Request) -> str:
    state: HubState = request.app.state.hub
    return guard.client_address(request.scope, state.settings.trusted_proxies)


router = APIRouter(prefix="/api/v1")


# --- public ---------------------------------------------------------------


@router.get("/health", tags=["hub"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/hub", tags=["hub"])
def get_hub(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Role and term of this hub, so clients can find the primary."""
    return hub_info(state, detail=False)


# --- auth -----------------------------------------------------------------


@router.post("/auth/login", tags=["auth"])
def login(body: LoginBody, request: Request, response: Response, state: HubState = Depends(get_state)) -> dict[str, bool]:
    client = _client(request)
    wait = state.throttle.locked(client)
    if wait:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Too many failed attempts. Try again in {int(wait) + 1} s.",
        )
    if not state.password.configured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "No admin password is configured on this hub.")
    if not state.password.check(body.password):
        state.throttle.failed(client)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong password")
    state.throttle.succeeded(client)
    set_session_cookie(response, request, state.sessions.issue(remember=body.remember),
                       state.sessions.lifetime if body.remember else None)
    return {"ok": True}


def set_session_cookie(response: Response, request: Request, token: str, max_age: int | None) -> None:
    """The admin session cookie. SameSite=Lax, not Strict: the browser then
    sends it when you follow a link to the dashboard from another page (a
    bookmark page, another dashboard), so you stay signed in. Changes are
    still safe from other sites: every change is a POST, PUT, PATCH or
    DELETE with a JSON body, which Lax never sends cross-site."""
    settings = request.app.state.hub.settings
    secure = {"on": True, "off": False}.get(settings.cookie_secure,
                                            guard.scheme(request.scope, settings.trusted_proxies) == "https")
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


@router.post("/auth/logout", tags=["auth"])
def logout(request: Request, response: Response, state: HubState = Depends(get_state)) -> dict[str, bool]:
    """Sign this browser out. The session is ended on the hub too, so a
    copy of the cookie stops working."""
    state.sessions.end(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.post("/auth/logout-all", tags=["auth"], dependencies=[Depends(require_admin)])
def logout_all(response: Response, state: HubState = Depends(get_state)) -> dict[str, bool]:
    """Sign out everywhere: every browser signed in to this hub, this one
    included, has to sign in again."""
    state.sessions.end_all()
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/auth/me", tags=["auth"], dependencies=[Depends(require_admin)])
def me() -> dict[str, str]:
    return {"user": "admin"}


# --- dashboard ------------------------------------------------------------


@router.get("/dashboard", tags=["dashboard"], dependencies=[Depends(require_admin)])
def dashboard(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Everything the dashboard needs in one call, from cached data."""
    return build_dashboard(state)


@router.get("/nodes", tags=["nodes"], dependencies=[Depends(require_admin)])
def nodes(state: HubState = Depends(get_state)) -> list[dict[str, Any]]:
    return build_nodes(state)


@router.patch(
    "/nodes/{name}",
    tags=["nodes"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def patch_node(name: str, body: NodePatch, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Change a node's settings: the address used for links to its
    containers, the temperature sensor and maximum used for its chart, each
    fan's maximum, and which sensors and fans are switched off. Only the
    fields sent are changed."""
    node = state.db.get_node(name)
    if node is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such node")
    sent = body.model_fields_set
    if "address" in sent:
        state.db.set_node_address(name, (body.address or "").strip() or None)
    prefs = dict(node.prefs or {})
    for field in ("temp_max", "temp_sensor"):
        if field in sent:
            value = getattr(body, field)
            if value is None:
                prefs.pop(field, None)
            else:
                prefs[field] = value
    if "fan_max" in sent:
        fans = dict(prefs.get("fan_max") or {})
        for label, value in (body.fan_max or {}).items():
            if value is None:
                fans.pop(label, None)
            else:
                fans[label] = value
        prefs["fan_max"] = fans
    if "names" in sent:
        names = dict(prefs.get("names") or {})
        for key, value in (body.names or {}).items():
            value = (value or "").strip()
            if value:
                names[key] = value
            else:
                names.pop(key, None)
        if len(names) > 200:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Too many names")
        if names:
            prefs["names"] = names
        else:
            prefs.pop("names", None)
    for field in ("hidden_temps", "hidden_fans"):
        if field in sent:
            labels = sorted(set(getattr(body, field) or []))
            if labels:
                prefs[field] = labels
            else:
                prefs.pop(field, None)
    state.db.set_node_prefs(name, prefs)
    return {"ok": True, "prefs": prefs}


@router.get("/updates", tags=["updates"], dependencies=[Depends(need("updates"))])
def updates(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Every checked container with how its image compares with its
    registry, newest problems first, and the state of the checker."""
    nodes = build_nodes(state, with_widgets=False)
    policies = get_policies(state.db)
    modes = stack_modes(state.db)
    items = []
    for n in nodes:
        for c in n["containers"]:
            u = c.get("update")
            if u is None:
                continue
            policy = policy_for(policies, c["key"])
            items.append(
                {
                    "key": c["key"],
                    "node": n["name"],
                    "container": c.get("name"),
                    "service": (c.get("service") or {}).get("name"),
                    "icon": c.get("icon"),
                    "state": c.get("state"),
                    # Why Ops can't update this container now, or None.
                    "blocked": state.commands.why_not(n["name"], c) if state.commands else "not available",
                    # Whether that is for good (pinned by digest, not managed by
                    # the deploy backend) rather than for now (offline, standby).
                    "cannot_update": bool(state.commands and state.commands.cannot_update(c)),
                    "policy": policy,
                    # Why it must stay manual (Ops itself, a scanner), or None.
                    "policy_fixed": policy_fixed(c.get("image")),
                    # Why the policy won't update it by itself, or None.
                    "policy_note": auto_note(policy, c, u),
                    "policy_warning": policy_warning(c.get("image"), policy),
                    # The compose stack it belongs to, and whether that stack's
                    # containers update together (the default).
                    "stack": project_of(c),
                    "stack_together": together(modes, n["name"], project_of(c)),
                    **u,
                }
            )
    order = {"update": 0, "untagged": 1, "newer": 2, "major": 3, "unknown": 4, "unchecked": 5, "current": 6}
    items.sort(key=lambda i: (order.get(i["status"], 9), i["node"], i["container"] or ""))
    return {"summary": update_summary(state, nodes), "items": items}


@router.get("/updates/notes", tags=["updates"], dependencies=[Depends(require_admin)])
def release_notes(key: str = Query(..., max_length=300), state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Release notes for a container's image, from GitHub, newer than the
    version it runs when that is known. Fetched on request, cached an hour."""
    for n in build_nodes(state, with_widgets=False):
        for c in n["containers"]:
            if c["key"] == key:
                return state.release_notes.for_container(c, c.get("update"))
    raise HTTPException(status.HTTP_404_NOT_FOUND, "No such container")


def _containers(state: HubState) -> dict[str, dict[str, Any]]:
    return {c["key"]: c for n in build_nodes(state, with_widgets=False) for c in n["containers"]}


def _blocked(state: HubState, keys: list[str]) -> str | None:
    known = _containers(state)
    for k in keys:
        why = state.commands.why_not(split_key(k)[0], known.get(k))
        if why:
            return f"{known.get(k, {}).get('name') or k}: {why}"
    return None


def _known_keys(state: HubState, keys: list[str]) -> list[str]:
    known = _containers(state)
    out: list[str] = []
    for k in keys:
        if k not in known or split_key(k) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"No such container: {k[:100]}")
        if k not in out:
            out.append(k)
    if not out:
        raise HTTPException(422, "Choose at least one container.")
    if len(out) > MAX_ITEMS:
        raise HTTPException(422, f"At most {MAX_ITEMS} containers at a time.")
    return out


@router.post(
    "/updates/preview",
    tags=["updates"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
async def preview_updates(body: KeysBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Ask each node's executor what an update would run, without running
    it: the exact compose commands for the pull and the redeploy."""
    keys = _known_keys(state, body.keys)
    why = _blocked(state, keys)
    if why:
        raise HTTPException(status.HTTP_409_CONFLICT, why)
    return {"items": await state.jobs.preview(keys)}


@router.post(
    "/updates/apply",
    tags=["updates"],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
async def apply_updates(body: ApplyBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Update the chosen containers: pull, redeploy just that service, then
    wait for it to be healthy. Runs in the background; poll the job."""
    if not body.confirm:
        raise HTTPException(422, "Confirm the preview first.")
    keys = _known_keys(state, body.keys)
    why = _blocked(state, keys)
    if why:
        raise HTTPException(status.HTTP_409_CONFLICT, why)
    return state.jobs.start("update", keys)


@router.post(
    "/updates/rollback",
    tags=["updates"],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
async def rollback_update(body: RollbackBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Put a container back on the image it ran before its last update."""
    if not body.confirm:
        raise HTTPException(422, "Confirm the rollback first.")
    keys = _known_keys(state, [body.key])
    if is_self_image(_containers(state)[keys[0]].get("image")):
        raise HTTPException(status.HTTP_409_CONFLICT, SELF_ROLLBACK_REASON)
    why = _blocked(state, keys)
    if why:
        raise HTTPException(status.HTTP_409_CONFLICT, why)
    return state.jobs.start("rollback", keys)


@router.post(
    "/containers/control",
    tags=["containers"],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
async def control_container(body: ControlBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Start, stop or restart one container through its node's executor.
    Runs in the background as a job (see /updates/jobs); the executor
    refuses unless its config turns container control on."""
    if not body.confirm:
        raise HTTPException(422, f"Confirm the {body.action} first.")
    [key] = _known_keys(state, [body.key])
    container = _containers(state)[key]
    why = control_why_not(container.get("image"), body.action) or state.commands.can_send(split_key(key)[0])
    if why:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{container.get('name') or key}: {why}")
    return state.jobs.start(body.action, [key])


@router.put(
    "/updates/policy",
    tags=["updates"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def put_update_policy(body: PolicyBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Set a container's update policy: manual (the default), auto-patch or
    auto-all. Automatic updates run on the primary after each update check."""
    known = _containers(state)
    c = known.get(body.key)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No such container: {body.key[:100]}")
    fixed = policy_fixed(c.get("image"))
    if body.policy != "manual" and fixed:
        raise HTTPException(status.HTTP_409_CONFLICT, fixed)
    set_policy(state.db, body.key, body.policy)
    return {"key": body.key, "policy": body.policy, "policy_note": auto_note(body.policy, c, c.get("update")),
            "policy_warning": policy_warning(c.get("image"), body.policy)}


@router.put(
    "/updates/stack",
    tags=["updates"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def put_stack_mode(body: StackModeBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Whether a compose stack's containers update together as one group
    (the default) or one at a time."""
    known = any(n["name"] == body.node and any(project_of(c) == body.project for c in n["containers"])
                for n in build_nodes(state, with_widgets=False))
    if not known:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such stack")
    set_together(state.db, body.node, body.project, body.together)
    return {"node": body.node, "project": body.project, "together": body.together}


@router.get("/security/findings", tags=["security"], dependencies=[Depends(require_admin)])
def security_findings(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Security findings, worst first, accepted ones last, with counts."""
    items = audit.findings(state)
    scanner = state.scans.status() if state.scans is not None else None
    from .hostcheck import status as host_status
    from .tailscale import status as tailscale_status

    return {"summary": audit.summary(items), "items": items, "scanner": scanner, "hosts": host_status(state.db),
            "tailscale": tailscale_status(state)}


@router.get("/security/vulnerabilities.txt", tags=["security"], dependencies=[Depends(require_admin)])
def vulnerabilities_report(view: bool = Query(False), state: HubState = Depends(get_state)) -> Response:
    """Every scanned image's vulnerabilities as plain text: a file to save,
    or with ?view=true shown in the browser."""
    from . import vulnreport

    how = "inline" if view else "attachment"
    return Response(vulnreport.report(state), media_type="text/plain; charset=utf-8", headers={
        "Content-Disposition": f'{how}; filename="{vulnreport.filename()}"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@router.put(
    "/security/accept",
    tags=["security"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def accept_finding(body: AcceptBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Accept a finding (it stays listed but stops alerting), or undo that."""
    if body.accepted and not any(f["id"] == body.id for f in audit.findings(state)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such finding")
    audit.set_accepted(state.db, body.id, body.accepted)
    return {"id": body.id, "accepted": body.accepted}


@router.put(
    "/security/accept-many",
    tags=["security"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def accept_findings(body: AcceptManyBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Accept several findings at once (for example every finding of one
    type), or undo that. Ids that are no longer found are skipped when
    accepting."""
    ids = list(dict.fromkeys(body.ids))
    if body.accepted:
        current = {f["id"] for f in audit.findings(state)}
        ids = [i for i in ids if i in current]
    audit.set_accepted_many(state.db, ids, body.accepted)
    return {"ids": ids, "accepted": body.accepted}


@router.get("/control", tags=["control"], dependencies=[Depends(require_admin)])
def get_control(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Which hub is in control, its term, and any takeover."""
    return control.status(state)


async def _control_alert(state: HubState, title: str, message: str) -> None:
    if state.notifier.configured:
        await state.notifier.send(title, message, priority="high", tags=["arrows_counterclockwise"])


@router.post("/control/take-over", tags=["control"], dependencies=[Depends(require_admin)])
async def take_over(body: ConfirmBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """On the standby: take control. Raises the term, so executors refuse
    the primary's commands from now on, until control is handed back."""
    if not body.confirm:
        raise HTTPException(422, "Confirm the takeover first.")
    try:
        data = control.take_over(state)
    except control.ControlError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    await _control_alert(
        state, f"{state.settings.hub_name} took over",
        f"{state.settings.hub_name} is in control (term {data['term']}). {data['other']} is read-only "
        "until control is handed back on it.",
    )
    return control.status(state)


@router.post("/control/hand-back", tags=["control"], dependencies=[Depends(require_admin)])
async def hand_back(body: ConfirmBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """On the primary, after a takeover: take control back. The standby
    returns to standby at its next check-in."""
    if not body.confirm:
        raise HTTPException(422, "Confirm first.")
    try:
        data = control.hand_back(state)
    except control.ControlError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    await _control_alert(
        state, f"{state.settings.hub_name} is in control again",
        f"Control handed back to {state.settings.hub_name} (term {data['term']}); "
        f"{data.get('other') or 'the standby'} returns to standby.",
    )
    return control.status(state)


@router.get("/updates/jobs", tags=["updates"], dependencies=[Depends(require_admin)])
def update_jobs(limit: int = Query(20, ge=1, le=200), state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Recent update and rollback jobs, newest first."""
    return {"jobs": state.db.list_jobs(limit)}


@router.get("/updates/jobs/{job_id}", tags=["updates"], dependencies=[Depends(require_admin)])
def update_job(job_id: str, state: HubState = Depends(get_state)) -> dict[str, Any]:
    job = state.db.get_job(job_id[:64])
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such job")
    return job


@router.post(
    "/updates/check",
    tags=["updates"],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(need("updates")), Depends(require_writable)],
)
def check_updates(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Check now. Only the primary checks; a standby shows its results."""
    outcome = state.updates.request_check()
    if outcome == "too_soon":
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "A check was started less than a minute ago.")
    if state.commands is not None:
        state.commands.forget_unmanaged()
    return {"started": outcome == "started", "running": True}


@router.get("/nodes/{name}/metrics", tags=["nodes"], dependencies=[Depends(require_admin)])
def node_metrics(
    name: str,
    window: str = Query(history.DEFAULT_WINDOW, pattern="^(" + "|".join(history.WINDOWS) + ")$"),
    state: HubState = Depends(get_state),
) -> dict[str, Any]:
    """History for the combined temperature and fan chart, plus CPU and
    memory. Missing samples (node offline) are gaps, not zeros."""
    node = state.db.get_node(name)
    if node is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such node")
    return history.chart(state.db, node, window)


@router.get("/outages", tags=["alerts"], dependencies=[Depends(require_admin)])
def outages(
    node: str | None = Query(None, max_length=64),
    days: int = Query(30, ge=1, le=365),
    limit: int = Query(200, ge=1, le=1000),
    state: HubState = Depends(get_state),
) -> list[dict[str, Any]]:
    """Outage history from both sides: 'hub' rows are when the hub lost
    contact, 'agent' rows are the node's own account, with whether its local
    network was up."""
    import time

    return state.db.list_outages(node, since=time.time() - days * 86400, limit=limit)


@router.get("/alerts", tags=["alerts"], dependencies=[Depends(require_admin)])
def alerts(state: HubState = Depends(get_state)) -> dict[str, Any]:
    return {
        "live": build_alerts(build_nodes(state), hub_info(state)),
        "ntfy": {"configured": state.notifier.configured, "server": state.notifier.server},
        "sends_alerts": state.writable,
    }


@router.post(
    "/alerts/test",
    tags=["alerts"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
async def test_alert(state: HubState = Depends(get_state)) -> dict[str, bool]:
    """Send a test notification through ntfy."""
    if not state.notifier.configured:
        raise HTTPException(status.HTTP_409_CONFLICT, "ntfy is not configured on this hub.")
    ok = await state.notifier.send(
        "Ops test alert", f"Alerts from hub {state.settings.hub_name} reach this topic.", "low", ["white_check_mark"]
    )
    if not ok:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "ntfy did not accept the message. Check the hub's log.")
    return {"ok": True}


@router.get("/widgets/types", tags=["widgets"], dependencies=[Depends(require_admin)])
def widget_types() -> list[dict[str, Any]]:
    """Services with richer widgets, and the credentials each one needs."""
    from .widgets import describe_types

    return describe_types()


@router.put("/widgets/config", tags=["widgets"], dependencies=[Depends(require_admin), Depends(require_writable)])
async def put_widget_config(body: WidgetConfigBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Store a tile's widget credentials, encrypted. They are never returned."""
    if not body.item.startswith("container:"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Widgets belong to container tiles.")
    existing = state.db.widget_configs().get(body.item) or {}
    creds = (state.secrets.open(existing["secret"]) if existing.get("secret") else None) or {}
    for field in ("api_key", "username", "password"):
        value = getattr(body, field)
        if value is None:
            continue
        if value.strip():
            creds[field] = value.strip()
        else:
            creds.pop(field, None)
    state.db.set_widget_config(body.item, body.url, state.secrets.seal(creds) if creds else None, body.insecure_tls)
    await state.widgets.poll_once(only=body.item)
    return {"ok": True, "configured": bool(creds), "widget": state.widgets.cache.get(body.item)}


@router.delete("/widgets/config", tags=["widgets"], dependencies=[Depends(require_admin), Depends(require_writable)])
def delete_widget_config(item: str = Query(..., max_length=300), state: HubState = Depends(get_state)) -> dict[str, bool]:
    """Forget a tile's widget credentials and settings."""
    state.widgets.cache.pop(item, None)
    return {"ok": state.db.delete_widget_config(item)}


@router.get("/layout", tags=["layout"], dependencies=[Depends(require_admin)])
def get_layout(state: HubState = Depends(get_state)) -> dict[str, Any]:
    return saved_layout(state)


@router.put("/layout", tags=["layout"], dependencies=[Depends(require_admin), Depends(require_writable)])
def put_layout(body: Layout, state: HubState = Depends(get_state)) -> dict[str, Any]:
    layout = body.model_dump(exclude_none=True)
    state.db.set_setting("layout", layout)
    return layout


@router.get("/background", tags=["theme"], dependencies=[Depends(require_admin)])
def get_background(state: HubState = Depends(get_state)) -> Response:
    """The dashboard's background image. Its address carries its version, so
    browsers may keep it."""
    found = background.load(state.db)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No background image")
    data, mime, version = found
    return Response(data, media_type=mime, headers={
        "Cache-Control": "private, max-age=31536000, immutable",
        "ETag": f'"{version}"',
        "X-Content-Type-Options": "nosniff",
    })


@router.put("/background", tags=["theme"], dependencies=[Depends(require_admin), Depends(require_writable)])
async def put_background(request: Request, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Upload the background image: the raw PNG, JPEG or WebP file as the
    request body, at most 3 MB."""
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > background.MAX_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The image is larger than 3 MB.")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > background.MAX_BYTES:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The image is larger than 3 MB.")
    try:
        stored = background.store(state.db, bytes(data))
    except background.BadImage as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(err)) from None
    return {**stored, "opacity": background.opacity(state.db)}


@router.delete("/background", tags=["theme"], dependencies=[Depends(require_admin), Depends(require_writable)])
def delete_background(state: HubState = Depends(get_state)) -> dict[str, bool]:
    state.db.set_setting(background.IMAGE_SETTING, None)
    return {"ok": True}


@router.put("/background/opacity", tags=["theme"], dependencies=[Depends(require_admin), Depends(require_writable)])
def put_background_opacity(body: OpacityBody, state: HubState = Depends(get_state)) -> dict[str, float]:
    state.db.set_setting(background.OPACITY_SETTING, body.opacity)
    return {"opacity": body.opacity}


@router.get("/icons/uploaded", tags=["layout"], dependencies=[Depends(require_admin)])
def list_uploaded_icons(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Icons uploaded to this hub (names and sizes, not the images)."""
    from . import uploaded_icons

    return {"icons": uploaded_icons.listing(state.db), "max_bytes": uploaded_icons.MAX_BYTES}


@router.post("/icons/uploaded", tags=["layout"], dependencies=[Depends(require_admin), Depends(require_writable)])
async def upload_icon(request: Request, name: str | None = Query(None, max_length=120),
                      state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Upload an icon: the raw PNG or WebP file as the request body, at most
    256 KB. Answers with its icon name (`up-…`) for tiles and links."""
    from . import uploaded_icons

    limit = uploaded_icons.MAX_BYTES
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > limit:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The icon is larger than 256 KB.")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > limit:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The icon is larger than 256 KB.")
    try:
        return uploaded_icons.store(state.db, bytes(data), name)
    except uploaded_icons.BadIcon as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(err)) from None


@router.get("/icons/uploaded/{icon_id}", tags=["layout"], dependencies=[Depends(require_admin)])
def get_uploaded_icon(icon_id: str, state: HubState = Depends(get_state)) -> Response:
    from . import uploaded_icons

    found = uploaded_icons.load(state.db, icon_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such icon")
    data, mime = found
    return Response(data, media_type=mime, headers={
        "Cache-Control": "private, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
    })


@router.delete("/icons/uploaded/{icon_id}", tags=["layout"],
               dependencies=[Depends(require_admin), Depends(require_writable)])
def delete_uploaded_icon(icon_id: str, state: HubState = Depends(get_state)) -> dict[str, bool]:
    from . import uploaded_icons

    if not uploaded_icons.remove(state.db, icon_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such icon")
    return {"ok": True}


@router.get("/themes", tags=["theme"], dependencies=[Depends(require_admin)])
def themes(state: HubState = Depends(get_state)) -> list[dict[str, Any]]:
    return list_themes(state.settings.themes_dir)


@router.put("/theme", tags=["theme"], dependencies=[Depends(require_admin), Depends(require_writable)])
def put_theme(body: ThemeBody, state: HubState = Depends(get_state)) -> dict[str, str]:
    if body.theme not in {t["id"] for t in list_themes(state.settings.themes_dir)}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such theme")
    state.db.set_setting("theme", body.theme)
    return {"theme": body.theme}


# --- actions ------------------------------------------------------------------


@router.get("/actions", tags=["actions"])
def get_actions(state: HubState = Depends(get_state), caller: Caller = Depends(need("read"))) -> dict[str, Any]:
    """Named actions. Device tokens get each action's name and whether it can
    run now, not its MAC address or senders."""
    from . import actions

    items = [actions.public(a, state, full=caller.admin) for a in actions.list_actions(state.db)]
    if not caller.admin:
        return {"actions": items, "writable": state.writable}
    return {"actions": items, "runs": actions.runs(state.db)[:20], "writable": state.writable}


@router.put("/actions", tags=["actions"], dependencies=[Depends(require_admin), Depends(require_writable)])
def put_action(body: ActionBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    from . import actions

    known = {n.name for n in state.db.list_nodes()}
    unknown = [n for n in body.senders if n not in known]
    if unknown:
        raise HTTPException(422, f"Unknown node: {', '.join(unknown)}")
    try:
        action = actions.put_action(state.db, body.model_dump())
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such action") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return actions.public(action, state)


@router.delete("/actions/{action_id}", tags=["actions"], dependencies=[Depends(require_admin), Depends(require_writable)])
def delete_action(action_id: str, state: HubState = Depends(get_state)) -> dict[str, bool]:
    from . import actions

    if not actions.delete_action(state.db, action_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such action")
    return {"ok": True}


@router.post("/actions/{action_id}/run", tags=["actions"])
async def run_action(action_id: str, request: Request, state: HubState = Depends(get_state),
                     caller: Caller = Depends(need("actions"))) -> dict[str, Any]:
    """Run a named action. Only the hub in control runs actions (409 here
    means: ask the other hub)."""
    from . import actions

    try:
        entry = await actions.run(state, action_id, who=caller.label(request))
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such action") from None
    except actions.ActionError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    return entry


# --- companion apps -----------------------------------------------------------


@router.get("/summary", tags=["companion"], dependencies=[Depends(need("read"))])
def get_summary(containers: bool = Query(False), state: HubState = Depends(get_state)) -> dict[str, Any]:
    """A compact status summary for widgets: per node online state,
    temperature, CPU, memory, container counts, updates waiting and alerts,
    plus this hub's role and term. With containers=true, each container's
    state, health and whether an update waits."""
    from .companion import summary

    return summary(state, containers=containers)


@router.get("/events", tags=["companion"], dependencies=[Depends(need("read"))])
async def get_events(request: Request, state: HubState = Depends(get_state)) -> StreamingResponse:
    """Server-Sent Events: a `summary` event (the same body as /summary) at
    once and whenever it changes, checked every 5 seconds, and a keep-alive
    comment every 25 seconds."""
    from .companion import MAX_STREAMS, events

    if state.streams.open >= MAX_STREAMS:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many open event streams")
    state.streams.open += 1

    async def body():
        try:
            async for chunk in events(state, request.is_disconnected):
                yield chunk
        finally:
            state.streams.open -= 1

    return StreamingResponse(body(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/live", tags=["dashboard"], dependencies=[Depends(require_admin)])
async def get_live(request: Request, state: HubState = Depends(get_state)) -> StreamingResponse:
    """Server-Sent Events for live tiles: a `live` event per node reading
    ({node, metrics}, the metrics in the same shape as the stored ones)
    while the stream is open. The hub asks agents for readings only while
    someone is watching. 404 when live tiles are off (OPS_LIVE_INTERVAL=0)."""
    from .live import MAX_STREAMS

    live = state.live
    if live is None or not live.enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Live tiles are off on this hub")
    if len(live.queues) >= MAX_STREAMS:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many open live streams")
    return StreamingResponse(live.stream(request.is_disconnected), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/tokens", tags=["companion"], dependencies=[Depends(require_admin)])
def get_tokens(state: HubState = Depends(get_state)) -> dict[str, Any]:
    from . import tokens

    return {"tokens": [tokens.public(state.db, t) for t in tokens.list_tokens(state.db)], "scopes": list(tokens.SCOPES)}


@router.post("/tokens", tags=["companion"], dependencies=[Depends(require_admin), Depends(require_writable)])
def create_token(body: TokenBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Make a device token. The token is in this answer only; Ops keeps its hash."""
    from . import tokens

    try:
        record, token = tokens.create(state.db, body.name, list(body.scopes))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {**tokens.public(state.db, record), "token": token}


@router.delete("/tokens/{token_id}", tags=["companion"], dependencies=[Depends(require_admin), Depends(require_writable)])
def delete_token(token_id: str, state: HubState = Depends(get_state)) -> dict[str, bool]:
    from . import tokens

    if not tokens.revoke(state.db, token_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such token")
    return {"ok": True}
