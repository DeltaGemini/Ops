// SPDX-License-Identifier: AGPL-3.0-or-later
import { useState } from "react";
import { api, ApiError } from "../api";

const CHOICES = [0, 1, 2, 3, 5, 7, 14, 30];
const days = (n: number) => (n === 0 ? "no days" : n === 1 ? "1 day" : `${n} days`);

/** How long a new image waits before it is installed automatically. */
export function AutoWait({
  value,
  editable,
  onSaved,
}: {
  value: number;
  editable: boolean;
  onSaved: (days: number) => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const choices = CHOICES.includes(value) ? CHOICES : [...CHOICES, value].sort((a, b) => a - b);

  async function save(n: number) {
    setBusy(true);
    setError(null);
    try {
      onSaved((await api.setAutoWait(n)).auto_wait);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the waiting period.");
    } finally {
      setBusy(false);
    }
  }

  if (!editable) return <p className="small">New images wait {days(value)} before they install automatically.</p>;
  return (
    <div className="auto-window small">
      <label>
        New images wait{" "}
        <select value={value} disabled={busy} onChange={(e) => void save(Number(e.target.value))}>
          {choices.map((n) => (
            <option key={n} value={n}>
              {days(n)}
            </option>
          ))}
        </select>{" "}
        before they install automatically
      </label>{" "}
      <span className="muted">(security fixes wait less)</span>
      {error && (
        <span className="error-text" role="alert">
          {" "}
          {error}
        </span>
      )}
    </div>
  );
}
