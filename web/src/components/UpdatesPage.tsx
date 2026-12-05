// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api";
import { ago, clock, duration } from "../format";
import { POLICY_HELP, POLICY_NAMES, stackGroups } from "../jobs";
import { Markdown } from "../markdown";
import type {
  Dashboard,
  JobItem,
  PreviewItem,
  ReleaseNotes,
  UpdateItem,
  UpdateJob,
  UpdatePolicy,
  UpdatesResponse,
} from "../types";
import { AppIcon } from "./AppIcon";
import { JobList, RollbackDialog } from "./History";
import { ChevronIcon } from "./Icons";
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

/** "6 hours", "hour", "90 min": how often checks run. */
export function interval(seconds: number): string {
  if (seconds % 3600 === 0) return seconds === 3600 ? "hour" : `${seconds / 3600} hours`;
  return duration(seconds);
}

function scheduleText(r: UpdatesResponse, standby: boolean): string {
  const s = r.summary;
  if (standby) return "This standby hub shows the primary hub's results and never contacts registries itself.";
  if (s.interval === 0) return "Scheduled checks are off; checks run only when you press Check now.";
  if (!s.interval) return "";
  const every = `Checks every ${interval(s.interval)}`;
  return s.next_at ? `${every}; next ${clock(s.next_at)}.` : `${every}.`;
}

interface Selection {
  selected: Set<string>;
  /** Ticking a container also ticks the rest of its stack that has updates. */
  toggle: (key: string) => void;
  /** Other containers in its stack that tick with it. */
  mates: (key: string) => UpdateItem[];
  setMany: (keys: string[], on: boolean) => void;
}

/** Changes a container's update policy; absent on a standby. */
type PolicyChange = (u: UpdateItem, policy: UpdatePolicy) => void;

const POLICIES: UpdatePolicy[] = ["manual", "auto-patch", "auto-all"];

function PolicyCell({ u, onPolicy }: { u: UpdateItem; onPolicy?: PolicyChange }) {
  const policy = u.policy ?? "manual";
  if (u.policy_fixed)
    return (
      <span className="muted small" title={u.policy_fixed}>
        Manual (Ops itself)
      </span>
    );
  return (
    <span className="updates-policy">
      {onPolicy ? (
        <select
          aria-label={`Update policy for ${u.container} on ${u.node}`}
          title={POLICY_HELP[policy]}
          value={policy}
          onChange={(e) => onPolicy(u, e.target.value as UpdatePolicy)}
        >
          {POLICIES.map((p) => (
            <option key={p} value={p}>
              {POLICY_NAMES[p]}
            </option>
          ))}
        </select>
      ) : (
        <span className="small" title={POLICY_HELP[policy]}>
          {POLICY_NAMES[policy]}
        </span>
      )}
      {u.policy_warning && (
        <span className="updates-warning small" role="note">
          {u.policy_warning}
        </span>
      )}
      {u.policy_note && <span className="updates-blocked small">{u.policy_note}</span>}
    </span>
  );
}

function Row({
  u,
  onNotes,
  selection,
  onPolicy,
}: {
  u: UpdateItem;
  onNotes: (u: UpdateItem) => void;
  selection?: Selection;
  onPolicy?: PolicyChange;
}) {
  const notes = u.status === "current" ? null : releaseNotes(u.source);
  const badge = updateBadge(u);
  return (
    <tr data-status={u.status}>
      <td>
        <span className="updates-name">
          {selection && !u.blocked && (
            <input
              type="checkbox"
              className="updates-select"
              aria-label={`Update ${u.container} on ${u.node}`}
              title={`Update ${u.container}`}
              checked={selection.selected.has(u.key)}
              onChange={() => selection.toggle(u.key)}
            />
          )}
          {selection && u.blocked && <span className="updates-select updates-select-none" aria-hidden="true" />}
          <AppIcon icon={u.icon ?? null} label={u.container} small />
          <span>
            <strong>{u.container}</strong>
            <span className="muted small"> on {u.node}</span>
            {selection && u.blocked && <span className="updates-blocked small">{u.blocked}</span>}
            {selection && !u.blocked && selection.mates(u.key).length > 0 && (
              <span className="muted small updates-stack">
                Updates together with{" "}
                {selection
                  .mates(u.key)
                  .map((m) => m.container)
                  .join(", ")}{" "}
                (stack {u.stack})
              </span>
            )}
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
        {u.pin && <PinLine pin={u.pin} />}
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
      <td>
        <PolicyCell u={u} onPolicy={onPolicy} />
      </td>
    </tr>
  );
}

/** The digest-pinned reference to paste into the deploy backend. */
function PinLine({ pin }: { pin: string }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(pin);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  }
  return (
    <span className="updates-pin small">
      To update, change the image in your deploy backend to <code>{pin}</code>{" "}
      <button className="link-button" onClick={copy}>
        {copied ? "Copied" : "Copy"}
      </button>
    </span>
  );
}

/** A tick box for every container in a section that can be updated now. */
function SelectAll({ items, selection }: { items: UpdateItem[]; selection: Selection }) {
  const ref = useRef<HTMLInputElement>(null);
  const keys = items.filter((u) => !u.blocked).map((u) => u.key);
  const ticked = keys.filter((k) => selection.selected.has(k)).length;
  const all = keys.length > 0 && ticked === keys.length;
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = ticked > 0 && !all;
  }, [ticked, all]);
  if (!keys.length) return null;
  return (
    <input
      ref={ref}
      type="checkbox"
      className="updates-select-all"
      aria-label={all ? "Clear all in this section" : "Select all that can be updated"}
      title={all ? "Clear all in this section" : "Select all that can be updated"}
      checked={all}
      onChange={() => selection.setMany(keys, !all)}
    />
  );
}

function Section({
  title,
  items,
  empty,
  onNotes,
  selection,
  onPolicy,
  folded,
  note,
}: {
  title: string;
  items: UpdateItem[];
  empty?: string;
  /** Starts folded; the head opens it. */
  folded?: boolean;
  note?: string;
  onNotes: (u: UpdateItem) => void;
  selection?: Selection;
  onPolicy?: PolicyChange;
}) {
  const [closed, setClosed] = useState(!!folded);
  if (!items.length && !empty) return null;
  return (
    <section className="group">
      <div className="group-head">
        {folded ? (
          <h2 className="group-title">
            <button className="group-toggle" aria-expanded={!closed} onClick={() => setClosed((c) => !c)}>
              <span className="group-chevron">
                <ChevronIcon />
              </span>
              <span className="group-title-text">{title}</span> <span className="muted">({items.length})</span>
            </button>
          </h2>
        ) : (
          <h2 className="group-title">
            {title} <span className="muted">({items.length})</span>
          </h2>
        )}
      </div>
      {closed ? null : note && <p className="muted small updates-section-note">{note}</p>}
      {closed ? null : items.length === 0 ? (
        <p className="panel muted">{empty}</p>
      ) : (
        <div className="table-wrap">
          <table className="table updates-table">
            <thead>
              <tr>
                <th>
                  <span className="updates-th-select">
                    {selection && <SelectAll items={items} selection={selection} />}
                    Container
                  </span>
                </th>
                <th>Image</th>
                <th>Status</th>
                <th>Policy</th>
              </tr>
            </thead>
            <tbody>
              {items.map((u) => (
                <Row key={u.key} u={u} onNotes={onNotes} selection={selection} onPolicy={onPolicy} />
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
  const canUpdate = data.hub.writable && !standby;
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [previewing, setPreviewing] = useState<string[] | null>(null);
  const [jobs, setJobs] = useState<UpdateJob[]>([]);
  const [rollbackFor, setRollbackFor] = useState<JobItem | null>(null);

  const loadJobs = useCallback(() => {
    api
      .updateJobs()
      .then((r) => setJobs(r.jobs))
      .catch(() => undefined);
  }, []);
  useEffect(loadJobs, [loadJobs]);
  const jobRunning = jobs.some((j) => j.status === "running");
  useEffect(() => {
    if (!jobRunning) return;
    const t = window.setInterval(loadJobs, POLL_MS);
    return () => window.clearInterval(t);
  }, [jobRunning, loadJobs]);

  const mates = (key: string): UpdateItem[] => {
    const u = result?.items.find((i) => i.key === key);
    if (!u?.stack || !u.stack_together) return [];
    return (result?.items ?? []).filter(
      (i) =>
        i.key !== key &&
        i.node === u.node &&
        i.stack === u.stack &&
        !i.blocked &&
        (i.status === "update" || i.status === "major"),
    );
  };

  const selection: Selection | undefined = canUpdate
    ? {
        selected,
        mates,
        toggle: (key) =>
          setSelected((s) => {
            const next = new Set(s);
            if (next.has(key)) next.delete(key);
            else {
              next.add(key);
              for (const m of mates(key)) next.add(m.key);
            }
            return next;
          }),
        setMany: (keys, on) =>
          setSelected((s) => {
            const next = new Set(s);
            for (const k of keys) {
              if (on) next.add(k);
              else next.delete(k);
            }
            return next;
          }),
      }
    : undefined;

  const onPolicy: PolicyChange | undefined = canUpdate
    ? (u, policy) => {
        setMessage(null);
        api
          .setPolicy(u.key, policy)
          .then((r) =>
            setResult((res) =>
              res
                ? {
                    ...res,
                    items: res.items.map((i) =>
                      i.key === u.key
                        ? {
                            ...i,
                            policy: r.policy,
                            policy_note: r.policy_note,
                            policy_warning: r.policy_warning,
                          }
                        : i,
                    ),
                  }
                : res,
            ),
          )
          .catch((err) => setMessage(err instanceof ApiError ? err.message : "Could not save the policy."));
      }
    : undefined;

  function started(job: UpdateJob) {
    setJobs((js) => [job, ...js.filter((j) => j.id !== job.id)]);
    setSelected(new Set());
    setPreviewing(null);
    setRollbackFor(null);
  }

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
      if (err instanceof ApiError && err.status === 429)
        setMessage("Checked less than a minute ago. Try again shortly.");
      else setMessage(err instanceof ApiError ? err.message : "Could not start a check.");
    }
  }

  const items = result?.items ?? [];
  const fixed = items.filter((u) => u.cannot_update && u.status !== "current");
  const open = items.filter((u) => !(u.cannot_update && u.status !== "current"));
  const waiting = open.filter((u) => u.status === "update" || u.status === "untagged" || u.status === "newer");
  const major = open.filter((u) => u.status === "major");
  const failed = open.filter((u) => u.status === "unknown" || u.status === "unchecked");
  const current = items.filter((u) => u.status === "current");

  return (
    <main className="page updates-page">
      <h1 className="visually-hidden" tabIndex={-1}>
        Updates
      </h1>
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
                Checks only look: Ops asks each image's registry what its tag points to, anonymously. Nothing is pulled
                or changed until you tick containers, review the preview and confirm, unless a container's policy says
                otherwise. Add the label <code>ops.updates=off</code> to a container to skip it.
              </p>
              <details className="muted small policy-help">
                <summary>Policies: Manual only lists updates; Auto ones update by themselves. How policies work</summary>
                <p>
                  <strong>Manual</strong> (the default) only lists updates. <strong>Auto: patch</strong> updates by
                  itself when the container's tag names a version (such as 10.11) and that tag has a new image.{" "}
                  <strong>Auto: all</strong> also follows tags such as <code>latest</code>. Automatic updates run on the
                  primary hub after each check, only when a rollback copy can be kept, and appear in the history. They
                  never change a container's tag: moving to a newer tag is done in your deploy backend.
                </p>
              </details>
              {canUpdate && selected.size === 0 && (
                <p className="small">Tick containers below to update them from Ops.</p>
              )}
              {canUpdate && selected.size > 0 && (
                <div className="form-actions">
                  <button
                    className="button primary"
                    disabled={selected.size === 0 || jobRunning}
                    onClick={() => setPreviewing([...selected])}
                    title={jobRunning ? "Wait for the running update to finish." : undefined}
                  >
                    {`Update selected (${selected.size})…`}
                  </button>
                  <button className="button" onClick={() => setSelected(new Set())}>
                    Clear
                  </button>
                </div>
              )}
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
          <RunningJobs jobs={jobs} canUpdate={canUpdate} onRollback={setRollbackFor} />
          <Section
            title="Waiting"
            items={waiting}
            empty="Every checked container runs the newest image for its tag."
            onNotes={setNotesFor}
            selection={selection}
            onPolicy={onPolicy}
          />
          <Section
            title="Major versions available"
            items={major}
            onNotes={setNotesFor}
            selection={selection}
            onPolicy={onPolicy}
          />
          <Section
            title="Can't update from Ops"
            items={fixed}
            folded
            note="Pinned by digest, or not managed by your deploy backend. Update these in the deploy backend; for pinned images, the line to paste is shown."
            onNotes={setNotesFor}
            onPolicy={onPolicy}
          />
          <Section title="Couldn't check" items={failed} onNotes={setNotesFor} onPolicy={onPolicy} />
          <Section title="Up to date" items={current} onNotes={setNotesFor} onPolicy={onPolicy} />
        </>
      )}
      {notesFor && <NotesDialog item={notesFor} onClose={() => setNotesFor(null)} />}
      {previewing && (
        <PreviewDialog
          keys={previewing}
          info={result?.items ?? []}
          onClose={() => setPreviewing(null)}
          onStarted={started}
        />
      )}
      {rollbackFor && <RollbackDialog item={rollbackFor} onClose={() => setRollbackFor(null)} onStarted={started} />}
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

function StackNote({ node, stack, names }: { node: string; stack: string; names: string[] }) {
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
            Stack <strong>{stack}</strong> on {node} now updates one container at a time.{" "}
            <button className="link-button" onClick={() => change(true)}>
              Update it together again
            </button>
          </>
        ) : (
          <>
            Stack <strong>{stack}</strong> on {node} updates together: {names.join(", ")}. Every image is pulled first;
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

function PreviewDialog({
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
  const [items, setItems] = useState<PreviewItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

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
      onStarted(await api.applyUpdates(ready.map((i) => i.key)));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not start the update.");
      setBusy(false);
    }
  }

  return (
    <Modal title="Preview update" onClose={onClose}>
      <div className="preview">
        {!items && !error && <p className="muted">Asking each node's executor what it would run…</p>}
        {items && (
          <p className="muted small">
            Nothing has run yet. For each container, OpenMediaVault will pull the new image, then recreate just that
            service. Ops then waits up to 2 minutes for it to be running and healthy. If the image changed, the old one
            is kept so you can roll back.
          </p>
        )}
        {items && stackGroups(ready, info).map((g) => <StackNote key={`${g.node}/${g.stack}`} {...g} />)}
        {items?.map((i) => (
          <section key={i.key} className="preview-item" data-ok={i.ok}>
            <h3>
              {i.container ?? i.key}
              <span className="muted small"> on {i.node}</span>
            </h3>
            {i.ok ? (
              <>
                <p className="small">
                  Stack <strong>{i.stack}</strong>, service <strong>{i.service}</strong>
                </p>
                <pre className="job-output">{`${i.pull}\n${i.up}`}</pre>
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
function RunningJobs({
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
        <p className="muted small">
          Nothing running. Past updates, rollbacks and container actions are on the History page.
        </p>
      )}
    </section>
  );
}
