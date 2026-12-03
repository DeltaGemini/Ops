// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { ago, clock, duration } from "../format";
import { Markdown } from "../markdown";
import type { Dashboard, ReleaseNotes, UpdateItem, UpdatesResponse } from "../types";
import { AppIcon } from "./AppIcon";
import { Modal } from "./Modal";
import { updateBadge, updateText } from "./Tiles";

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
  let text = updateText(u) ?? "";
  if (u.status === "newer" && u.newer.length > 1) text += ` (also ${u.newer.slice(1).join(", ")})`;
  if (u.status === "major") {
    if ((u.major?.length ?? 0) > 1) text += ` (also ${u.major!.slice(1).join(", ")})`;
    return `${text}. Check the upgrade notes first: major versions often need extra steps.`;
  }
  if (u.major?.length) text += `; major version ${u.major[0]} also out`;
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

function Row({ u, onNotes }: { u: UpdateItem; onNotes: (u: UpdateItem) => void }) {
  const notes = u.status === "current" ? null : releaseNotes(u.source);
  const badge = updateBadge(u);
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
        {badge && (
          <span className="update-badge" data-kind={u.status === "major" ? "major" : undefined}>
            {badge}
          </span>
        )}{" "}
        {detail(u)}
        {notes && (
          <>
            {" · "}
            {notes.startsWith("https://github.com/") ? (
              <button className="link-button" onClick={() => onNotes(u)}>
                Release notes
              </button>
            ) : (
              <a href={notes} target="_blank" rel="noreferrer noopener">
                Release notes
              </a>
            )}
          </>
        )}
      </td>
    </tr>
  );
}

function Section({
  title,
  items,
  empty,
  onNotes,
}: {
  title: string;
  items: UpdateItem[];
  empty?: string;
  onNotes: (u: UpdateItem) => void;
}) {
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
                <Row key={u.key} u={u} onNotes={onNotes} />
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
  const [notesFor, setNotesFor] = useState<UpdateItem | null>(null);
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
  const major = items.filter((u) => u.status === "major");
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
          <Section
            title="Waiting"
            items={waiting}
            empty="Every checked container runs the newest image for its tag."
            onNotes={setNotesFor}
          />
          <Section title="Major versions available" items={major} onNotes={setNotesFor} />
          <Section title="Couldn't check" items={failed} onNotes={setNotesFor} />
          <Section title="Up to date" items={current} onNotes={setNotesFor} />
        </>
      )}
      {notesFor && <NotesDialog item={notesFor} onClose={() => setNotesFor(null)} />}
    </main>
  );
}

function NotesDialog({ item, onClose }: { item: UpdateItem; onClose: () => void }) {
  const [notes, setNotes] = useState<ReleaseNotes | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .releaseNotes(item.key)
      .then(setNotes)
      .catch((err) => setError(err instanceof ApiError ? err.message : "Could not load the release notes."));
  }, [item.key]);

  const problem = error ?? notes?.error ?? null;
  const fallback = notes?.releases_url ?? releaseNotes(item.source);

  return (
    <Modal title={`Release notes: ${item.service ?? item.container}`} onClose={onClose}>
      <div className="notes">
        {!notes && !error && <p className="muted">Loading from GitHub…</p>}
        {notes && !problem && (
          <p className="muted small">
            {notes.current_known
              ? notes.releases.length
                ? `Releases of ${notes.repo} newer than ${notes.current}, newest first.`
                : `No release of ${notes.repo} is newer than ${notes.current}.`
              : `The version this container runs isn't known${
                  notes.current ? ` (${notes.current})` : ""
                }, so these are the latest releases of ${notes.repo}.`}
          </p>
        )}
        {problem && (
          <p className="banner" data-tone="warning" role="status">
            {problem}
          </p>
        )}
        {notes?.releases.map((r) => (
          <section key={r.tag} className="notes-release">
            <h3>
              {r.url ? (
                <a href={r.url} target="_blank" rel="noreferrer noopener">
                  {r.name}
                </a>
              ) : (
                r.name
              )}
              {r.published_at && <span className="muted small"> {clock(Date.parse(r.published_at) / 1000)}</span>}
            </h3>
            {r.body.trim() ? <Markdown source={r.body} /> : <p className="muted">No notes for this release.</p>}
            {r.truncated && <p className="muted small">Shortened; the full notes are on GitHub.</p>}
          </section>
        ))}
        {fallback && (
          <p className="notes-more">
            <a href={fallback} target="_blank" rel="noreferrer noopener">
              All releases on GitHub
            </a>
          </p>
        )}
      </div>
    </Modal>
  );
}
