// SPDX-License-Identifier: AGPL-3.0-or-later
import type { ReactNode } from "react";
import { ago, duration } from "../format";
import { containerHealth, type Health, type Item } from "../layout";
import type { Container, NodeView, Size } from "../types";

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

function initial(text: string): string {
  return (text.match(/[A-Za-z0-9]/)?.[0] ?? "?").toUpperCase();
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
  hidden: boolean;
  editing: boolean;
  tools?: ReactNode;
  className?: string;
}

export function Tile({ item, title, size, url, hidden, editing, tools, className = "" }: TileProps) {
  const stale = !item.node.online;
  const classes = ["tile", `size-${size}`, stale && "stale", hidden && "is-hidden", className].filter(Boolean).join(" ");
  const body = item.kind === "node" ? <NodeBody node={item.node} title={title} /> : <ContainerBody node={item.node} c={item.container} title={title} />;
  const content = (
    <>
      {tools && <div className="tile-row">{tools}</div>}
      {body}
    </>
  );
  if (url && !editing) {
    return (
      <a className={classes} href={url} target="_blank" rel="noopener noreferrer">
        {content}
      </a>
    );
  }
  return <div className={classes}>{content}</div>;
}

function ContainerBody({ node, c, title }: { node: NodeView; c: Container; title: string }) {
  const health = containerHealth(c, node.online);
  const ports = c.ports.filter((p) => p.public).map((p) => `${p.public}${p.type === "udp" ? "/udp" : ""}`);
  const sub = title === c.name ? node.name : `${c.name} · ${node.name}`;
  return (
    <>
      <div className="tile-row">
        <span className="avatar" data-category={c.service?.category ?? "other"} aria-hidden="true">
          {initial(title)}
        </span>
        <div className="tile-text">
          <p className="tile-title" title={title}>
            {title}
          </p>
          <p className="tile-sub" title={c.image}>
            {sub}
          </p>
        </div>
        <StatusBadge health={health} label={stateLabel(c, health)} />
      </div>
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
      </dl>
    </>
  );
}

function NodeBody({ node, title }: { node: NodeView; title: string }) {
  const running = node.containers.filter((c) => c.state === "running").length;
  const host = node.host;
  return (
    <>
      <div className="tile-row">
        <span className="avatar" aria-hidden="true">
          {initial(title)}
        </span>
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
    </>
  );
}
