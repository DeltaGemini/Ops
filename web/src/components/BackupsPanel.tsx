// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useState } from "react";
import { useLoad } from "../polling";
import { api, ApiError, saveBlob } from "../api";
import { ago, bytes } from "../format";
import type { BackupStatus } from "../types";

/** This hub's nightly database copies: list, make one now, download. */
export function BackupsPanel() {
  const [res, setRes] = useState<BackupStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setRes(await api.backups());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't load the backups.");
    }
  }, []);
  useLoad(load);

  async function makeNow() {
    setBusy(true);
    setError(null);
    try {
      setRes(await api.makeBackup());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't make a backup.");
    } finally {
      setBusy(false);
    }
  }

  async function download(name: string) {
    setError(null);
    try {
      saveBlob(await api.backupFile(name), name);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't download the backup.");
    }
  }

  const off = res?.keep === 0;
  return (
    <section className="panel">
      <div className="group-head">
        <h2 className="group-title">Hub backups</h2>
        {res && !off && (
          <button className="button" onClick={makeNow} disabled={busy}>
            {busy ? "Backing up…" : "Back up now"}
          </button>
        )}
      </div>
      <p className="muted small">
        {off
          ? "Backups are off on this hub (OPS_BACKUP_KEEP=0)."
          : `Every night after ${String(res?.hour ?? 3).padStart(2, "0")}:00 this hub copies its database (layout, settings, history) and keeps the last ${res?.keep ?? 7}. Each hub keeps its own. To restore, stop the hub and put a copy in place of ops.db.`}
      </p>
      {(error || res?.error) && (
        <p className="error-text" role="alert">
          {error ?? `The last backup failed: ${res?.error}`}
        </p>
      )}
      {res && !off && res.backups.length === 0 && <p className="muted small">No backups yet.</p>}
      {res && res.backups.length > 0 && (
        <ul className="device-list">
          {res.backups.map((b) => (
            <li key={b.name}>
              <strong>{b.name}</strong>{" "}
              <span className="muted small">
                {bytes(b.size)}, made {ago(b.created_at)}
              </span>
              <button className="link-button" onClick={() => download(b.name)}>
                Download
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
