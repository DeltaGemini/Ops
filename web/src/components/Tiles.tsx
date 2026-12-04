// SPDX-License-Identifier: AGPL-3.0-or-later
import { createContext, useContext, type ReactNode } from "react";
import { ago, bytes, duration, number } from "../format";
import { containerHealth, type Health, type Item } from "../layout";
import { findingPlace } from "../security";
import type {
  Container,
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
import { ShieldIcon, UpdatesIcon } from "./Icons";
import { NodeChart } from "./NodeChart";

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
          <p className="tile-sub">
            {s ? `${s.open} open · ${s.accepted} accepted` : "No findings yet"}
          </p>
        </div>
        <span className="status" data-health={serious ? "critical" : alerting ? "warning" : "healthy"}>
          {alerting ? `${alerting} to review` : "Nothing to review"}
        </span>
      </div>
      {s && s.open > 0 && (
        <div className="severity-bar" role="img" aria-label="Open findings by severity">
          {(["critical", "high", "medium", "low"] as const).map((k) =>
            s.by_severity[k] ? (
              <span key={k} data-severity={k} style={{ flexGrow: s.by_severity[k] / s.open }} title={`${k}: ${s.by_severity[k]}`}>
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
              <span className="updates-detail">
                {findingPlace(f, " · ")}
              </span>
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

/** The badge on a tile: "Update" for what's waiting, "Major" for a major
 * version that needs a decision. */
export function updateBadge(u: ContainerUpdate | null | undefined): string | null {
  if (!u) return null;
  if (u.status === "major") return "Major";
  return updateText(u) ? "Update" : null;
}

const HEALTH_LABEL: Record<Health, string> = {
  healthy: "Running",
  warning: "Starting",
  critical: "Unhealthy",
  stopped: "Stopped",
  offline: "Offline",
};

export function StatusBadge({ health, label }: { health: Health; label?: string }) {
  return (
    <span className="status" data-health={health}>
      {label ?? HEALTH_LABEL[health]}
    </span>
  );
}

function stateLabel(c: Container, health: Health): string {
  if (health === "warning" && c.state !== "running") return c.state.charAt(0).toUpperCase() + c.state.slice(1);
  if (health === "stopped" && c.state && c.state !== "exited") return c.state.charAt(0).toUpperCase() + c.state.slice(1);
  return HEALTH_LABEL[health];
}

interface TileProps {
  item: Item;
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

export function Tile({ item, title, size, url, icon, hidden, editing, tools, className = "", writable = false }: TileProps) {
  const stale = (item.kind === "node" || item.kind === "container") && !item.node.online;
  const classes = ["tile", `size-${size}`, item.kind === "link" && "link-tile", stale && "stale", hidden && "is-hidden", className]
    .filter(Boolean)
    .join(" ");
  const body =
    item.kind === "node" ? (
      <NodeBody node={item.node} title={title} icon={icon} size={size} writable={writable} editing={editing} />
    ) : item.kind === "container" ? (
      <ContainerBody node={item.node} c={item.container} title={title} icon={icon} size={size} />
    ) : item.kind === "updates" ? (
      <UpdatesBody title={title} size={size} editing={editing} />
    ) : item.kind === "security" ? (
      <SecurityBody title={title} size={size} editing={editing} />
    ) : (
      <LinkBody link={item.link} title={title} icon={icon} />
    );
  // The link covers the whole tile (a "stretched" link), so buttons on the
  // tile stay real buttons rather than sitting inside a link.
  return (
    <div className={`${classes}${url && !editing ? " has-link" : ""}`}>
      {url && !editing && (
        <a className="tile-link" href={url} target="_blank" rel="noopener noreferrer" aria-label={`Open ${title}`} />
      )}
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

function ContainerBody({
  node,
  c,
  title,
  icon,
  size,
}: {
  node: NodeView;
  c: Container;
  title: string;
  icon?: string | null;
  size: Size;
}) {
  const health = containerHealth(c, node.online);
  const update = updateText(c.update);
  const ports = c.ports.filter((p) => p.public).map((p) => `${p.public}${p.type === "udp" ? "/udp" : ""}`);
  const sub = title === c.name ? node.name : `${c.name} · ${node.name}`;
  return (
    <>
      <div className="tile-row">
        <AppIcon icon={icon} label={title} category={c.service?.category} />
        <div className="tile-text">
          <p className="tile-title" title={title}>
            {title}
          </p>
          <p className="tile-sub" title={c.image}>
            {sub}
          </p>
        </div>
        <StatusBadge health={health} label={stateLabel(c, health)} />
        <ContainerControls node={node} container={c} title={title} />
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
          <div>
            <dt className="visually-hidden">Status</dt>
            <dd>{c.status}</dd>
          </div>
        )}
        {ports.length > 0 && (
          <div>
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
      {c.widget && node.online && c.state === "running" && <WidgetBody w={c.widget} max={size === "s" ? 4 : 6} />}
    </>
  );
}

function statValue(s: WidgetStat): string {
  if (s.value == null) return "–";
  switch (s.kind) {
    case "bytes":
      return bytes(Number(s.value));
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
    return <p className="widget-note" data-tone="critical">Not responding{w.error ? ` (${w.error})` : ""}</p>;
  }
  if (w.status === "auth") {
    return <p className="widget-note" data-tone="warning">Credentials refused. Update them in Edit layout.</p>;
  }
  if (w.status === "error") {
    return <p className="widget-note" data-tone="warning">{w.error ?? "Unexpected response"}</p>;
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
        <StatusBadge health={node.online ? "healthy" : "offline"} label={node.online ? "Online" : "Offline"} />
      </div>
      <dl className="tile-meta">
        {!node.online && (
          <div>
            <dt>Last seen</dt>
            <dd>{ago(node.last_seen)}</dd>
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
              <Bar value={(node.temp.value / node.temp.max) * 100} label={`Temperature, ${node.temp.label}`} />
              <span className="usage-value">{Math.round(node.temp.value)} °C</span>
            </div>
          )}
          {disks.slice(0, size === "l" ? 12 : 4).map((d) => (
            <div className="usage-row" key={d.mount}>
              <span title={`${d.device} (${d.fs_type})`}>{d.mount}</span>
              <Bar value={d.percent} label={`Disk ${d.mount}`} />
              <span className="usage-value" title={`${bytes(d.used)} of ${bytes(d.total)}`}>
                {bytes(d.total - d.used)} free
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
          {!outages.open && last && last.ended_at && ` · last ${ago(last.ended_at)}, ${duration(last.ended_at - last.started_at)}`}
        </p>
      )}
      {size !== "s" && !editing && m && <NodeChart node={node} writable={writable} />}
    </>
  );
}
