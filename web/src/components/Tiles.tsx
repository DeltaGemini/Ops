// SPDX-License-Identifier: AGPL-3.0-or-later
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { ago, bytes, clock, duration, number } from "../format";
import { containerHealth, type Health, type Item } from "../layout";
import { diskName, sensorName } from "../names";
import { findingPlace } from "../security";
import type {
  ActionRun,
  Container,
  ContainerStats,
  ContainerUpdate,
  Link,
  NodeView,
  SecuritySummary,
  Size,
  UpdateSummary,
  WidgetStat,
  WidgetView,
} from "../types";
import { AppIcon } from "./AppIcon";
import { ContainerControls, ControlNote } from "./ContainerControls";
import { NodePower, PowerNote } from "./NodePower";
import { ShieldIcon, UpdatesIcon } from "./Icons";
import { NodeChart } from "./NodeChart";
import { useNarrow } from "../narrow";

/** What the Updates widget shows; provided by the dashboard. */
export const UpdatesData = createContext<{
  summary: UpdateSummary | null;
  waiting: { node: NodeView; container: Container }[];
}>({ summary: null, waiting: [] });

/** What the Security widget shows; provided by the dashboard. */
export const SecurityData = createContext<SecuritySummary | null>(null);

function SecurityBody({ title, size, editing }: { title: string; size: Size; editing: boolean }) {
  const s = useContext(SecurityData);
  const top = (s?.top ?? []).slice(0, size === "s" ? 3 : size === "m" ? 6 : 12);
  const serious = (s?.by_severity.critical ?? 0) + (s?.by_severity.high ?? 0);
  const alerting = s?.alerting ?? 0;
  return (
    <>
      <div className="tile-row">
        <span className="app-icon updates-icon" aria-hidden="true">
          <ShieldIcon />
        </span>
        <div className="tile-text">
          <p className="tile-title">{title}</p>
          <p className="tile-sub">{s ? `${s.open} open · ${s.accepted} accepted` : "No findings yet"}</p>
        </div>
        <span className="status" data-health={serious ? "critical" : alerting ? "warning" : "healthy"}>
          {alerting ? `${alerting} to review` : "Nothing to review"}
        </span>
      </div>
      {s && s.open > 0 && (
        <div className="severity-bar" role="img" aria-label="Open findings by severity">
          {(["critical", "high", "medium", "low"] as const).map((k) =>
            s.by_severity[k] ? (
              <span
                key={k}
                data-severity={k}
                style={{ flexGrow: s.by_severity[k] / s.open }}
                title={`${k}: ${s.by_severity[k]}`}
              >
                {s.by_severity[k]}
              </span>
            ) : null,
          )}
        </div>
      )}
      {top.length > 0 && (
        <ul className="updates-list">
          {top.map((f) => (
            <li key={f.id}>
              <span className="updates-name">{f.title}</span>
              <span className="updates-detail">{findingPlace(f, " · ")}</span>
            </li>
          ))}
        </ul>
      )}
      {!editing && (
        <a className="link-button updates-open" href="#/alerts">
          Open Alerts
        </a>
      )}
    </>
  );
}

/** Short text for an update: what is waiting, or null when nothing is. */
export function updateText(u: ContainerUpdate | null | undefined): string | null {
  if (!u) return null;
  if (u.status === "update") return u.newer.length ? `new image; ${u.newer[0]} also out` : "new image for this tag";
  if (u.status === "newer") return `${u.newer[0]} available`;
  if (u.status === "untagged") return "pulled, not recreated";
  if (u.status === "major") return `${u.major?.[0] ?? "a new major version"} available`;
  return null;
}

/** The badge on a tile: "Update" for what's waiting, "New tag" for a newer
 * tag (changed in the deploy backend), "Major" for a major version that
 * needs a decision. */
export function updateBadge(u: ContainerUpdate | null | undefined): string | null {
  if (!u) return null;
  if (u.status === "major") return "Major";
  if (u.status === "newer") return "New tag";
  return updateText(u) ? "Update" : null;
}

const HEALTH_LABEL: Record<Health, string> = {
  healthy: "Running",
  warning: "Starting",
  critical: "Unhealthy",
  stopped: "Stopped",
  offline: "Offline",
};

/** Docker's status without the health check part, which the chip shows. */
export function shortStatus(status: string): string {
  return status.replace(/\s*\((healthy|unhealthy|health: starting)\)/i, "").trim();
}

function stateLabel(c: Container, health: Health): string {
  if (health === "healthy" && c.status.toLowerCase().includes("(healthy)")) return "Healthy";
  if (health === "warning" && c.state !== "running") return c.state.charAt(0).toUpperCase() + c.state.slice(1);
  if (health === "stopped" && c.state && c.state !== "exited")
    return c.state.charAt(0).toUpperCase() + c.state.slice(1);
  return HEALTH_LABEL[health];
}

interface TileProps {
  item: Item;
  /** Container tiles of this node leave out the node's name. */
  homeNode?: string;
  title: string;
  size: Size;
  url: string | null;
  icon?: string | null;
  hidden: boolean;
  editing: boolean;
  tools?: ReactNode;
  className?: string;
  writable?: boolean;
}

export function Tile({
  item,
  homeNode,
  title,
  size,
  url,
  icon,
  hidden,
  editing,
  tools,
  className = "",
  writable = false,
}: TileProps) {
  const stale = (item.kind === "node" || item.kind === "container") && !item.node.online;
  const classes = [
    "tile",
    `size-${size}`,
    `tile-${item.kind}`,
    item.kind === "link" && "link-tile",
    stale && "stale",
    hidden && "is-hidden",
    editing && "is-editing",
    className,
  ]
    .filter(Boolean)
    .join(" ");
  const body =
    item.kind === "node" ? (
      <NodeBody node={item.node} title={title} icon={icon} size={size} writable={writable} editing={editing} />
    ) : item.kind === "container" ? (
      <ContainerBody
        node={item.node}
        c={item.container}
        title={title}
        icon={icon}
        size={size}
        showNode={item.node.name !== homeNode}
      />
    ) : item.kind === "updates" ? (
      <UpdatesBody title={title} size={size} editing={editing} />
    ) : item.kind === "security" ? (
      <SecurityBody title={title} size={size} editing={editing} />
    ) : (
      <LinkBody link={item.link} title={title} icon={icon} />
    );
  // The link covers the whole tile (a "stretched" link), so buttons on the
  // tile stay real buttons rather than sitting inside a link. It opens in the
  // same tab; middle-click or Ctrl-click opens a new one, as for any link.
  return (
    <div className={`${classes}${url && !editing ? " has-link" : ""}`}>
      {url && !editing && <a className="tile-cover" href={url} rel="noreferrer" aria-label={`Open ${title}`} />}
      {tools && <div className="tile-row">{tools}</div>}
      {body}
    </div>
  );
}

function hostOf(url: string): string {
  try {
    const u = new URL(url);
    return u.host + (u.pathname !== "/" ? u.pathname : "");
  } catch {
    return url;
  }
}

function LinkBody({ link, title, icon }: { link: Link; title: string; icon?: string | null }) {
  return (
    <div className="tile-row">
      <AppIcon icon={icon} label={title} />
      <div className="tile-text">
        <p className="tile-title" title={title}>
          {title}
        </p>
        <p className="tile-sub" title={link.url}>
          {link.description || hostOf(link.url)}
        </p>
      </div>
    </div>
  );
}

function UpdatesBody({ title, size, editing }: { title: string; size: Size; editing: boolean }) {
  const { summary, waiting } = useContext(UpdatesData);
  const shown = waiting.slice(0, size === "s" ? 3 : size === "m" ? 6 : 12);
  return (
    <>
      <div className="tile-row">
        <span className="app-icon updates-icon" aria-hidden="true">
          <UpdatesIcon />
        </span>
        <div className="tile-text">
          <p className="tile-title">{title}</p>
          <p className="tile-sub">
            {summary?.running
              ? "Checking now…"
              : summary?.checked_at
                ? `Checked ${ago(summary.checked_at)}`
                : "Not checked yet"}
          </p>
        </div>
        <span className="status" data-health={waiting.length ? "warning" : "healthy"}>
          {waiting.length ? `${waiting.length} waiting` : "Up to date"}
        </span>
      </div>
      {shown.length > 0 && (
        <ul className="updates-list">
          {shown.map(({ node, container }) => (
            <li key={container.key}>
              <span className="updates-name">{container.service?.name ?? container.name}</span>
              <span className="updates-detail">
                {updateText(container.update)} · {node.name}
              </span>
            </li>
          ))}
        </ul>
      )}
      {!editing && (
        <a className="link-button updates-open" href="#/updates">
          {waiting.length > shown.length ? `All ${waiting.length} updates` : "Open Updates"}
        </a>
      )}
    </>
  );
}

/** Disks that will be full within this many days show it on the tile. */
const FORECAST_SHOWN_DAYS = 60;

function diskTitle(d: { used: number; total: number }, days: number | undefined): string {
  const base = `${bytes(d.used)} of ${bytes(d.total)}`;
  return days == null ? base : `${base}\nAt the last two weeks' rate, full in about ${Math.round(days)} days`;
}

function ContainerBody({
  node,
  c,
  title,
  icon,
  size,
  showNode = true,
}: {
  node: NodeView;
  c: Container;
  title: string;
  icon?: string | null;
  size: Size;
  showNode?: boolean;
}) {
  const health = containerHealth(c, node.online);
  const update = updateText(c.update);
  const ports = c.ports.filter((p) => p.public).map((p) => `${p.public}${p.type === "udp" ? "/udp" : ""}`);
  const state = stateLabel(c, health);
  // Compact tiles hide the status line; its text stays in the name's tooltip.
  const detail = [node.online && c.status ? shortStatus(c.status) : null, ports.length ? `Ports ${ports.join(", ")}` : null]
    .filter(Boolean)
    .join(" · ");
  return (
    <>
      <div className="tile-row">
        <AppIcon icon={icon} label={title} category={c.service?.category} />
        <div className="tile-text">
          <p className="tile-title" title={detail ? `${title}\n${detail}` : title}>
            {title}
          </p>
          <p className="tile-sub" title={c.image}>
            {showNode && <span className="node-tag">{node.name}</span>}
            {title !== c.name && <span className="tile-sub-text">{c.name}</span>}
          </p>
        </div>
        <ContainerControls node={node} container={c} title={title} health={health} label={state} />
      </div>
      <ControlNote container={c} />
      <dl className="tile-meta">
        {!node.online && (
          <div>
            <dt>Last seen</dt>
            <dd>{ago(node.last_seen)}</dd>
          </div>
        )}
        {node.online && c.status && (
          <div className="tile-meta-status">
            <dt className="visually-hidden">Status</dt>
            <dd>{shortStatus(c.status)}</dd>
          </div>
        )}
        {ports.length > 0 && (
          <div className="tile-meta-ports">
            <dt>Ports</dt>
            <dd>{ports.slice(0, 4).join(", ")}</dd>
          </div>
        )}
        {update && (
          <div className="tile-update">
            <dt>
              <span className="update-badge" data-kind={c.update?.status === "major" ? "major" : undefined}>
                {updateBadge(c.update)}
              </span>
            </dt>
            <dd>{update}</dd>
          </div>
        )}
      </dl>
      {node.online &&
        c.state === "running" &&
        (c.widget &&
        (["down", "auth", "error"].includes(c.widget.status ?? "") || (c.widget.stats ?? []).length > 0) ? (
          <WidgetBody w={c.widget} max={size === "s" ? 4 : 6} />
        ) : c.stats ? (
          <ResourceStats s={c.stats} />
        ) : c.widget ? (
          <WidgetBody w={c.widget} max={size === "s" ? 4 : 6} />
        ) : null)}
    </>
  );
}

/** Bytes without a decimal from 10 up ("28 KB", "4.2 MB"), to fit a stat box. */
function compactBytes(n: number): string {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let v = n;
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000;
    i++;
  }
  return `${v >= 10 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}

/** CPU, memory and network for a container without service stats. */
function ResourceStats({ s }: { s: ContainerStats }) {
  const rate = (v: number | null | undefined) => (v == null ? "–" : `${compactBytes(v)}/s`);
  const items = [
    {
      label: "CPU",
      value: s.cpu == null ? "–" : `${s.cpu < 10 ? s.cpu.toFixed(1) : Math.round(s.cpu)} %`,
      title: "Percent of one core",
    },
    {
      label: "MEM",
      value: compactBytes(s.mem_used),
      title: s.mem_limit ? `${bytes(s.mem_used)} of ${bytes(s.mem_limit)}` : undefined,
    },
    { label: "RX", value: rate(s.rx_rate), title: "Received" },
    { label: "TX", value: rate(s.tx_rate), title: "Sent" },
  ];
  return (
    <dl className="widget-stats resource-stats">
      {items.map((i) => (
        <div key={i.label} title={i.title}>
          <dt>{i.label}</dt>
          <dd>{i.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function statValue(s: WidgetStat): string {
  if (s.value == null) return "–";
  switch (s.kind) {
    case "bytes":
      return bytes(Number(s.value));
    case "rate":
      return `${bytes(Number(s.value))}/s`;
    case "percent":
      return `${s.value} %`;
    case "ms":
      return `${s.value} ms`;
    default:
      return number(s.value);
  }
}

function WidgetBody({ w, max }: { w: WidgetView; max: number }) {
  if (w.status === "down") {
    return (
      <p className="widget-note widget-problem" data-tone="critical" title={w.error ?? undefined}>
        Not responding
        {w.error && <span className="widget-problem-detail"> ({w.error})</span>}
      </p>
    );
  }
  if (w.status === "auth") {
    return (
      <p className="widget-note widget-problem" data-tone="warning" title="Update them in the tile's settings">
        Credentials refused
        <span className="widget-problem-detail">. Update them in the tile's settings.</span>
      </p>
    );
  }
  if (w.status === "error") {
    return (
      <p className="widget-note widget-problem" data-tone="warning" title={w.error ?? undefined}>
        {w.error ?? "Unexpected response"}
      </p>
    );
  }
  const stats = w.stats ?? [];
  if (stats.length === 0) {
    if (w.type && !w.configured) {
      return <p className="widget-note">Add an API key in Edit layout for more.</p>;
    }
    return null;
  }
  return (
    <dl className="widget-stats">
      {stats.slice(0, max).map((s) => (
        <div key={s.label} data-kind={s.kind}>
          <dt>{s.label}</dt>
          <dd>{statValue(s)}</dd>
        </div>
      ))}
    </dl>
  );
}

/** A horizontal usage bar. The fill is set through a CSS variable so no
 * inline style attribute is needed (the page's CSP forbids them). */
/** The compact node tile: name, uptime and three stat cells (CPU, RAM,
 * temperature), for a band of nodes across the top of a dashboard. */
function NodeStrip({ node, title, icon }: { node: NodeView; title: string; icon?: string | null }) {
  const m = node.metrics;
  const host = node.host;
  const cells: { key: string; value: string; label: string; fill: number; title: string }[] = [];
  if (m?.cpu != null)
    cells.push({ key: "cpu", value: `${Math.round(m.cpu)} %`, label: "CPU", fill: m.cpu, title: "CPU use" });
  if (m?.mem_percent != null)
    cells.push({
      key: "ram",
      value: `${Math.round(m.mem_percent)} %`,
      label: "RAM",
      fill: m.mem_percent,
      title: `${bytes(m.mem_used)} of ${bytes(m.mem_total)}`,
    });
  if (node.temp)
    cells.push({
      key: "temp",
      value: `${Math.round(node.temp.value)} °C`,
      label: "Temp",
      fill: (node.temp.value / node.temp.max) * 100,
      title: `${sensorName("temp", node.temp.label, node.prefs)}, scale to ${Math.round(node.temp.max)} °C`,
    });
  return (
    <div className="node-strip">
      <div className="node-strip-head">
        <AppIcon icon={icon} label={title} small />
        <span className="node-strip-name">{title}</span>
        <span className="node-strip-up muted">
          {node.online
            ? host && host.uptime > 0
              ? `up ${duration(host.uptime)}`
              : "online"
            : `offline · ${ago(node.last_seen)}`}
        </span>
      </div>
      {cells.length > 0 && (
        <div className="node-strip-cells">
          {cells.map((c) => (
            <div key={c.key} className="node-strip-cell" title={c.title}>
              <span className="node-strip-value">{c.value}</span>
              <span className="node-strip-label">{c.label}</span>
              <Bar value={c.fill} label={`${c.label}, ${title}`} />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function Bar({ value, label }: { value: number; label: string }) {
  const level = value >= 90 ? "critical" : value >= 75 ? "warning" : "healthy";
  return (
    <span
      className="bar"
      data-level={level}
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(value)}
      ref={(el) => el?.style.setProperty("--fill", `${Math.min(Math.max(value, 0), 100)}%`)}
    />
  );
}

function NodeBody({
  node,
  title,
  icon,
  size,
  writable,
  editing,
}: {
  node: NodeView;
  title: string;
  icon?: string | null;
  size: Size;
  writable: boolean;
  editing: boolean;
}) {
  const [powerRun, setPowerRun] = useState<ActionRun | null>(null);
  const clearPowerRun = useCallback(() => setPowerRun(null), []);
  // A snooze shows straight away; the next dashboard refresh confirms it.
  const [snoozeSet, setSnoozeSet] = useState<number | null | undefined>(undefined);
  useEffect(() => setSnoozeSet(undefined), [node.snoozed_until]);
  const snoozedUntil = snoozeSet === undefined ? (node.snoozed_until ?? null) : snoozeSet;
  if (size === "strip") return <NodeStrip node={node} title={title} icon={icon} />;
  const running = node.containers.filter((c) => c.state === "running").length;
  const host = node.host;
  const m = node.metrics;
  const outages = node.outages;
  const last = outages?.recent.find((o) => o.source === "hub");
  const disks = m?.disks ?? [];
  return (
    <>
      <div className="tile-row">
        <AppIcon icon={icon} label={title} />
        <div className="tile-text">
          <p className="tile-title">{title}</p>
          <p className="tile-sub">{host?.os || "Node"}</p>
        </div>
        <NodePower
          node={node}
          title={title}
          summary={
            node.online
              ? host && host.uptime > 0
                ? `Up ${duration(host.uptime)}`
                : undefined
              : `Last seen ${ago(node.last_seen)}`
          }
          controls={writable && !editing}
          onSent={setPowerRun}
          snoozedUntil={snoozedUntil}
          onSnoozed={setSnoozeSet}
        />
      </div>
      <PowerNote run={powerRun} onDone={clearPowerRun} />
      <dl className="tile-meta">
        {!node.online && (
          <div>
            <dt>Last seen</dt>
            <dd>{ago(node.last_seen)}</dd>
          </div>
        )}
        {snoozedUntil && (
          <div title={`Alerts for this node are paused until ${clock(snoozedUntil)}`}>
            <dt>Alerts</dt>
            <dd>snoozed, {duration(Math.max(0, snoozedUntil - Date.now() / 1000))} left</dd>
          </div>
        )}
        {host?.arch && (
          <div>
            <dt>Arch</dt>
            <dd>{host.arch}</dd>
          </div>
        )}
        {node.online && host && host.uptime > 0 && (
          <div>
            <dt>Up</dt>
            <dd>{duration(host.uptime)}</dd>
          </div>
        )}
        {node.docker?.available ? (
          <div>
            <dt>Containers</dt>
            <dd>
              {running}/{node.containers.length} running
            </dd>
          </div>
        ) : node.docker?.error ? (
          <div>
            <dt>Docker</dt>
            <dd>unreachable</dd>
          </div>
        ) : (
          <div>
            <dt>Docker</dt>
            <dd>not monitored</dd>
          </div>
        )}
      </dl>
      {m && (
        <div className="usage">
          {m.cpu != null && (
            <div className="usage-row">
              <span>CPU</span>
              <Bar value={m.cpu} label="CPU use" />
              <span className="usage-value">{Math.round(m.cpu)} %</span>
            </div>
          )}
          {m.mem_percent != null && (
            <div className="usage-row">
              <span>RAM</span>
              <Bar value={m.mem_percent} label="Memory use" />
              <span className="usage-value" title={`${bytes(m.mem_used)} of ${bytes(m.mem_total)}`}>
                {Math.round(m.mem_percent)} %
              </span>
            </div>
          )}
          {node.temp && (
            <div className="usage-row">
              <span>Temp</span>
              <Bar
                value={(node.temp.value / node.temp.max) * 100}
                label={`Temperature, ${sensorName("temp", node.temp.label, node.prefs)}`}
              />
              <span className="usage-value">{Math.round(node.temp.value)} °C</span>
            </div>
          )}
          {disks.slice(0, size === "l" ? 12 : 4).map((d) => (
            <div className="usage-row" key={d.mount}>
              <span className="usage-name" title={`${d.mount} · ${d.device} (${d.fs_type})`}>
                {diskName(d, node.prefs)}
              </span>
              <Bar value={d.percent} label={`Disk ${diskName(d, node.prefs)}`} />
              <span className="usage-value" title={diskTitle(d, node.disk_forecast?.[d.mount])}>
                {bytes(d.total - d.used)} free
                {(node.disk_forecast?.[d.mount] ?? Infinity) <= FORECAST_SHOWN_DAYS && (
                  <span className="disk-forecast"> · full in {Math.max(1, Math.round(node.disk_forecast![d.mount]))} d</span>
                )}
              </span>
            </div>
          ))}
          {m.sources.length === 0 && m.errors && m.errors.length > 0 && (
            <p className="widget-note" data-tone="warning" title={m.errors.join("\n")}>
              No metrics source answered.
            </p>
          )}
        </div>
      )}
      {outages && (outages.count_7d > 0 || outages.open) && (
        <p className="outage-line">
          {outages.open
            ? `Offline since ${ago(outages.open.started_at)}`
            : `${outages.count_7d} outage${outages.count_7d === 1 ? "" : "s"} in 7 days`}
          {!outages.open &&
            last &&
            last.ended_at &&
            ` · last ${ago(last.ended_at)}, ${duration(last.ended_at - last.started_at)}`}
        </p>
      )}
      {size !== "s" && !editing && m && <ChartSlot node={node} writable={writable} />}
    </>
  );
}

/** The node's history chart. On a phone it waits behind a button, so the
 * dashboard stays short and the history isn't fetched until wanted. */
function ChartSlot({ node, writable }: { node: NodeView; writable: boolean }) {
  const narrow = useNarrow();
  const [open, setOpen] = useState(false);
  if (!narrow) return <NodeChart node={node} writable={writable} />;
  return (
    <>
      <button className="button chart-toggle" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        {open ? "Hide chart" : "Show chart"}
      </button>
      {open && <NodeChart node={node} writable={writable} />}
    </>
  );
}
