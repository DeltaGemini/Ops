// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { useLatest, usePoll } from "../polling";
import { linePath, segments, timeTicks, VIEW_H, VIEW_W } from "../chart";
import { fanValue } from "../format";
import { defaultDiskName, nameKey, sensorName } from "../names";
import { useNodeName } from "../nodeNames";
import type { ChartData, MaxSource, NodeView } from "../types";
import { Modal } from "./Modal";

const WINDOWS = [
  { id: "2h", label: "2 h" },
  { id: "24h", label: "24 h" },
  { id: "7d", label: "7 d" },
];
const REFRESH_MS = 60_000;
const FAN_CLASSES = 4;
const LEGEND_SHORT = 3;

const SOURCE_NOTE: Partial<Record<MaxSource, string>> = {
  default: "typical maximum",
  highest_seen: "highest seen so far, set the real maximum",
};

/** Small sample of a line's colour and dash pattern for the legend. */
function Swatch({ className }: { className: string }) {
  return (
    <svg className="legend-swatch" viewBox="0 0 24 8" aria-hidden="true">
      <line x1="0" y1="4" x2="24" y2="4" className={className} />
    </svg>
  );
}

interface Props {
  node: NodeView;
  writable: boolean;
}

export function NodeChart({ node, writable }: Props) {
  const nodeName = useNodeName();
  const [window_, setWindow] = useState("2h");
  const [data, setData] = useState<ChartData | null>(null);
  const [failed, setFailed] = useState(false);
  const [settings, setSettings] = useState(false);
  // Compact tiles show the first three lines of the legend until asked.
  const [allLegend, setAllLegend] = useState(false);

  const latest = useLatest();
  const load = useCallback(() => {
    latest(
      api.nodeMetrics(node.name, window_),
      (d) => {
        setData(d);
        setFailed(false);
      },
      () => setFailed(true),
    );
  }, [node.name, window_, latest]);

  useEffect(() => {
    load();
  }, [load]);
  usePoll(load, REFRESH_MS);

  if (!data) {
    return <div className="chart chart-empty">{failed ? "History unavailable" : "Loading history…"}</div>;
  }
  const lines: { key: string; className: string; d: string }[] = [];
  if (data.temp) {
    lines.push({ key: "temp", className: "line-temp", d: linePath(data.temp.points, data.temp.max, data.since, data.until, data.step) });
  }
  data.fans.forEach((f, i) => {
    lines.push({
      key: `fan-${f.label}`,
      className: `line-fan-${(i % FAN_CLASSES) + 1}`,
      d: linePath(f.points, f.max, data.since, data.until, data.step),
    });
  });
  // Without temperature or fan sensors, chart CPU and memory use instead so
  // the node still has a history.
  const usage = !data.temp && data.fans.length === 0;
  if (usage) {
    lines.push({ key: "cpu", className: "line-temp", d: linePath(data.cpu, 100, data.since, data.until, data.step) });
    lines.push({ key: "mem", className: "line-fan-1", d: linePath(data.mem, 100, data.since, data.until, data.step) });
  }
  const empty = lines.every((l) => segments(l.d) === 0);
  const fanMaxLabel =
    data.fans.length === 1 && data.fans[0].max
      ? fanValue(data.fans[0].max, data.fans[0].unit)
      : data.fans.length > 1
        ? "fan max"
        : "";

  return (
    <figure className="chart" aria-label={usage ? `CPU and memory use for ${nodeName(node.name)}` : `Temperature and fans for ${nodeName(node.name)}`}>
      <div className="chart-bar">
        <div className="segmented" role="group" aria-label="Time window">
          {WINDOWS.map((w) => (
            <button key={w.id} aria-pressed={w.id === window_} onClick={() => setWindow(w.id)}>
              {w.label}
            </button>
          ))}
        </div>
        {writable && (
          <button className="link-button" onClick={() => setSettings(true)}>
            Chart settings
          </button>
        )}
      </div>
      <div className="chart-plot">
        <span className="axis-label axis-left">{data.temp ? `${Math.round(data.temp.max)} °C` : ""}</span>
        <svg viewBox={`0 0 ${VIEW_W} ${VIEW_H}`} preserveAspectRatio="none" role="img" aria-hidden={empty}>
          <line className="grid-line" x1="0" x2={VIEW_W} y1={VIEW_H / 2} y2={VIEW_H / 2} />
          {lines.map((l) => (l.d ? <path key={l.key} d={l.d} className={`line ${l.className}`} /> : null))}
        </svg>
        <span className="axis-label axis-right">{usage ? "100 %" : fanMaxLabel}</span>
        {empty && <span className="chart-note">No readings in this window yet.</span>}
      </div>
      <div className="chart-ticks" aria-hidden="true">
        {timeTicks(data.since, data.until).map((t, i) => (
          <span key={i}>{t.label}</span>
        ))}
      </div>
      <figcaption className={`legend${allLegend ? " legend-all" : ""}`}>
        {data.temp && (
          <span title={SOURCE_NOTE[data.temp.max_source]}>
            <Swatch className="line-temp" />
            {sensorName("temp", data.temp.label, node.prefs)}: <strong>{Math.round(data.temp.current)} °C</strong> / {Math.round(data.temp.max)} °C
            {SOURCE_NOTE[data.temp.max_source] && <em> ({SOURCE_NOTE[data.temp.max_source]})</em>}
          </span>
        )}
        {data.fans.map((f, i) => (
          <span key={f.label} title={SOURCE_NOTE[f.max_source]}>
            <Swatch className={`line-fan-${(i % FAN_CLASSES) + 1}`} />
            {sensorName("fan", f.label, node.prefs)}: <strong>{fanValue(f.current, f.unit)}</strong>
            {f.max ? ` / ${fanValue(f.max, f.unit)}` : ""}
            {SOURCE_NOTE[f.max_source] && <em> ({SOURCE_NOTE[f.max_source]})</em>}
          </span>
        ))}
        {(data.temp ? 1 : 0) + data.fans.length > LEGEND_SHORT && (
          <button className="link-button legend-more" onClick={() => setAllLegend((a) => !a)}>
            {allLegend ? "Fewer" : `+${(data.temp ? 1 : 0) + data.fans.length - LEGEND_SHORT} more`}
          </button>
        )}
        {usage && (
          <>
            <span>
              <Swatch className="line-temp" />
              CPU{node.metrics?.cpu != null && <>: <strong>{Math.round(node.metrics.cpu)} %</strong></>}
            </span>
            <span>
              <Swatch className="line-fan-1" />
              RAM{node.metrics?.mem_percent != null && <>: <strong>{Math.round(node.metrics.mem_percent)} %</strong></>}
            </span>
            <span>
              <em>
                {data.sensors.length + data.all_fans.length > 0
                  ? "Temperature sensors and fans are switched off in Chart settings."
                  : "No temperature or fan sensors reported."}
              </em>
            </span>
          </>
        )}
      </figcaption>
      {settings && (
        <ChartSettings
          node={node}
          data={data}
          onClose={() => setSettings(false)}
          onSaved={() => {
            setSettings(false);
            load();
          }}
        />
      )}
    </figure>
  );
}

function ChartSettings({ node, data, onClose, onSaved }: { node: NodeView; data: ChartData; onClose: () => void; onSaved: () => void }) {
  const nodeName = useNodeName();
  const prefs = node.prefs ?? {};
  const [sensor, setSensor] = useState(prefs.temp_sensor ?? "");
  const [tempMax, setTempMax] = useState(prefs.temp_max ? String(prefs.temp_max) : "");
  const [fans, setFans] = useState<Record<string, string>>(
    Object.fromEntries(data.all_fans.map((f) => [f.label, prefs.fan_max?.[f.label] ? String(prefs.fan_max[f.label]) : ""])),
  );
  const [offTemps, setOffTemps] = useState<Set<string>>(new Set(prefs.hidden_temps ?? []));
  const [offFans, setOffFans] = useState<Set<string>>(new Set(prefs.hidden_fans ?? []));
  const disks = node.metrics?.disks ?? [];
  const [names, setNames] = useState<Record<string, string>>(() => ({ ...prefs.names }));
  const nameOf = (key: string) => names[key] ?? "";
  const setName = (key: string, value: string) => setNames((v) => ({ ...v, [key]: value }));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const toggle = (set: Set<string>, label: string) => {
    const next = new Set(set);
    if (next.has(label)) next.delete(label);
    else next.add(label);
    return next;
  };
  const onTemps = data.sensors.filter((s) => !offTemps.has(s));
  const charted = new Map(data.fans.map((f) => [f.label, f]));

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.patchNode(node.name, {
        // A chosen sensor that is now off would be ignored anyway.
        temp_sensor: sensor && !offTemps.has(sensor) ? sensor : null,
        temp_max: tempMax ? Number(tempMax) : null,
        fan_max: Object.fromEntries(Object.entries(fans).map(([k, v]) => [k, v ? Number(v) : null])),
        hidden_temps: data.sensors.filter((s) => offTemps.has(s)),
        hidden_fans: data.all_fans.map((f) => f.label).filter((l) => offFans.has(l)),
        // Every name shown in the form; empty ones clear the old name.
        names: Object.fromEntries(
          [
            ...disks.map((d) => nameKey("disk", d.mount)),
            ...data.sensors.map((s) => nameKey("temp", s)),
            ...data.all_fans.map((f) => nameKey("fan", f.label)),
          ].map((k) => [k, nameOf(k).trim() || null]),
        ),
      });
      onSaved();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save.");
      setBusy(false);
    }
  }

  return (
    <Modal title={`Chart settings: ${nodeName(node.name)}`} onClose={onClose}>
      <form className="form" onSubmit={save}>
        {data.sensors.length > 0 && (
          <fieldset className="switches">
            <legend>Temperature sensors</legend>
            {data.sensors.map((s) => (
              <label key={s} className="check">
                <input type="checkbox" checked={!offTemps.has(s)} onChange={() => setOffTemps((v) => toggle(v, s))} />
                {s}
              </label>
            ))}
            <small>Switched-off sensors aren't shown, charted or used for alerts.</small>
          </fieldset>
        )}
        {data.all_fans.length > 0 && (
          <fieldset className="switches">
            <legend>Fans</legend>
            {data.all_fans.map((f) => (
              <label key={f.label} className="check">
                <input type="checkbox" checked={!offFans.has(f.label)} onChange={() => setOffFans((v) => toggle(v, f.label))} />
                {f.label}
              </label>
            ))}
          </fieldset>
        )}
        {onTemps.length > 0 && (
          <>
            <label>
              Temperature shown and used for alerts
              <select value={offTemps.has(sensor) ? "" : sensor} onChange={(e) => setSensor(e.target.value)}>
                <option value="">Automatic (the CPU)</option>
                {onTemps.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Temperature maximum (°C)
              <input
                type="number"
                min={30}
                max={150}
                step={1}
                inputMode="numeric"
                placeholder={data.temp ? `${Math.round(data.temp.max)} (${data.temp.max_source})` : "85"}
                value={tempMax}
                onChange={(e) => setTempMax(e.target.value)}
              />
              <small>The CPU's throttle or critical point, for example 85 °C on a Raspberry Pi 4.</small>
            </label>
          </>
        )}
        {data.all_fans
          .filter((f) => !offFans.has(f.label))
          .map((f) => {
            const c = charted.get(f.label);
            return (
              <label key={f.label}>
                {sensorName("fan", f.label, node.prefs)} maximum ({f.unit === "%" ? "%" : "rpm"})
                <input
                  type="number"
                  min={1}
                  step={1}
                  inputMode="numeric"
                  placeholder={c?.max ? `${Math.round(c.max)} (${c.max_source.replace("_", " ")})` : ""}
                  value={fans[f.label] ?? ""}
                  onChange={(e) => setFans((v) => ({ ...v, [f.label]: e.target.value }))}
                />
              </label>
            );
          })}
        {data.all_fans.some((f) => !offFans.has(f.label)) && (
          <small>Linux doesn't report rated fan speeds. Leave a field empty to use the highest speed seen so far.</small>
        )}
        {disks.length + data.sensors.length + data.all_fans.length > 0 && (
          <fieldset className="names">
            <legend>Names</legend>
            {disks.map((d) => (
              <NameField key={d.mount} label={d.mount} placeholder={defaultDiskName(d)} value={nameOf(nameKey("disk", d.mount))} onChange={(v) => setName(nameKey("disk", d.mount), v)} />
            ))}
            {data.sensors.map((s) => (
              <NameField key={`t-${s}`} label={s} placeholder={s} value={nameOf(nameKey("temp", s))} onChange={(v) => setName(nameKey("temp", s), v)} />
            ))}
            {data.all_fans.map((f) => (
              <NameField key={`f-${f.label}`} label={f.label} placeholder={f.label} value={nameOf(nameKey("fan", f.label))} onChange={(v) => setName(nameKey("fan", f.label), v)} />
            ))}
            <small>Shown on the tile and the chart instead of what the node reports. Leave empty for the default.</small>
          </fieldset>
        )}
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <div className="form-actions">
          <button type="submit" className="button primary" disabled={busy}>
            Save
          </button>
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
        </div>
      </form>
    </Modal>
  );
}

function NameField({ label, placeholder, value, onChange }: { label: string; placeholder: string; value: string; onChange: (v: string) => void }) {
  return (
    <label className="name-field">
      <span className="name-field-id" title={label}>
        {label}
      </span>
      <input type="text" maxLength={40} placeholder={placeholder} value={value} onChange={(e) => onChange(e.target.value)} />
    </label>
  );
}
