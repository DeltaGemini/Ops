# SPDX-License-Identifier: AGPL-3.0-or-later
"""Application factory: the web app (UI + API) and the agent endpoint."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .agents import create_agent_app
from .api import router, set_session_cookie
from .security import SESSION_COOKIE
from .state import HubState

# FastAPI ships optional OpenTelemetry instrumentation. Ops sends no
# telemetry, so all of it is switched off explicitly, whatever the
# environment says.
NO_TELEMETRY = {
    "tracing": False,
    "metrics": False,
    "logs": False,
    "operation_spans": False,
    "auto_configure": False,
}

# The largest request body the web app reads, except where a route allows more.
WEB_BODY_LIMIT = 1024 * 1024


def security_headers_for(icon_cdn: str | None) -> dict[str, str]:
    """The icon CDN, when set, is the only outside origin the page may load
    from: images, and the icon indexes the icon picker searches."""
    extra = f" {icon_cdn}" if icon_cdn else ""
    return {
        "Content-Security-Policy": (
            f"default-src 'self'; img-src 'self' data:{extra}; style-src 'self'; script-src 'self'; "
            f"connect-src 'self'{extra}; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
    }



def create_web_app(state: HubState) -> FastAPI:
    app = FastAPI(
        title="Ops",
        version=__version__,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/v1/openapi.json",
        telemetry=NO_TELEMETRY,
    )
    app.state.hub = state
    app.include_router(router)
    headers = security_headers_for(state.settings.icon_cdn)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        # Renew a session that is in use, so it doesn't run out while used.
        if request.url.path.startswith("/api/") and request.url.path != "/api/v1/auth/logout" and response.status_code < 400:
            renewed = state.sessions.renewal(request.cookies.get(SESSION_COOKIE))
            if renewed:
                token, remember = renewed
                set_session_cookie(response, request, token, state.sessions.lifetime if remember else None)
        if not request.url.path.startswith("/api/docs"):
            for k, v in headers.items():
                response.headers.setdefault(k, v)
        return response

    from . import background
    from .guard import Guard

    app.add_middleware(Guard, limit=WEB_BODY_LIMIT, settings=state.settings, check_origin=True, limits={
        "/api/v1/auth/login": 4 * 1024,
        "/api/v1/background": background.MAX_BYTES + 64 * 1024,
    })

    web_dir: Path | None = state.settings.web_dir
    if web_dir and (web_dir / "index.html").is_file():
        if (web_dir / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=web_dir / "assets"), name="assets")
        index = web_dir / "index.html"

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith("api/"):
                return JSONResponse({"detail": "Not Found"}, status_code=404)
            candidate = (web_dir / path).resolve()
            if path and candidate.is_file() and web_dir.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app


def create_apps(state: HubState) -> tuple[FastAPI, FastAPI]:
    return create_web_app(state), create_agent_app(state)
