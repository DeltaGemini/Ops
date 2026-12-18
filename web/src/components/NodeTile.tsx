// SPDX-License-Identifier: AGPL-3.0-or-later
/** Node tiles: health bars, disks, sensors, fans, the strip size and the chart slot. */
import { useCallback, useState } from "react";
import { ago, bytes, clock, duration } from "../format";
import { diskName, sensorName } from "../names";
import type { ActionRun, NodeView, Size } from "../types";
import { AppIcon } from "./AppIcon";
import { NodePower, PowerNote } from "./NodePower";
import { NodeChart } from "./NodeChart";
import { useNarrow } from "../narrow";

/** Disks that will be full within this many days show it on the tile. */
const FORECAST_SHOWN_DAYS = 60;

function diskTitle(d: { used: number; total: number }, days: number | undefined): string {
  const base = `${bytes(d.used)} of ${bytes(d.total)}`;
  return days == null ? base : `${base}\nAt the last two weeks' rate, full in about ${Math.round(days)} days`;
}

/** How long until a time (seconds since the epoch), never below zero. */
function timeLeft(until: number): string {
  return duration(Math.max(0, until - Date.now() / 1000));
}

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

export function NodeBody({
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
  const [snoozeSeen, setSnoozeSeen] = useState(node.snoozed_until);
  if (snoozeSeen !== node.snoozed_until) {
    setSnoozeSeen(node.snoozed_until);
    setSnoozeSet(undefined);
  }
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
            <dd>snoozed, {timeLeft(snoozedUntil)} left</dd>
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
