// SPDX-License-Identifier: AGPL-3.0-or-later
import { useState } from "react";
import { api, ApiError } from "../api";
import type { AutoWindow as Window } from "../types";

const HOURS = Array.from({ length: 24 }, (_, h) => h);
const hh = (h: number) => `${String(h % 24).padStart(2, "0")}:00`;

/** When automatic updates may run: any time, or between two hours (hub local time). */
export function AutoWindow({
  value,
  editable,
  onSaved,
}: {
  value: Window | null;
  editable: boolean;
  onSaved: (w: Window | null) => void;
}) {
  const [start, setStart] = useState(value?.start ?? 3);
  const [end, setEnd] = useState(value?.end ?? 5);
  const [limited, setLimited] = useState(value !== null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const changed = limited !== (value !== null) || (limited && (start !== value?.start || end !== value?.end));

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const r = await api.setAutoWindow(limited ? { start, end } : null);
      onSaved(r.auto_window);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the time window.");
    } finally {
      setBusy(false);
    }
  }

  if (!editable) {
    return (
      <p className="small">
        Automatic updates run {value ? `only between ${hh(value.start)} and ${hh(value.end)}` : "after each check, at any time"}.
      </p>
    );
  }
  return (
    <div className="auto-window small">
      <label>
        Automatic updates run{" "}
        <select value={limited ? "window" : "any"} onChange={(e) => setLimited(e.target.value === "window")}>
          <option value="any">at any time</option>
          <option value="window">only between</option>
        </select>
      </label>
      {limited && (
        <>
          {" "}
          <select aria-label="From" value={start} onChange={(e) => setStart(Number(e.target.value))}>
            {HOURS.map((h) => (
              <option key={h} value={h}>
                {hh(h)}
              </option>
            ))}
          </select>{" "}
          and{" "}
          <select aria-label="Until" value={end} onChange={(e) => setEnd(Number(e.target.value))}>
            {HOURS.map((h) => (
              <option key={h} value={h} disabled={h === start}>
                {hh(h)}
              </option>
            ))}
          </select>{" "}
          <span className="muted">(hub time; snoozed nodes wait too)</span>
        </>
      )}
      {changed && (
        <>
          {" "}
          <button className="button" onClick={save} disabled={busy || (limited && start === end)}>
            {busy ? "Saving…" : "Save"}
          </button>
        </>
      )}
      {error && (
        <span className="error-text" role="alert">
          {" "}
          {error}
        </span>
      )}
    </div>
  );
}
