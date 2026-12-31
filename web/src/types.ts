// SPDX-License-Identifier: AGPL-3.0-or-later
// Shapes returned by the hub API (/api/v1).

/** On a standby: check-ins with the primary, and copies of its setup. */
export interface PrimaryStatus {
  name: string | null;
  url: string | null;
  last_checkin_at: number | null;
  last_attempt_at: number | null;
  last_setup_at: number | null;
  error: string | null;
  interval: number;
  reachable: boolean;
}

/** On a primary: a standby allowed to check in and copy the setup. */
export interface StandbyStatus {
  name: string;
  peer: string;
  last_checkin_at: number | null;
  /** Its copy of the setup matched this hub's at its last check-in. */
  in_sync: boolean;
  interval: number;
  online: boolean;
}

/** Which hub is in control, and any takeover (see the hub's control.py). */
export interface ControlStatus {
  configured_role: "primary" | "standby";
  role: "primary" | "standby";
  term: number;
  /** took_over: this standby is in control; superseded: this primary is read-only after a takeover;
   * took_back / handed_back: control returned to the primary. */
  event: "took_over" | "superseded" | "took_back" | "handed_back" | null;
  at: number | null;
  other: string | null;
  took_over_at?: number | null;
  copied_at?: number | null;
  jobs_during?: number;
}

export interface HubInfo {
  name: string;
  role: "primary" | "standby";
  term: number;
  writable: boolean;
  version: string;
  primary?: PrimaryStatus;
  standbys?: StandbyStatus[];
  /** Where the browser loads icons from; null when icons are switched off. */
  icon_cdn?: string | null;
  control?: ControlStatus;
}

export interface Port {
  ip: string;
  private: number;
  public?: number | null;
  type: string;
}

export interface Service {
  id: string;
  name: string;
  category: string;
}

export interface Container {
  key: string;
  id: string;
  name: string;
  image: string;
  state: string;
  status: string;
  created: number;
  ports: Port[];
  labels: Record<string, string>;
  service: Service | null;
  url: string | null;
  icon?: string | null;
  widget?: WidgetView;
  image_id?: string;
  /** How the image compares with its registry; absent when not checked. */
  update?: ContainerUpdate | null;
  /** Resource use of a running container, read by its agent every 30 s. */
  stats?: ContainerStats | null;
}

export interface ContainerStats {
  /** Percent of one core; missing until the agent has two samples. */
  cpu?: number | null;
  mem_used: number;
  mem_limit?: number;
  /** Bytes per second. */
  rx_rate?: number | null;
  tx_rate?: number | null;
}

/**
 * current: the newest image for its tag; update: the tag now points to a
 * newer image; newer: a higher version tag exists; untagged: the container
 * runs an image that no longer has a tag (usually pulled, not recreated);
 * major: only a higher major version exists (shown, not counted as waiting);
 * unknown: the check failed; unchecked: not checked yet.
 */
export type UpdateStatus = "current" | "update" | "newer" | "major" | "untagged" | "unknown" | "unchecked";

export interface ContainerUpdate {
  status: UpdateStatus;
  image?: string;
  tag?: string;
  newer: string[];
  /** Higher major versions, which usually need upgrade steps. */
  major?: string[];
  source: string | null;
  checked_at: number | null;
  error: string | null;
  /** Pinned by digest: the reference with the digest its tag points to now. */
  pin?: string;
  /** Counted as waiting: something Ops can apply to a container it can
   * update (the hub decides; missing from hubs before 0.35.1). */
  waiting?: boolean;
}

export interface UpdateSummary {
  waiting: number;
  checked_at: number | null;
  running: boolean;
  /** Seconds between scheduled checks; 0 = only on Check now; null on a standby. */
  interval: number | null;
  next_at: number | null;
  duration?: number | null;
  requests?: number | null;
  errors?: number;
  /** Images checked so far while a check runs (hub 0.46 and later). */
  progress?: { done: number; total: number } | null;
}

/** Whether the primary hub updates a container by itself. */
export type UpdatePolicy = "manual" | "auto-patch" | "auto-all";

export interface UpdateSafety {
  state: "ready" | "waiting" | "held" | "tried" | "manual";
  text: string;
  /** Fixes a vulnerability attackers are known to use. */
  urgent: boolean;
}

/** Something to read before confirming an update. */
export interface Highlight {
  tone: "critical" | "warning" | "healthy" | "muted";
  text: string;
}

export interface UpdateItem extends ContainerUpdate {
  key: string;
  node: string;
  container: string;
  service: string | null;
  icon?: string | null;
  state: string;
  /** Why Ops can't update this container now (offline, no executor, standby), or null. */
  blocked?: string | null;
  /** True when that is for good: pinned by digest, or not managed by the deploy backend. */
  cannot_update?: boolean;
  policy?: UpdatePolicy;
  /** Why the policy won't update it by itself, or null. */
  policy_note?: string | null;
  /** Whether its automatic update waits or is held, or the update is urgent, and why. */
  safety?: UpdateSafety | null;
  /** Shown with an automatic policy on a vulnerability scanner. */
  policy_warning?: string | null;
  /** Ops's own agent and hub stay manual. */
  /** Why it must stay manual (Ops itself); null when it can change. */
  policy_fixed?: string | null;
  /** The compose stack it belongs to, if any. */
  stack?: string | null;
  /** Whether that stack's containers update together (the default). */
  stack_together?: boolean;
}

export interface PreviewItem {
  key: string;
  node?: string;
  container?: string;
  ok: boolean;
  stack?: string | null;
  service?: string | null;
  pull?: string | null;
  up?: string | null;
  /** Containers sharing this one's network, recreated straight after it. */
  followers?: string[];
  error?: string | null;
  no_rollback?: boolean;
  note?: string | null;
  /** What to read first, most important first. */
  highlights?: Highlight[];
  /** One of Ops's own containers: the executor recreates it itself. */
  self_update?: boolean;
}

export interface JobStep {
  command:
    | "pull_image"
    | "redeploy_stack"
    | "rollback"
    | "health"
    | "start_container"
    | "stop_container"
    | "restart_container"
    | "self_update"
    | "stopped";
  status: "done" | "refused" | "failed";
  error?: string | null;
  output?: string;
  image_before?: string | null;
  image_after?: string | null;
  no_rollback?: boolean;
  note?: string | null;
  at: number;
}

export type JobItemStatus =
  | "waiting"
  | "running"
  | "checking"
  | "done"
  | "unchanged"
  | "unhealthy"
  | "failed"
  | "refused"
  | "interrupted"
  | "skipped"
  /** Put back on its previous image because another member of its stack failed. */
  | "rolled_back";

export interface JobItem {
  key: string;
  node: string;
  container: string;
  status: JobItemStatus;
  steps: JobStep[];
  /** Why an automatic update left it alone, or what happened to its stack. */
  note?: string | null;
  /** Why an automatic update installed it when it did. */
  why?: string;
  /** The compose stack it was updated with, as one group. */
  group?: string | null;
}

/** Container actions from a tile. */
export type ControlAction = "start" | "stop" | "restart";
export type JobKind = "update" | "rollback" | ControlAction;

export interface UpdateJob {
  id: string;
  kind: JobKind;
  /** Started by an update policy rather than by someone. */
  automatic?: boolean;
  /** One node after another, stopping at the first failure. */
  stop_on_failure?: boolean;
  /** Run by the standby while it was in control after a takeover. */
  takeover?: boolean;
  hub?: string;
  created_at: number;
  finished_at: number | null;
  status: "running" | "done" | "partial" | "failed" | "interrupted" | "skipped";
  items: JobItem[];
}

export interface Release {
  /** Lines of the notes that hint at a breaking change (a hint only). */
  breaking?: string[];
  tag: string;
  name: string;
  published_at: string | null;
  url: string | null;
  body: string;
  truncated: boolean;
}

export interface ReleaseNotes {
  source: string | null;
  repo: string | null;
  releases_url: string | null;
  current: string | null;
  current_known: boolean;
  releases: Release[];
  error: string | null;
}

export interface UpdatesResponse {
  summary: UpdateSummary;
  items: UpdateItem[];
  /** Hours (hub local time) when automatic updates may run; null for any time. */
  auto_window?: AutoWindow | null;
  /** Days a new image waits before it installs automatically (hub 0.50 and later). */
  auto_wait?: number;
}

export interface AutoWindow {
  start: number;
  end: number;
}

export interface WidgetStat {
  label: string;
  value: number | string | null;
  kind: "count" | "live" | "warn" | "bytes" | "rate" | "percent" | "ms" | "text";
}

export interface WidgetView {
  type: string | null;
  configured: boolean;
  url: string | null;
  insecure_tls: boolean;
  status: "up" | "down" | "auth" | "error" | null;
  stats?: WidgetStat[];
  version?: string | null;
  error?: string | null;
  elapsed_ms?: number | null;
  checked_at?: number;
}

export interface WidgetType {
  id: string;
  name: string;
  help: string;
  fields: { id: "api_key" | "username" | "password"; label: string; secret: boolean }[];
}

export interface Reading {
  label: string;
  value: number;
  unit: "C" | "rpm" | "%";
  max?: number;
}

export interface Disk {
  mount: string;
  device: string;
  fs_type: string;
  total: number;
  used: number;
  percent: number;
}

export interface Metrics {
  collected_at: number;
  sources: string[];
  cpu?: number | null;
  mem_percent?: number | null;
  mem_total?: number;
  mem_used?: number;
  load1?: number | null;
  temps: Reading[];
  fans: Reading[];
  disks: Disk[];
  errors?: string[];
}

/** A kind of ntfy notification the owner can turn on or off. */
export interface NotificationKind {
  id: string;
  label: string;
  on: boolean;
}

export interface Outage {
  id: number;
  node: string;
  source: "hub" | "agent";
  started_at: number;
  ended_at: number | null;
  local_network: "up" | "down" | "unknown" | null;
}

export interface NodePrefs {
  temp_max?: number;
  temp_sensor?: string;
  fan_max?: Record<string, number>;
  /** Switched off: not shown, charted or used for alerts. */
  hidden_temps?: string[];
  hidden_fans?: string[];
  /** The owner's names: "disk:<mount>", "temp:<label>", "fan:<label>". */
  names?: Record<string, string>;
}

export type MaxSource = "set" | "sensor" | "source" | "default" | "highest_seen";

export interface Alert {
  kind: "offline" | "hot" | "primary_unreachable" | "standby_offline" | "container" | "disk_full";
  severity: "critical" | "warning";
  node: string;
  /** For "container": which container, and what is wrong with it. */
  container?: string;
  problem?: "unhealthy" | "restarting";
  /** For "disk_full": the disk's name (the owner's, or its mount point); value is how full it is in %. */
  disk?: string;
  since?: number | null;
  value?: number;
  max?: number;
  error?: string | null;
}

export type Point = [number, number];

export interface ChartData {
  node: string;
  window: string;
  since: number;
  until: number;
  step: number;
  temp: { label: string; current: number; max: number; max_source: MaxSource; points: Point[] } | null;
  fans: { label: string; unit: string; current: number; max: number | null; max_source: MaxSource; points: Point[] }[];
  cpu: Point[];
  mem: Point[];
  /** Every temperature sensor and fan the node reports, on or off. */
  sensors: string[];
  all_fans: { label: string; unit: string }[];
}

export interface HostInfo {
  hostname: string;
  os: string;
  kernel: string;
  arch: string;
  uptime: number;
}

export interface DockerInfo {
  available: boolean;
  version: string;
  error?: string;
}

export interface NodeView {
  name: string;
  key: string;
  icon?: string | null;
  online: boolean;
  last_seen: number | null;
  snapshot_at: number | null;
  address: string | null;
  agent_version: string | null;
  /** The node has an executor, so containers can be changed from Ops. */
  executor?: boolean;
  /** Its agent lets the hub read container logs (its owner turned them on). */
  logs?: boolean;
  /** The wake action that names this node, so its tile can offer Wake. */
  wake?: NodeWake | null;
  host: HostInfo | null;
  docker: DockerInfo | null;
  containers: Container[];
  metrics?: Metrics | null;
  metrics_at?: number | null;
  /** Until when its alerts are paused (missing from older hubs). */
  snoozed_until?: number | null;
  /** Days until each filling disk is full, by mount (missing from older hubs). */
  disk_forecast?: Record<string, number>;
  temp?: { label: string; value: number; max: number; max_source: MaxSource } | null;
  prefs?: NodePrefs;
  outages?: { open: Outage | null; count_7d: number; recent: Outage[] };
}

/** Tile sizes; "strip" is the compact node tile (nodes only). */
export type Size = "s" | "m" | "l" | "strip";

/** How tightly tiles are packed; "auto" leaves it to the theme. */
export type Density = "auto" | "comfortable" | "compact";

export interface Group {
  id: string;
  title: string;
  collapsed?: boolean;
  /** Most tiles on one row; absent means the automatic columns. */
  columns?: number | null;
  items: string[];
}

export interface ItemOverride {
  title?: string;
  url?: string;
  size?: Size;
  icon?: string;
}

/** A tile that only opens an address. Keys look like "link:abc". */
export interface Link {
  title: string;
  url: string;
  icon?: string;
  description?: string;
}

export interface Layout {
  version: 1;
  groups: Group[];
  hidden: string[];
  overrides: Record<string, ItemOverride>;
  links?: Record<string, Link>;
}

export interface Dashboard {
  hub: HubInfo;
  generated_at: number;
  nodes: NodeView[];
  alerts?: Alert[];
  updates?: UpdateSummary;
  layout: Layout;
  theme: string;
  density?: Density;
  /** The owner's background image, if any: its version and how strongly it shows (0 to 1). */
  background?: { version: string; opacity: number } | null;
  security?: SecuritySummary;
  /** Service checks by tile key: whether each container's web address answers (only addresses that have answered
   * at least once). */
  services?: Record<string, ServiceCheck>;
}

/** The hub's nightly database copies. */
export interface BackupStatus {
  keep: number;
  hour: number;
  error: string | null;
  backups: { name: string; size: number; created_at: number }[];
}

export interface ServiceCheck {
  ok: boolean;
  /** HTTP status of the last check; 0 when nothing answered. */
  status: number;
  ms: number;
  error: string | null;
  checked_at: number;
  down_since: number | null;
}

export interface Theme {
  id: string;
  label: string;
  builtin: boolean;
  base?: "light" | "dark";
  swatches: string[];
  tokens?: Record<string, string>;
}

export type Severity = "critical" | "high" | "medium" | "low";

export interface Finding {
  id: string;
  rule: string;
  severity: Severity;
  title: string;
  detail: string;
  /** Docker documentation on how to fix it. */
  fix: string | null;
  node: string;
  /** Empty for findings about the node itself. */
  container: string;
  key: string;
  accepted: boolean;
  accepted_at: number | null;
  /** Why it was accepted, if a reason was given. */
  accepted_reason?: string | null;
  /** When the acceptance runs out; null or absent: until it is undone. */
  accepted_until?: number | null;
  first_seen: number | null;
  node_online: boolean;
  /** Image vulnerability findings only: the worst ones, and how many in all. */
  cves?: Vulnerability[];
  cve_total?: number;
  /** Image vulnerability findings only: critical and high per package, most first. */
  packages?: PackageSummary[];
  /** True when the packages were summed up from the listed vulnerabilities only. */
  packages_partial?: boolean;
}

/** One package's (or group of packages found together) share of an image's
 * critical and high vulnerabilities. */
export interface PackageSummary {
  name: string;
  installed: string;
  /** The version that fixes them all, or "" when none has a fix. */
  fixed: string;
  critical: number;
  high: number;
  fixable: number;
}

export interface Vulnerability {
  id: string;
  severity: "critical" | "high" | "medium" | "low" | "unknown";
  package: string;
  installed: string;
  fixed: string;
  title: string;
  url: string;
}

export interface ScannerStatus {
  workers: {
    name: string;
    last_seen: number | null;
    version?: string;
    scanner?: string;
    scanner_version?: string;
    db_updated_at?: string;
  }[];
  images: number;
  scanned: number;
  failed: number;
  due: number;
  window: [number, number] | null;
  /** Whether the hub hands the worker port scans of the nodes. */
  port_scan?: boolean;
  port_scans?: PortScanStatus[];
}

export interface HostReportStatus {
  node: string;
  collected_at: number | null;
  /** "executor" (read as root) or "agent" (an agent running on the host). */
  source: string;
  problems: string[];
  /** Drives whose SMART health was read (executor only), and those that gave none. */
  disks?: number;
  disks_unreadable?: string[];
}

export interface TailscaleStatus {
  checked_at: number | null;
  ok: boolean | null;
  error: string | null;
  devices: number;
}

export interface PortScanStatus {
  node: string;
  address: string;
  scanned_at: number | null;
  ok: boolean;
  error: string | null;
  open: number;
  filtered: number;
}

export interface SecuritySummary {
  open: number;
  accepted: number;
  by_severity: Record<Severity, number>;
  /** Open findings of medium severity or worse: what the Alerts badge counts. */
  alerting: number;
  /** On the dashboard: the worst open findings, for the Security widget. */
  top?: Pick<Finding, "id" | "severity" | "title" | "node" | "container">[];
}

export type PowerAction = "shutdown" | "reboot";

export interface NodeWake {
  action: string;
  name: string;
  /** A sender's executor is online, so the wake-up packet can be sent now. */
  available: boolean;
  why_not: string | null;
}
export type ActionKind = "wake" | PowerAction;

export interface ActionRun {
  /** The action's id; null for a shutdown or reboot sent from a node's tile. */
  action: string | null;
  name: string;
  kind?: ActionKind;
  at: number;
  by: string;
  node: string | null;
  status: "done" | "failed" | "refused";
  error: string | null;
  /** The executor's note, such as "rebooting in 5 seconds". */
  note?: string | null;
}

export interface OpsAction {
  id: string;
  name: string;
  kind: ActionKind;
  icon: string | null;
  /** wake: the machine to wake. */
  mac?: string;
  broadcast?: string;
  /** wake: nodes whose executor may send it, tried in this order. */
  senders?: string[];
  /** shutdown and reboot: the node. wake: the node it wakes, if any. */
  node?: string | null;
  available: boolean;
  why_not: string | null;
  last_run: ActionRun | null;
}

export interface ActionsResponse {
  actions: OpsAction[];
  runs: ActionRun[];
  writable: boolean;
}

export interface ActionInput {
  id?: string;
  name: string;
  kind: ActionKind;
  mac?: string;
  broadcast?: string;
  senders?: string[];
  node?: string;
}

export type TokenScope = "read" | "actions" | "updates";

export interface DeviceToken {
  id: string;
  name: string;
  scopes: TokenScope[];
  created_at: number;
  /** The token's last four characters, to tell them apart. */
  hint: string | null;
  last_used_at: number | null;
}

export interface NewDeviceToken extends DeviceToken {
  /** Shown once; the hub keeps only its hash. */
  token: string;
}

/** An icon uploaded to the hub. */
export interface UploadedIcon {
  ref: string;
  name: string;
  mime: string;
  bytes: number;
  added_at?: number;
}

/** Open findings on one day (the hub's latest check that day). */
export interface FindingsDay {
  day: string;
  open: number;
  alerting: number;
}

/** How a finding is accepted: an optional reason, and for how long. */
export interface AcceptOptions {
  reason?: string;
  days?: number | null;
}

/** One event on the "what changed" timeline. */
export interface TimelineEvent {
  at: number;
  kind: "offline" | "online" | "job" | "action" | "findings";
  tone: "healthy" | "warning" | "critical" | "info";
  title: string;
  detail: string;
  node: string | null;
  job?: string;
}

/** An image no container uses, in the image cleanup report. */
export interface UnusedImage {
  id: string;
  tags: string[];
  created: number;
  size: number;
  /** What removing it alone frees: its size less the layers it shares. */
  unique_size: number;
  shared_known: boolean;
  /** "dangling" has no tag (left behind by an update); "unused" is tagged. */
  kind?: "unused" | "dangling";
  /** Rollback copies: the container Ops keeps it for. */
  container?: string;
}

export interface NodeImages {
  node: string;
  online: boolean;
  connected: boolean;
  /** The agent can read images (0.43 and later). */
  supported: boolean;
  read_at: number | null;
  error: string | null;
  total?: number;
  in_use?: number;
  dangling?: number;
  unused?: UnusedImage[];
  rollback?: UnusedImage[];
  reclaim_min?: number;
  reclaim_max?: number;
  sizes_exact?: boolean;
}

export interface ImageReport {
  nodes: NodeImages[];
  refreshed_at: number | null;
}

export interface LogLine {
  /** "stdout", "stderr", or "" for a container with a terminal. */
  stream: string;
  time?: string;
  text: string;
}

export interface LogTail {
  node: string;
  container: string;
  lines: LogLine[];
  truncated: boolean;
  read_at: number;
}
