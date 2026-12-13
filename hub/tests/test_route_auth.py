# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every API route needs a login, except a short list that must work
before one. A new route that forgets its login check fails here."""

from __future__ import annotations

import re

# Routes that answer without a login, and why.
PUBLIC = {
    ("GET", "/api/v1/health"),  # container health checks
    ("GET", "/api/v1/hub"),  # the login page's name, role and theme
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/logout"),
}


def _routes(app):
    # FastAPI's route list nests included routers; the OpenAPI description
    # lists every published route flat.
    for path, ops in app.openapi()["paths"].items():
        if path.startswith("/api/v1"):
            for method in ops:
                yield method.upper(), path


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


def test_every_route_needs_a_login(apps, web):
    routes = list(_routes(apps[0]))
    assert len(routes) > 40  # the list really was read
    open_ = set()
    for method, path in routes:
        r = web.request(method, _concrete(path), headers={"x-requested-with": "ops"})
        if r.status_code not in (401, 403):
            open_.add((method, path))
    assert open_ == PUBLIC
