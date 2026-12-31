// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { useLatest, usePoll } from "../polling";
import { ago, checkProgress, duration, inTime } from "../format";
import type { Dashboard, JobItem, UpdateItem, UpdateJob, UpdatesResponse } from "../types";
import { RollbackDialog } from "./History";
import { ImageCleanup } from "./ImageCleanup";
import { NotesDialog, PreviewDialog, RunningJobs } from "./UpdateDialogs";
import { AutoWait } from "./AutoWait";
import { AutoWindow } from "./AutoWindow";
import { Section, type PolicyChange, type Selection } from "./UpdatesTable";

interface Props {
  data: Dashboard;
}

const POLL_MS = 3_000;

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
  return s.next_at ? `${every}; next ${inTime(s.next_at)}.` : `${every}.`;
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

  const latestJobs = useLatest();
  const loadJobs = useCallback(() => {
    latestJobs(api.updateJobs(), (r) => setJobs(r.jobs));
  }, [latestJobs]);
  useEffect(loadJobs, [loadJobs]);
  const jobRunning = jobs.some((j) => j.status === "running");
  usePoll(loadJobs, POLL_MS, jobRunning);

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

  const latestResult = useLatest();
  const load = useCallback(() => {
    latestResult(api.updates(), setResult, () => setMessage("Could not load update results."));
  }, [latestResult]);

  const onPolicy: PolicyChange | undefined = canUpdate
    ? (u, policy) => {
        setMessage(null);
        api
          .setPolicy(u.key, policy)
          .then((r) => {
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
            );
            load(); // whether it now waits or is held
          })
          .catch((err) => setMessage(err instanceof ApiError ? err.message : "Could not save the policy."));
      }
    : undefined;

  function started(job: UpdateJob) {
    setJobs((js) => [job, ...js.filter((j) => j.id !== job.id)]);
    setSelected(new Set());
    setPreviewing(null);
    setRollbackFor(null);
  }

  useEffect(load, [load, data.generated_at]);

  const running = result?.summary.running ?? false;
  usePoll(load, POLL_MS, running);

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
  const waiting = open.filter((u) => u.status === "update" || u.status === "untagged");
  const newer = open.filter((u) => u.status === "newer");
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
              {running ? `Checking${checkProgress(result?.summary.progress)}…` : "Check now"}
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
                  ? `Checking registries now${checkProgress(result.summary.progress)}…`
                  : result.summary.checked_at
                    ? `Last checked ${ago(result.summary.checked_at)}${
                        result.summary.duration != null ? ` (took ${result.summary.duration} s)` : ""
                      }.`
                    : "Not checked yet."}{" "}
                {scheduleText(result, standby)}
              </p>
              <details className="muted small policy-help">
                <summary>How this works</summary>
                <p>
                  Checks only look: Ops asks each image's registry what its tag points to, anonymously. Nothing is
                  pulled or changed until you tick containers, review the preview and confirm, unless a container's
                  policy says otherwise. Add the label <code>ops.updates=off</code> to a container to skip it.
                </p>
                <p>
                  <strong>Manual</strong> (the default) only lists updates. <strong>Auto: patch</strong> updates by
                  itself when the container's tag names a version (such as 10.11) and that tag has a new image.{" "}
                  <strong>Auto: all</strong> also follows tags such as <code>latest</code>. Automatic updates run on the
                  primary hub after each check (or, with a time window, once it opens), only when a rollback copy can be kept and the node isn't snoozed, and appear in the history. They
                  never change a container's tag: moving to a newer tag is done in your deploy backend.
                </p>
                <p>
                  <strong>Before an automatic update</strong>, a new image waits, so a bad release has time to be
                  noticed. It is held for you when it is a new major version, its release notes mention breaking changes,
                  or it adds critical vulnerabilities. A fix for a vulnerability attackers are known to use doesn't
                  wait; a fix for another critical one waits 1 day. None of this proves an update is safe. If a container
                  doesn't come back healthy, Ops puts the previous image back, but not data the new version changed.
                </p>
              </details>
              {!standby && (
                <AutoWindow
                  key={`${result.auto_window?.start}-${result.auto_window?.end}`}
                  value={result.auto_window ?? null}
                  editable={canUpdate}
                  onSaved={(w) => setResult((r) => (r ? { ...r, auto_window: w } : r))}
                />
              )}
              {!standby && result.auto_wait !== undefined && (
                <AutoWait
                  value={result.auto_wait}
                  editable={canUpdate}
                  onSaved={(auto_wait) => {
                    setResult((r) => (r ? { ...r, auto_wait } : r));
                    load();
                  }}
                />
              )}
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
            title="Newer tags available"
            items={newer}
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
      <ImageCleanup />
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
