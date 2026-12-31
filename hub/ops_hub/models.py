# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validated shapes for agent messages and API bodies.

Limits keep a misbehaving client from filling the database.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from .icons import REF_PATTERN as ICON_REF_PATTERN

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


class Mount(Strict):
    type: Short = ""
    source: Annotated[str, StringConstraints(max_length=300)] = ""
    destination: Annotated[str, StringConstraints(max_length=300)] = ""
    rw: bool = False


class ContainerConfig(Strict):
    """The security-relevant part of a container's configuration (never
    its environment)."""

    privileged: bool = False
    user: Short = ""
    read_only_rootfs: bool = False
    network_mode: Short = ""
    pid_mode: Short = ""
    ipc_mode: Short = ""
    cap_add: list[Short] = Field(default_factory=list, max_length=64)
    security_opt: list[Short] = Field(default_factory=list, max_length=32)
    memory: int = 0
    nano_cpus: int = 0
    cpu_quota: int = 0
    pids_limit: int = 0
    devices: int = 0
    mounts: list[Mount] = Field(default_factory=list, max_length=40)


class ContainerStats(Strict):
    """A running container's resource use, as its agent read it."""

    cpu: Annotated[float, Field(ge=0, le=100000)] | None = None  # % of one core
    mem_used: Annotated[int, Field(ge=0)] = 0  # bytes, without the page cache
    mem_limit: Annotated[int, Field(ge=0)] = 0
    rx_rate: Annotated[float, Field(ge=0)] | None = None  # bytes per second
    tx_rate: Annotated[float, Field(ge=0)] | None = None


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
    config: ContainerConfig | None = None
    stats: ContainerStats | None = None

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
    # True when the node has an executor the agent can hand commands to.
    executor: bool = False
    # True when the agent answers image list requests (agent 0.43 and
    # later, with Docker), and log tail requests (only when the node's
    # owner turned them on with OPS_CONTAINER_LOGS=on).
    images: bool = False
    logs: bool = False


class ExecResult(Strict):
    """An executor's answer to a signed command, carried by the agent."""

    type: Literal["exec_result"]
    request: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    result: dict[str, Any] = Field(default_factory=dict)


class ImageEntry(Strict):
    id: Annotated[str, StringConstraints(max_length=80)]
    tags: list[Short] = Field(default_factory=list, max_length=20)
    created: int = 0
    size: int = Field(default=0, ge=0)
    shared_size: int = -1  # -1 when the daemon didn't work it out


class ImageList(Strict):
    read_at: float = 0
    images: list[ImageEntry] = Field(default_factory=list, max_length=2000)
    error: Short = ""


class ImagesResult(Strict):
    """A node's image list, read when a hub asked; kept in memory only."""

    type: Literal["images_result"]
    request: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    result: ImageList = Field(default_factory=ImageList)


class LogLine(Strict):
    stream: Literal["stdout", "stderr", ""] = ""
    time: Annotated[str, StringConstraints(max_length=40)] = ""
    text: Annotated[str, StringConstraints(max_length=2100)] = ""


class LogTail(Strict):
    lines: list[LogLine] = Field(default_factory=list, max_length=1000)
    truncated: bool = False
    error: Short = ""


class LogsResult(Strict):
    """The tail of one container's log, passed on to whoever asked and
    never stored."""

    type: Literal["logs_result"]
    request: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    result: LogTail = Field(default_factory=LogTail)


class Socket(Strict):
    proto: Literal["tcp", "udp"]
    addr: Annotated[str, StringConstraints(max_length=64)]
    port: int = Field(ge=1, le=65535)


class NetworkInfo(Strict):
    """What the node listens on and its LAN address (agent 0.7 and later)."""

    lan: list[Annotated[str, StringConstraints(max_length=64)]] = Field(default_factory=list, max_length=8)
    listening: list[Socket] = Field(default_factory=list, max_length=512)
    docker: bool = False


class Snapshot(Strict):
    type: Literal["snapshot"]
    collected_at: float = 0
    host: HostInfo = Field(default_factory=HostInfo)
    docker: DockerInfo = Field(default_factory=DockerInfo)
    containers: list[Container] = Field(default_factory=list, max_length=1000)
    network: NetworkInfo | None = None


class Heartbeat(Strict):
    type: Literal["heartbeat"]


Label = Annotated[str, StringConstraints(min_length=1, max_length=64)]
NameKey = Annotated[str, StringConstraints(min_length=6, max_length=300, pattern=r"^(disk|temp|fan):.+$")]
Finite = Annotated[float, Field(allow_inf_nan=False)]


class Reading(Strict):
    label: Label
    value: Annotated[float, Field(allow_inf_nan=False, ge=-100, le=100000)]
    unit: Literal["C", "rpm", "%"]
    max: Annotated[float, Field(allow_inf_nan=False, ge=0, le=100000)] = 0


class Disk(Strict):
    mount: Short
    device: Short = ""
    fs_type: Annotated[str, StringConstraints(max_length=32)] = ""
    total: int = Field(ge=0)
    used: int = Field(ge=0)
    percent: Annotated[float, Field(allow_inf_nan=False, ge=0, le=100)] = 0


class Metrics(Strict):
    type: Literal["metrics"]
    collected_at: float = 0
    sources: list[Annotated[str, StringConstraints(max_length=80)]] = Field(default_factory=list, max_length=20)
    cpu: Annotated[float, Field(allow_inf_nan=False, ge=0, le=100)] | None = None
    mem_percent: Annotated[float, Field(allow_inf_nan=False, ge=0, le=100)] | None = None
    mem_total: int = Field(default=0, ge=0)
    mem_used: int = Field(default=0, ge=0)
    load1: Annotated[float, Field(allow_inf_nan=False, ge=0)] | None = None
    temps: list[Reading] = Field(default_factory=list, max_length=32)
    fans: list[Reading] = Field(default_factory=list, max_length=16)
    disks: list[Disk] = Field(default_factory=list, max_length=64)
    errors: list[Annotated[str, StringConstraints(max_length=256)]] = Field(default_factory=list, max_length=20)


class LiveMetrics(Metrics):
    """A quick reading for live tiles; passed on to open dashboards, never stored."""

    type: Literal["live_metrics"]  # type: ignore[assignment]


class AgentOutage(Strict):
    start: Finite
    end: Finite
    local_network: Literal["up", "down", "unknown"] = "unknown"


class OutageReport(Strict):
    type: Literal["outage_report"]
    outages: list[AgentOutage] = Field(default_factory=list, max_length=50)


# --- API bodies -----------------------------------------------------------

Size = Literal["s", "m", "l", "strip"]


class Group(Strict):
    id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    title: Annotated[str, StringConstraints(max_length=80)] = ""
    collapsed: bool = False
    # Most tiles on one row of this section; none means the automatic
    # columns (6, 4, 2 or 1 by width). Narrow screens show fewer.
    columns: Annotated[int, Field(ge=1, le=8)] | None = None
    items: list[ItemKey] = Field(default_factory=list, max_length=2000)


IconRef = Annotated[str, StringConstraints(max_length=128, pattern=ICON_REF_PATTERN)]
LinkKey = Annotated[str, StringConstraints(pattern=r"^link:[A-Za-z0-9_-]{1,40}$")]


def _open_url(v: str | None) -> str | None:
    """An address the browser opens: http(s) only, no credentials."""
    if not v:
        return None
    import urllib.parse

    parts = urllib.parse.urlsplit(v)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise ValueError("url must start with http:// or https:// and hold no credentials")
    return v


class ItemOverride(Strict):
    title: Annotated[str, StringConstraints(max_length=80)] | None = None
    url: Annotated[str, StringConstraints(max_length=500)] | None = None
    size: Size | None = None
    icon: IconRef | None = None

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        return _open_url(v)


class Link(Strict):
    """A tile that only opens an address."""

    title: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    url: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    icon: IconRef | None = None
    description: Annotated[str, StringConstraints(max_length=120)] | None = None

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        return _open_url(v)


class Layout(Strict):
    version: Literal[1] = 1
    groups: list[Group] = Field(default_factory=list, max_length=100)
    hidden: list[ItemKey] = Field(default_factory=list, max_length=2000)
    overrides: dict[ItemKey, ItemOverride] = Field(default_factory=dict)
    links: dict[LinkKey, Link] = Field(default_factory=dict)

    @field_validator("overrides")
    @classmethod
    def _limit(cls, v: dict) -> dict:
        if len(v) > 2000:
            raise ValueError("too many overrides")
        return v

    @field_validator("links")
    @classmethod
    def _links(cls, v: dict) -> dict:
        if len(v) > 500:
            raise ValueError("too many links")
        return v


class LoginBody(Strict):
    password: Annotated[str, StringConstraints(max_length=1024)]
    # Keep the session cookie after the browser closes.
    remember: bool = True


class NodePatch(Strict):
    """Only the fields sent are changed; send null to clear one."""

    address: Annotated[str, StringConstraints(max_length=253)] | None = None
    temp_max: Annotated[float, Field(ge=30, le=150)] | None = None
    temp_sensor: Label | None = None
    # fan label → its maximum (rpm, or % for duty-only fans); null clears it
    fan_max: dict[Label, Annotated[float, Field(gt=0, le=100000)] | None] | None = None
    # Temperature sensors and fans switched off: not shown, charted or used
    # for alerts. Replaces the whole list; send [] or null to switch all on.
    hidden_temps: Annotated[list[Label], Field(max_length=64)] | None = None
    hidden_fans: Annotated[list[Label], Field(max_length=64)] | None = None
    # Names to show instead of what the node reports, for a disk (by its
    # mount point), a temperature sensor or a fan: "disk:/srv/media",
    # "temp:cpu_thermal", "fan:fan1" → a short name; null or "" clears one.
    names: dict[NameKey, Annotated[str, StringConstraints(max_length=40)] | None] | None = None

    @field_validator("names")
    @classmethod
    def _names(cls, v: dict | None) -> dict | None:
        if v is not None and len(v) > 64:
            raise ValueError("too many names")
        return v

    @field_validator("fan_max")
    @classmethod
    def _fans(cls, v: dict | None) -> dict | None:
        if v is not None and len(v) > 16:
            raise ValueError("too many fans")
        return v


class OpacityBody(Strict):
    opacity: Annotated[float, Field(ge=0, le=1)]


Density = Literal["auto", "comfortable", "compact"]


class DensityBody(Strict):
    density: Density


class ThemeBody(Strict):
    theme: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[a-z0-9-]+$")]


Secret = Annotated[str, StringConstraints(max_length=512)]


class WidgetConfigBody(Strict):
    """Credentials for one tile's widget. Omitted credentials keep the stored
    ones; an empty string clears them."""

    item: ItemKey
    api_key: Secret | None = None
    username: Annotated[str, StringConstraints(max_length=128)] | None = None
    password: Secret | None = None
    url: Annotated[str, StringConstraints(max_length=500)] | None = None
    insecure_tls: bool = False

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if not v:
            return None
        import urllib.parse

        parts = urllib.parse.urlsplit(v)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise ValueError("url must start with http:// or https:// and hold no credentials")
        return v


ContainerKey = Annotated[str, StringConstraints(min_length=1, max_length=300)]


class KeysBody(Strict):
    keys: list[ContainerKey] = Field(max_length=200)


class ApplyBody(KeysBody):
    confirm: bool = False
    # One node after another, stopping at the first failure: the rest are
    # left as they are and listed as skipped.
    stop_on_failure: bool = False


class AcceptBody(Strict):
    id: Annotated[str, StringConstraints(min_length=1, max_length=700)]
    accepted: bool = True
    # Why it's accepted, shown with the finding.
    reason: Annotated[str, StringConstraints(max_length=300)] | None = None
    # Accept for this many days; the finding is open again afterwards.
    days: int | None = Field(default=None, ge=1, le=3660)


class AcceptManyBody(Strict):
    ids: Annotated[list[Annotated[str, StringConstraints(min_length=1, max_length=700)]], Field(min_length=1, max_length=2000)]
    accepted: bool = True
    reason: Annotated[str, StringConstraints(max_length=300)] | None = None
    days: int | None = Field(default=None, ge=1, le=3660)


class ConfirmBody(Strict):
    confirm: bool = False


class NotificationKinds(Strict):
    """Which kinds of ntfy notification to send: {kind: on}. Kinds left
    out keep their current choice."""

    kinds: dict[str, bool] = Field(default_factory=dict, max_length=50)


class PolicyBody(Strict):
    key: ContainerKey
    policy: Literal["manual", "auto-patch", "auto-all"]


class WindowBody(Strict):
    """Hours (hub local time) when automatic updates may run; both null for any time."""

    start: int | None = Field(default=None, ge=0, le=23)
    end: int | None = Field(default=None, ge=0, le=24)


class WaitBody(Strict):
    """Days a new image waits before it is installed automatically."""

    days: int = Field(ge=0, le=30)


class StackModeBody(Strict):
    node: str = Field(min_length=1, max_length=100)
    project: str = Field(min_length=1, max_length=200)
    together: bool


class ControlBody(Strict):
    key: ContainerKey
    action: Literal["start", "stop", "restart"]
    confirm: bool = False


class RollbackBody(Strict):
    key: ContainerKey
    confirm: bool = False


class ActionBody(Strict):
    """A named action: Wake-on-LAN (wake), or shutting down or rebooting a
    node (shutdown, reboot). Without id a new action is made; with one,
    that action is replaced."""

    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{1,40}$")] | None = None
    name: Annotated[str, StringConstraints(min_length=1, max_length=60, strip_whitespace=True)]
    kind: Literal["wake", "shutdown", "reboot"] = "wake"
    icon: Annotated[str, StringConstraints(max_length=120)] | None = None
    # wake: the machine to wake, and the nodes whose executor may send it,
    # tried in this order.
    mac: Annotated[str, StringConstraints(max_length=17)] | None = None
    broadcast: Annotated[str, StringConstraints(max_length=15)] = "255.255.255.255"
    senders: Annotated[list[Label], Field(max_length=8)] = []
    # shutdown and reboot: the node to power off or restart. wake
    # (optional): the node this wakes, so its tile offers Wake.
    node: Label | None = None

    @field_validator("mac")
    @classmethod
    def _mac(cls, v: str | None) -> str | None:
        from .actions import parse_mac

        return None if v is None else parse_mac(v)

    @field_validator("broadcast")
    @classmethod
    def _broadcast(cls, v: str) -> str:
        from .actions import check_broadcast

        return check_broadcast(v)

    @model_validator(mode="after")
    def _shape(self) -> ActionBody:
        if self.kind == "wake":
            if not self.mac or not self.senders:
                raise ValueError("a wake action needs a MAC address and at least one sender")
        else:
            if not self.node:
                raise ValueError(f"a {self.kind} action needs the node to {self.kind}")
            self.mac, self.senders = None, []
        return self


class SnoozeBody(Strict):
    """Pause a node's alerts for this many hours; 0 ends the snooze."""

    hours: float = Field(ge=0, le=24 * 30)


class PowerBody(Strict):
    action: Literal["shutdown", "reboot", "wake"]
    confirm: bool = False


class TokenBody(Strict):
    name: Annotated[str, StringConstraints(min_length=1, max_length=60, strip_whitespace=True)]
    scopes: Annotated[list[Literal["read", "actions", "updates"]], Field(min_length=1, max_length=3)] = ["read", "actions"]


# --- scanner worker -----------------------------------------------------------

Digest = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
Severity = Literal["critical", "high", "medium", "low", "unknown"]


class SeverityCounts(BaseModel):
    model_config = ConfigDict(extra="ignore")
    critical: int = Field(0, ge=0, le=1_000_000)
    high: int = Field(0, ge=0, le=1_000_000)
    medium: int = Field(0, ge=0, le=1_000_000)
    low: int = Field(0, ge=0, le=1_000_000)
    unknown: int = Field(0, ge=0, le=1_000_000)


class Vulnerability(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    severity: Severity
    package: Annotated[str, StringConstraints(max_length=200)] = ""
    installed: Annotated[str, StringConstraints(max_length=120)] = ""
    fixed: Annotated[str, StringConstraints(max_length=200)] = ""
    title: Annotated[str, StringConstraints(max_length=300)] = ""
    url: Annotated[str, StringConstraints(max_length=300)] = ""

    @field_validator("url")
    @classmethod
    def _https_only(cls, v: str) -> str:
        return v if v.startswith("https://") else ""


class ScannerInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Annotated[str, StringConstraints(max_length=32)] = ""
    version: Annotated[str, StringConstraints(max_length=32)] = ""
    db_updated_at: Annotated[str, StringConstraints(max_length=40)] = ""


class WorkerPoll(BaseModel):
    model_config = ConfigDict(extra="ignore")
    version: Annotated[str, StringConstraints(max_length=32)] = ""
    scanner: ScannerInfo = Field(default_factory=ScannerInfo)
    # True when the worker can run port scans (worker 0.7 and later).
    port_scan: bool = False


class PackageSummary(BaseModel):
    """One package's (or package group's) share of an image's critical and
    high vulnerabilities, over all of them (workers 0.42 and later)."""
    model_config = ConfigDict(extra="ignore")
    name: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    installed: Annotated[str, StringConstraints(max_length=120)] = ""
    fixed: Annotated[str, StringConstraints(max_length=200)] = ""
    critical: Annotated[int, Field(ge=0)] = 0
    high: Annotated[int, Field(ge=0)] = 0
    fixable: Annotated[int, Field(ge=0)] = 0


class ScanResult(BaseModel):
    model_config = ConfigDict(extra="ignore")
    digest: Digest
    ok: bool
    error: Annotated[str, StringConstraints(max_length=500)] | None = None
    scanner: ScannerInfo = Field(default_factory=ScannerInfo)
    os: Annotated[str, StringConstraints(max_length=80)] = ""
    counts: SeverityCounts = Field(default_factory=SeverityCounts)
    fixable: SeverityCounts = Field(default_factory=SeverityCounts)
    # Vulnerabilities found only in kernel packages (not counted above).
    kernel: SeverityCounts = Field(default_factory=SeverityCounts)
    # What the scanner found to check ("os-pkgs (debian)"); None from a
    # worker older than 0.21, which didn't say.
    checked: list[Annotated[str, StringConstraints(max_length=70)]] | None = Field(default=None, max_length=20)
    vulns: list[Vulnerability] = Field(default_factory=list, max_length=500)
    # None from a worker older than 0.42, which didn't sum up packages.
    packages: list[PackageSummary] | None = Field(default=None, max_length=100)

    @field_validator("vulns", mode="before")
    @classmethod
    def _null_is_empty(cls, v: Any) -> Any:
        return [] if v is None else v


class PortScanResult(BaseModel):
    """One port scan of a node's LAN address, from the worker."""

    model_config = ConfigDict(extra="ignore")
    id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    address: Annotated[str, StringConstraints(max_length=64)]
    ok: bool
    error: Annotated[str, StringConstraints(max_length=300)] | None = None
    open: list[Annotated[int, Field(ge=1, le=65535)]] = Field(default_factory=list, max_length=1024)
    closed: int = Field(default=0, ge=0, le=65535)
    filtered: int = Field(default=0, ge=0, le=65535)
    seconds: float = Field(default=0, ge=0)

    @field_validator("open", mode="before")
    @classmethod
    def _null_open(cls, v: object) -> object:
        return [] if v is None else v


# --- host reports (failed logins, updates, firewall) ---------------------------

Text64 = Annotated[str, StringConstraints(max_length=64)]


class SSHSource(BaseModel):
    model_config = ConfigDict(extra="ignore")
    address: Text64
    count: int = Field(ge=0)


class SSHReport(BaseModel):
    model_config = ConfigDict(extra="ignore")
    failed_24h: int = Field(default=0, ge=0)
    failed_7d: int = Field(default=0, ge=0)
    invalid_users_7d: int = Field(default=0, ge=0)
    sources: list[SSHSource] = Field(default_factory=list, max_length=5)


class UpdatesReport(BaseModel):
    model_config = ConfigDict(extra="ignore")
    manager: Literal["apt", "pacman"]
    pending: int = Field(default=0, ge=0)
    security: int = Field(default=0, ge=0)
    packages: list[Annotated[str, StringConstraints(max_length=80)]] = Field(default_factory=list, max_length=30)
    lists_at: float = 0
    upgraded_at: float = 0
    unread: list[Annotated[str, StringConstraints(max_length=300)]] = Field(default_factory=list, max_length=20)


class FirewallReport(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tool: Text64 = ""
    active: bool = False
    input_policy: Text64 = ""
    input_rules: int = 0
    docker_user: int = -1
    v6_input_policy: Text64 = ""


class DiskHealth(BaseModel):
    """One drive's SMART health from the executor; -1 means not reported."""

    model_config = ConfigDict(extra="ignore")
    device: Annotated[str, StringConstraints(max_length=80)] = ""
    type: Text64 = ""
    model: Annotated[str, StringConstraints(max_length=80)] = ""
    passed: bool | None = None
    reallocated: int = -1
    pending: int = -1
    uncorrectable: int = -1
    media_errors: int = -1
    percent_used: int = -1
    critical_warning: int = -1
    temp_c: float = 0
    power_on_hours: int = 0
    error: Annotated[str, StringConstraints(max_length=200)] = ""


class HostReport(BaseModel):
    """A node's host report, from its executor (as root) or its agent
    (running directly on the host)."""

    model_config = ConfigDict(extra="ignore")
    collected_at: float = 0
    source: Text64 = ""
    ssh: SSHReport | None = None
    updates: UpdatesReport | None = None
    firewall: FirewallReport | None = None
    reboot_required: bool = False
    disks: list[DiskHealth] = Field(default_factory=list, max_length=16)
    problems: list[Annotated[str, StringConstraints(max_length=300)]] = Field(default_factory=list, max_length=10)

    @field_validator("problems", mode="before")
    @classmethod
    def _null_problems(cls, v: object) -> object:
        return [] if v is None else v


class HostReportMessage(Strict):
    type: Literal["host_report"]
    report: HostReport
