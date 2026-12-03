// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { ago, clock, duration } from "../format";
import type { Dashboard, UpdateItem, UpdatesResponse } from "../types";
import { AppIcon } from "./AppIcon";
import { updateText } from "./Tiles";

interface Props {
  data: Dashboard;
}

const POLL_MS = 3_000;

/** A link to the project's release notes, when the image says where its source lives. */
export function releaseNotes(source: string | null): string | null {
  if (!source) return null;
  const m = /^https:\/\/github\.com\/([^/]+)\/([^/#?]+)/.exec(source);
  if (m) return `https://github.com/${m[1]}/${m[2].replace(/\.git$/, "")}/releases`;
  return source;
}

function detail(u: UpdateItem): string {
  if (u.status === "unknown") return u.error ?? "The registry could not be checked.";
  if (u.status === "unchecked") return "Not checked yet.";
  if (u.status === "current") return "Newest image for its tag.";
  const text = updateText(u) ?? "";
  if (u.status === "newer" && u.newer.length > 1) return `${text} (also ${u.newer.slice(1).join(", ")})`;
  return text;
}

function scheduleText(r: UpdatesResponse, standby: boolean): string {
  const s = r.summary;
  if (standby) return "This standby hub shows the primary hub's results and never contacts registries itself.";
  if (s.interval === 0) return "Scheduled checks are off; checks run only when you press Check now.";
  if (!s.interval) return "";
  const every = `Checks every ${duration(s.interval)}`;
  return s.next_at ? `${every}; next ${clock(s.next_at)}.` : `${every}.`;
}

function Row({ u }: { u: UpdateItem }) {
  const notes = u.status === "current" ? null : releaseNotes(u.source);
  return (
    <tr data-status={u.status}>
      <td>
        <span className="updates-name">
          <AppIcon icon={u.icon ?? null} label={u.container} small />
          <span>
            <strong>{u.container}</strong>
            <span className="muted small"> on {u.node}</span>
          </span>
        </span>
      </td>
      <td>
        <code className="updates-image">{u.image ?? "image ID"}</code>
      </td>
      <td>
        {u.status !== "current" && u.status !== "unknown" && u.status !== "unchecked" && (
          <span className="update-badge">Update</span>
        )}{" "}
        {detail(u)}
        {notes && (
          <>
            {" · "}
            <a href={notes} target="_blank" rel="noreferrer noopener">
              Release notes
            </a>
          </>
        )}
      </td>
    </tr>
  );
}

function Section({ title, items, empty }: { title: string; items: UpdateItem[]; empty?: string }) {
  if (!items.length && !empty) return null;
  return (
    <section className="group">
      <div className="group-head">
        <h2 className="group-title">
          {title} <span className="muted">({items.length})</span>
        </h2>
      </div>
      {items.length === 0 ? (
        <p className="panel muted">{empty}</p>
      ) : (
        <div className="table-wrap">
          <table className="table updates-table">
            <thead>
              <tr>
                <th>Container</th>
                <th>Image</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {items.map((u) => (
                <Row key={u.key} u={u} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function UpdatesPage({ data }: Props) {
  const [result, setResult] = useState<UpdatesResponse | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const standby = data.hub.role !== "primary";

  const load = useCallback(() => {
    api
      .updates()
      .then(setResult)
      .catch(() => setMessage("Could not load update results."));
  }, []);

  useEffect(load, [load, data.generated_at]);

  const running = result?.summary.running ?? false;
  useEffect(() => {
    if (!running) return;
    const t = window.setInterval(load, POLL_MS);
    return () => window.clearInterval(t);
  }, [running, load]);

  async function checkNow() {
    setMessage(null);
    try {
      await api.checkUpdates();
      setResult((r) => (r ? { ...r, summary: { ...r.summary, running: true } } : r));
      window.setTimeout(load, 1000);
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) setMessage("Checked less than a minute ago. Try again shortly.");
      else setMessage(err instanceof ApiError ? err.message : "Could not start a check.");
    }
  }

  const items = result?.items ?? [];
  const waiting = items.filter((u) => u.status === "update" || u.status === "untagged" || u.status === "newer");
  const failed = items.filter((u) => u.status === "unknown" || u.status === "unchecked");
  const current = items.filter((u) => u.status === "current");

  return (
    <main className="page updates-page">
      <section className="group">
        <div className="group-head">
          <h2 className="group-title">Image updates</h2>
          {data.hub.writable && !standby && (
            <button className="button" onClick={checkNow} disabled={running || !result}>
              {running ? "Checking…" : "Check now"}
            </button>
          )}
        </div>
        <div className="panel">
          {result === null ? (
            <p className="muted">Loading…</p>
          ) : (
            <>
              <p>
                {running
                  ? "Checking registries now…"
                  : result.summary.checked_at
                    ? `Last checked ${ago(result.summary.checked_at)}${
                        result.summary.duration != null ? ` (took ${result.summary.duration} s)` : ""
                      }.`
                    : "Not checked yet."}{" "}
                {scheduleText(result, standby)}
              </p>
              <p className="muted small">
                Ops only looks: it asks each image's registry what its tag points to, anonymously, and never pulls or
                changes anything. Add the label <code>ops.updates=off</code> to a container to skip it.
              </p>
            </>
          )}
          {message && (
            <p className="banner" data-tone="warning" role="status">
              {message}
            </p>
          )}
        </div>
      </section>
      {result && (
        <>
          <Section title="Waiting" items={waiting} empty="Every checked container runs the newest image for its tag." />
          <Section title="Couldn't check" items={failed} />
          <Section title="Up to date" items={current} />
        </>
      )}
    </main>
  );
}
