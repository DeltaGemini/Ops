# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validated shapes for agent messages and API bodies.

Limits keep a misbehaving client from filling the database.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Short = Annotated[str, StringConstraints(max_length=256)]
Name = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")]
ItemKey = Annotated[str, StringConstraints(min_length=1, max_length=300)]

# Only these container labels are kept; everything else is dropped by the
# agent and again here.
ALLOWED_LABEL_PREFIXES = ("ops.",)
ALLOWED_LABELS = {
    "com.docker.compose.project",
    "com.docker.compose.service",
    "org.opencontainers.image.source",
    "org.opencontainers.image.version",
    "org.opencontainers.image.title",
}


def filter_labels(labels: dict[str, str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in (labels or {}).items():
        if k in ALLOWED_LABELS or k.startswith(ALLOWED_LABEL_PREFIXES):
            out[k[:128]] = str(v)[:512]
    return out


class Strict(BaseModel):
    model_config = ConfigDict(extra="ignore")


# --- agent → hub ----------------------------------------------------------


class Port(Strict):
    ip: Short = ""
    private: int = Field(ge=0, le=65535)
    public: int | None = Field(default=None, ge=0, le=65535)
    type: Literal["tcp", "udp", "sctp"] = "tcp"


class Container(Strict):
    id: Annotated[str, StringConstraints(max_length=64)]
    name: Short
    image: Short
    image_id: Short = ""
    state: Short = ""
    status: Short = ""
    created: int = 0
    ports: list[Port] = Field(default_factory=list, max_length=64)
    labels: dict[str, str] = Field(default_factory=dict)

    @field_validator("labels", mode="before")
    @classmethod
    def _labels(cls, v: object) -> dict[str, str]:
        return filter_labels(v if isinstance(v, dict) else {})


class HostInfo(Strict):
    hostname: Short = ""
    os: Short = ""
    kernel: Short = ""
    arch: Short = ""
    uptime: float = 0


class DockerInfo(Strict):
    available: bool = False
    version: Short = ""
    error: Short = ""


class Hello(Strict):
    type: Literal["hello"]
    agent_version: Short = ""
    node_name: Short = ""
    address: Short = ""


class Snapshot(Strict):
    type: Literal["snapshot"]
    collected_at: float = 0
    host: HostInfo = Field(default_factory=HostInfo)
    docker: DockerInfo = Field(default_factory=DockerInfo)
    containers: list[Container] = Field(default_factory=list, max_length=1000)


class Heartbeat(Strict):
    type: Literal["heartbeat"]


# --- API bodies -----------------------------------------------------------

Size = Literal["s", "m", "l"]


class Group(Strict):
    id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    title: Annotated[str, StringConstraints(max_length=80)] = ""
    collapsed: bool = False
    items: list[ItemKey] = Field(default_factory=list, max_length=2000)


class ItemOverride(Strict):
    title: Annotated[str, StringConstraints(max_length=80)] | None = None
    url: Annotated[str, StringConstraints(max_length=500)] | None = None
    size: Size | None = None

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if v and not re.match(r"^https?://", v):
            raise ValueError("url must start with http:// or https://")
        return v or None


class Layout(Strict):
    version: Literal[1] = 1
    groups: list[Group] = Field(default_factory=list, max_length=100)
    hidden: list[ItemKey] = Field(default_factory=list, max_length=2000)
    overrides: dict[ItemKey, ItemOverride] = Field(default_factory=dict)

    @field_validator("overrides")
    @classmethod
    def _limit(cls, v: dict) -> dict:
        if len(v) > 2000:
            raise ValueError("too many overrides")
        return v


class LoginBody(Strict):
    password: Annotated[str, StringConstraints(max_length=1024)]


class NodePatch(Strict):
    address: Annotated[str, StringConstraints(max_length=253)] | None = None


class ThemeBody(Strict):
    theme: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[a-z0-9-]+$")]
