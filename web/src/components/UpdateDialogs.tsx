// SPDX-License-Identifier: AGPL-3.0-or-later
/** Dialogs and notes on the Updates page: release notes, stack notes, the preview to confirm, and running jobs. */
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { clock, listTags } from "../format";
import { stackGroups } from "../jobs";
import { useNodeName } from "../nodeNames";
import { Markdown } from "../markdown";
import type { JobItem, PreviewItem, ReleaseNotes, UpdateItem, UpdateJob } from "../types";
import { JobList } from "./History";
import { Modal } from "./Modal";
import { ShowMore } from "./ShowMore";
import { releaseNotes } from "./UpdatesTable";

export function NotesDialog({ item, onClose }: { item: UpdateItem; onClose: () => void }) {
  const [notes, setNotes] = useState<ReleaseNotes | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .releaseNotes(item.key)
      .then(setNotes)
      .catch((err) => setError(err instanceof ApiError ? err.message : "Could not load the release notes."));
  }, [item.key]);

  const problem = error ?? notes?.error ?? null;
  const breakingTags = (notes?.releases ?? []).filter((r) => r.breaking && r.breaking.length > 0).map((r) => r.name || r.tag);
  const fallback = notes?.releases_url ?? releaseNotes(item.source);

  return (
    <Modal title={`Release notes: ${item.service ?? item.container}`} onClose={onClose}>
      <div className="notes">
        {item.safety && (item.safety.urgent || item.safety.state === "held") && (
          <p className="banner" data-tone={item.safety.urgent ? "critical" : "warning"}>
            {item.safety.text}
          </p>
        )}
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
        {breakingTags.length > 0 && (
          <p className="banner" data-tone="warning" role="status">
            Possible breaking changes in {listTags(breakingTags)}. Read {breakingTags.length === 1 ? "that release's" : "those"}{" "}
            notes before updating.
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
            {r.breaking && r.breaking.length > 0 && (
              <div className="notes-breaking">
                <strong>Possibly breaking</strong>
                <ul>
                  {r.breaking.map((line) => (
                    <li key={line}>{line}</li>
                  ))}
                </ul>
              </div>
            )}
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

export function StackNote({ node, stack, names }: { node: string; stack: string; names: string[] }) {
  const nodeName = useNodeName();
  const [separate, setSeparate] = useState(false);
  const [error, setError] = useState<string | null>(null);
  function change(together: boolean) {
    setError(null);
    api
      .setStackMode(node, stack, together)
      .then(() => setSeparate(!together))
      .catch((err) => setError(err instanceof ApiError ? err.message : "Could not save that."));
  }
  return (
    <p className="banner small" role="note">
      <span>
        {separate ? (
          <>
            Stack <strong>{stack}</strong> on {nodeName(node)} now updates one container at a time.{" "}
            <button className="link-button" onClick={() => change(true)}>
              Update it together again
            </button>
          </>
        ) : (
          <>
            Stack <strong>{stack}</strong> on {nodeName(node)} updates together: {names.join(", ")}. Every image is pulled first;
            then they're redeployed in the stack's start order and checked together, and if one fails, all of them go
            back to their previous images.{" "}
            <button className="link-button" onClick={() => change(false)}>
              Update this stack one at a time from now on
            </button>
          </>
        )}
        {error && <span> {error}</span>}
      </span>
    </p>
  );
}

const TONE_ORDER = ["critical", "warning", "healthy", "muted"];

/** What to know before confirming, at the top of the preview: most important first. */
export function Highlights({ items }: { items: PreviewItem[] }) {
  const nodeName = useNodeName();
  const lines = items
    .flatMap((i) => (i.highlights ?? []).map((h) => ({ ...h, item: i })))
    .sort((a, b) => TONE_ORDER.indexOf(a.tone) - TONE_ORDER.indexOf(b.tone));
  if (!lines.length) return null;
  return (
    <section className="preview-highlights" aria-label="Read this first">
      {lines.map((l) => (
        <p key={`${l.item.key} ${l.text}`} className="banner" data-tone={l.tone === "muted" ? undefined : l.tone}>
          <span>
            {items.length > 1 && (
              <strong>
                {l.item.container ?? l.item.key}
                {l.item.node ? ` on ${nodeName(l.item.node)}` : ""}:{" "}
              </strong>
            )}
            {l.text}
          </span>
        </p>
      ))}
    </section>
  );
}

export function PreviewDialog({
  keys,
  info,
  onClose,
  onStarted,
}: {
  keys: string[];
  info: UpdateItem[];
  onClose: () => void;
  onStarted: (job: UpdateJob) => void;
}) {
  const nodeName = useNodeName();
  const [items, setItems] = useState<PreviewItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [stopOnFailure, setStopOnFailure] = useState(false);

  useEffect(() => {
    api
      .previewUpdates(keys)
      .then((r) => setItems(r.items))
      .catch((err) => setError(err instanceof ApiError ? err.message : "Could not get a preview."));
  }, [keys]);

  const ready = (items ?? []).filter((i) => i.ok);

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      onStarted(await api.applyUpdates(ready.map((i) => i.key), ready.length > 1 && stopOnFailure));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not start the update.");
      setBusy(false);
    }
  }

  return (
    <Modal title="Preview update" onClose={onClose}>
      <div className="preview">
        {!items && !error && <p className="muted">Asking each node's executor what it would run…</p>}
        {items && <Highlights items={items} />}
        {items && (
          <p className="muted small">
            Nothing has run yet. For each container, OpenMediaVault will pull the new image, then recreate just that
            service. Ops then waits up to 2 minutes for it to be running and healthy. If the image changed, the old one
            is kept, and Ops puts it back if the new one doesn't come up healthy.
          </p>
        )}
        {items && stackGroups(ready, info).map((g) => <StackNote key={`${g.node}/${g.stack}`} {...g} />)}
        {items?.map((i) => (
          <section key={i.key} className="preview-item" data-ok={i.ok}>
            <h3>
              {i.container ?? i.key}
              <span className="muted small"> on {i.node ? nodeName(i.node) : "an unknown node"}</span>
            </h3>
            {i.ok ? (
              <>
                <p className="small">
                  Stack <strong>{i.stack}</strong>, service <strong>{i.service}</strong>
                </p>
                {!!i.followers?.length && (
                  <p className="small">
                    Also recreates <strong>{i.followers.join(", ")}</strong>, which{" "}
                    {i.followers.length === 1 ? "shares" : "share"} its network.
                  </p>
                )}
                <ShowMore what={`commands for ${i.container ?? i.key}`}>
                  <pre className="job-output">{`${i.pull}\n${i.up}`}</pre>
                </ShowMore>
                {i.self_update && (
                  <p className="banner">
                    This is part of Ops. The executor pulls the new image, answers, then recreates the container by
                    itself and waits up to 3 minutes for it to start; if it doesn't, the executor puts the previous
                    image back on its own. It goes last, and this page may lose its connection for a moment.
                  </p>
                )}
                {i.no_rollback && (
                  <p className="banner" data-tone="warning">
                    {i.note ?? "Rollback won't be possible for this container."}
                  </p>
                )}
              </>
            ) : (
              <p className="banner" data-tone="warning">
                Skipped: {i.error}
              </p>
            )}
          </section>
        ))}
        {error && (
          <p className="banner" data-tone="warning" role="status">
            {error}
          </p>
        )}
        {ready.length > 1 && (
          <label className="check small">
            <input type="checkbox" checked={stopOnFailure} onChange={(e) => setStopOnFailure(e.target.checked)} />
            Stop at the first failure: one node after another, and anything not started yet is left as it is
          </label>
        )}
        <div className="form-actions">
          <button className="button primary" disabled={!ready.length || busy} onClick={confirm}>
            {ready.length > 1 ? `Update ${ready.length} containers` : "Update"}
          </button>
          <button className="button" onClick={onClose}>
            Cancel
          </button>
        </div>
      </div>
    </Modal>
  );
}

/** Jobs still running, shown here while they run; finished ones are on the History page. */
export function RunningJobs({
  jobs,
  canUpdate,
  onRollback,
}: {
  jobs: UpdateJob[];
  canUpdate: boolean;
  onRollback: (item: JobItem) => void;
}) {
  const running = jobs.filter((j) => j.status === "running");
  const last = jobs.find((j) => j.status !== "running");
  // Nothing has ever run: the History page says the same, so say nothing here.
  if (!running.length && !last) return null;
  return (
    <section className="group">
      <div className="group-head">
        <h2 className="group-title">{running.length ? "Running now" : "History"}</h2>
        <a className="link-button" href="#/history">
          Open history
        </a>
      </div>
      {running.length > 0 ? (
        <JobList jobs={running} canUpdate={canUpdate} onRollback={onRollback} />
      ) : (
        <p className="panel muted small">
          Nothing running. Past updates, rollbacks and container actions are on the History page.
        </p>
      )}
    </section>
  );
}
