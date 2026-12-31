// SPDX-License-Identifier: AGPL-3.0-or-later
// The history of updates, rollbacks and container actions (start, stop,
// restart), on a page of its own.
import { useCallback, useEffect, useState, type CSSProperties } from "react";
import { api, ApiError } from "../api";
import { useLatest, usePoll } from "../polling";
import { clock, when } from "../format";
import {
  canRollback,
  isControl,
  itemProgress,
  itemText,
  jobProgress,
  jobStatusText,
  jobTitle,
  shortId,
  stepName,
  type Progress,
} from "../jobs";
import { useNodeName } from "../nodeNames";
import type { Dashboard, JobItem, UpdateJob } from "../types";
import { Modal } from "./Modal";
import { ShowMore } from "./ShowMore";

const POLL_MS = 3_000;
const PAGE = 25;

type Filter = "all" | "updates" | "containers" | "attention";

const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "updates", label: "Updates and rollbacks" },
  { id: "containers", label: "Start, stop, restart" },
  { id: "attention", label: "Needs attention" },
];

export function filterJobs(jobs: UpdateJob[], filter: Filter): UpdateJob[] {
  switch (filter) {
    case "updates":
      return jobs.filter((j) => !isControl(j.kind));
    case "containers":
      return jobs.filter((j) => isControl(j.kind));
    case "attention":
      return jobs.filter((j) => j.status !== "done" && j.status !== "running" && j.status !== "skipped");
    default:
      return jobs;
  }
}

export function HistoryPage({ data }: { data: Dashboard }) {
  const [jobs, setJobs] = useState<UpdateJob[] | null>(null);
  const [limit, setLimit] = useState(PAGE);
  const [filter, setFilter] = useState<Filter>("all");
  const [error, setError] = useState<string | null>(null);
  const [rollbackFor, setRollbackFor] = useState<JobItem | null>(null);
  const canUpdate = data.hub.writable && data.hub.role === "primary";

  const latest = useLatest();
  const load = useCallback(() => {
    latest(
      api.updateJobs(limit),
      (r) => {
        setJobs(r.jobs);
        setError(null);
      },
      (err) => setError(err instanceof ApiError ? err.message : "Could not load the history."),
    );
  }, [limit, latest]);
  useEffect(load, [load, data.generated_at]);
  const running = (jobs ?? []).some((j) => j.status === "running");
  usePoll(load, POLL_MS, running);

  const shown = filterJobs(jobs ?? [], filter);
  return (
    <main className="page history-page">
      <h1 className="visually-hidden" tabIndex={-1}>
        History
      </h1>
      <section className="group">
        <div className="group-head">
          <h2 className="group-title">History</h2>
        </div>
        <div className="panel">
          <p className="muted small">
            Every update, rollback, start, stop and restart Ops ran, newest first. Each node's executor also keeps its
            own audit log, which no hub can change.
          </p>
          <div className="segmented" role="group" aria-label="Show">
            {FILTERS.map((f) => (
              <button key={f.id} aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}>
                {f.label}
              </button>
            ))}
          </div>
          {error && (
            <p className="banner" data-tone="warning" role="status">
              {error}
            </p>
          )}
        </div>
      </section>
      {jobs === null ? (
        <p className="muted">Loading…</p>
      ) : shown.length === 0 ? (
        <div className="empty">
          <p>{jobs.length ? "Nothing matches this filter." : "Nothing has run yet."}</p>
        </div>
      ) : (
        <JobList jobs={shown} canUpdate={canUpdate} onRollback={setRollbackFor} />
      )}
      {jobs !== null && jobs.length >= limit && limit < 200 && (
        <div className="form-actions">
          <button className="button" onClick={() => setLimit((n) => Math.min(n + PAGE * 2, 200))}>
            Show older
          </button>
        </div>
      )}
      {rollbackFor && (
        <RollbackDialog
          item={rollbackFor}
          onClose={() => setRollbackFor(null)}
          onStarted={(job) => {
            setRollbackFor(null);
            setJobs((js) => [job, ...(js ?? []).filter((j) => j.id !== job.id)]);
          }}
        />
      )}
    </main>
  );
}

/** A meter for a job or one of its items; themes style it like other bars. */
function ProgressBar({ progress, label, big }: { progress: Progress; label: string; big?: boolean }) {
  const level = progress.state === "failed" ? "critical" : progress.state === "skipped" ? "skipped" : "healthy";
  return (
    <div
      className={`bar job-bar${big ? " job-bar-big" : ""}`}
      data-level={level}
      data-state={progress.state}
      role="progressbar"
      aria-label={`Progress: ${label}`}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={progress.percent}
      style={{ "--fill": `${progress.percent}%` } as CSSProperties}
    />
  );
}

function JobBar({ job }: { job: UpdateJob }) {
  const p = jobProgress(job);
  return (
    <div className="job-progress">
      <ProgressBar progress={{ percent: p.percent, state: "active" }} label={jobTitle(job)} big />
      <span className="muted small">
        {p.finished} of {p.total} finished · {p.percent} %
      </span>
    </div>
  );
}

/** A list of jobs with their items and steps. */
export function JobList({
  jobs,
  canUpdate,
  onRollback,
}: {
  jobs: UpdateJob[];
  canUpdate: boolean;
  onRollback: (item: JobItem) => void;
}) {
  const nodeName = useNodeName();
  return (
      <div className="jobs">
        {jobs.map((job) => (
          <article key={job.id} className="panel job" data-status={job.status}>
            <header className="job-head">
              <strong>{jobTitle(job)}</strong>
              <span className="job-status" data-status={job.status}>
                {jobStatusText(job)}
              </span>
              <time className="muted small" title={clock(job.created_at)}>
                {when(job.created_at)}
              </time>
            </header>
            {job.status === "running" && <JobBar job={job} />}
            <ul className="job-items">
              {job.items.map((item) => (
                <li key={item.key} data-status={item.status}>
                  <div>
                    <strong>{item.container}</strong>
                    <span className="muted small"> on {nodeName(item.node)}</span>
                    {item.group && <span className="muted small"> · stack {item.group}</span>}
                    {": "}
                    {itemText(item, job.kind)}
                    {item.why && <span className="muted small"> {item.why}</span>}
                    {canUpdate && canRollback(job, item) && (
                      <>
                        {" "}
                        <button className="link-button" onClick={() => onRollback(item)}>
                          Roll back
                        </button>
                      </>
                    )}
                  </div>
                  {job.status === "running" && <ProgressBar progress={itemProgress(item, job.kind)} label={`${item.container} on ${nodeName(item.node)}`} />}
                  {item.steps.length > 0 && (
                    <details className="job-steps">
                      <summary className="small">Steps</summary>
                      <ol>
                        {item.steps.map((s, i) => (
                          <li key={i} data-status={s.status}>
                            {stepName(s)}: {s.status}
                            {s.image_before && s.image_after && s.image_before !== s.image_after && (
                              <span className="muted small">
                                {" "}
                                (image {shortId(s.image_before)} → {shortId(s.image_after)})
                              </span>
                            )}
                            {s.error && <span> — {s.error}</span>}
                            {s.output && (
                              <ShowMore what={`output of ${stepName(s)} for ${item.container}`}>
                                <pre className="job-output">{s.output}</pre>
                              </ShowMore>
                            )}
                          </li>
                        ))}
                      </ol>
                    </details>
                  )}
                </li>
              ))}
            </ul>
          </article>
        ))}
      </div>
  );
}

export function RollbackDialog({
  item,
  onClose,
  onStarted,
}: {
  item: JobItem;
  onClose: () => void;
  onStarted: (job: UpdateJob) => void;
}) {
  const nodeName = useNodeName();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const pull = item.steps.find((s) => s.command === "pull_image");

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      onStarted(await api.rollback(item.key));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not start the rollback.");
      setBusy(false);
    }
  }

  return (
    <Modal title={`Roll back ${item.container}`} onClose={onClose}>
      <p>
        Put <strong>{item.container}</strong> on {nodeName(item.node)} back on the image it ran before its last update
        {pull?.image_before ? ` (${shortId(pull.image_before)})` : ""}, then recreate just that service.
      </p>
      <p className="muted small">
        Data the newer version already changed (for example a database it migrated) is not rolled back.
      </p>
      {error && (
        <p className="banner" data-tone="warning" role="status">
          {error}
        </p>
      )}
      <div className="form-actions">
        <button className="button primary" disabled={busy} onClick={confirm}>
          Roll back
        </button>
        <button className="button" onClick={onClose}>
          Cancel
        </button>
      </div>
    </Modal>
  );
}
