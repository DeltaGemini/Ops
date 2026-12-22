// SPDX-License-Identifier: AGPL-3.0-or-later
// The image cleanup report on the Updates page: images no container uses,
// per node, and the space removing them would free. Read-only: Ops never
// removes an image.
import { useCallback, useState } from "react";
import { api, ApiError } from "../api";
import { ago, bytes, day } from "../format";
import { useNodeName } from "../nodeNames";
import { useLatest } from "../polling";
import type { ImageReport, NodeImages, UnusedImage } from "../types";
import { ChevronIcon } from "./Icons";

/** "about 1.2 GB" when the daemon said what each image shares, "up to …" otherwise. */
export function reclaimText(n: NodeImages): string {
  if (!n.unused?.length) return "";
  if (n.sizes_exact) {
    return n.reclaim_max && n.reclaim_max > (n.reclaim_min ?? 0)
      ? `${bytes(n.reclaim_min)} to ${bytes(n.reclaim_max)}`
      : bytes(n.reclaim_min);
  }
  return `up to ${bytes(n.reclaim_max)}`;
}

/** One line per node: what was found, or why there is nothing to show. */
export function nodeSummary(n: NodeImages): string {
  if (!n.supported && n.read_at === null)
    return "This node's agent is too old to read images; update it to 0.43 or later.";
  if (n.read_at === null)
    return n.connected ? "Not read yet." : "Offline; its images are read when it's back and you open this page.";
  if (n.unused === undefined) return "";
  const count = n.unused.length;
  if (!count) return `All ${n.total} images are in use.`;
  const dangling = n.dangling ? ` (${n.dangling} untagged)` : "";
  return `${count} of ${n.total} images unused${dangling}; removing them frees ${reclaimText(n)}.`;
}

function ImageRow({ im }: { im: UnusedImage }) {
  return (
    <tr>
      <td>
        {im.tags.length ? (
          im.tags.map((t) => (
            <div key={t} className="image-tag">
              {t}
            </div>
          ))
        ) : (
          <span className="muted">untagged</span>
        )}
      </td>
      <td>
        <code>{im.id}</code>
      </td>
      <td title={im.shared_known && im.unique_size !== im.size ? `${bytes(im.size)} with shared layers` : undefined}>
        {bytes(im.unique_size)}
      </td>
      <td>{day(im.created)}</td>
    </tr>
  );
}

function ImageTable({ images, label }: { images: UnusedImage[]; label: string }) {
  return (
    <div className="table-wrap">
      <table className="table image-table" aria-label={label}>
        <thead>
          <tr>
            <th>Image</th>
            <th>ID</th>
            <th>Frees</th>
            <th>Created</th>
          </tr>
        </thead>
        <tbody>
          {images.map((im) => (
            <ImageRow key={im.id} im={im} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function NodeSection({ n }: { n: NodeImages }) {
  const nodeName = useNodeName();
  const stale = n.read_at !== null && !n.connected;
  return (
    <div className={`image-node${stale ? " stale" : ""}`}>
      <h3 className="image-node-title">
        {nodeName(n.node)}
        {n.read_at !== null && <span className="muted small"> · read {ago(n.read_at)}</span>}
      </h3>
      {n.error ? (
        <p className="banner" data-tone="warning" role="status">
          {n.error}
        </p>
      ) : (
        <p className="small">{nodeSummary(n)}</p>
      )}
      {!!n.unused?.length && <ImageTable images={n.unused} label={`Unused images on ${nodeName(n.node)}`} />}
      {!!n.rollback?.length && (
        <details className="small">
          <summary>
            Rollback copies kept by Ops ({n.rollback.length}, {bytes(n.rollback.reduce((s, i) => s + i.unique_size, 0))}
            )
          </summary>
          <p className="muted">
            The image each container ran before its last update from Ops, kept so the update can be rolled back.
            Removing one takes that rollback away.
          </p>
          <ImageTable images={n.rollback} label={`Rollback copies on ${nodeName(n.node)}`} />
        </details>
      )}
    </div>
  );
}

export function ImageCleanup() {
  const [open, setOpen] = useState(false);
  const [report, setReport] = useState<ImageReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const latest = useLatest();

  const refresh = useCallback(() => {
    setBusy(true);
    setMessage(null);
    latest(
      api.refreshImages().finally(() => setBusy(false)),
      setReport,
      (err) => setMessage(err instanceof ApiError ? err.message : "Could not read the image lists."),
    );
  }, [latest]);

  // Opening shows what the hub already has, then a fresh read from the nodes.
  function toggle() {
    if (!open) {
      api.images().then(
        (r) => setReport((cur) => cur ?? r),
        () => undefined,
      );
      refresh();
    }
    setOpen(!open);
  }

  const unused = report?.nodes.reduce((s, n) => s + (n.unused?.length ?? 0), 0) ?? 0;

  return (
    <section className="group">
      <div className="group-head">
        <h2 className="group-title">
          <button className="group-toggle" aria-expanded={open} onClick={toggle}>
            <span className="group-chevron">
              <ChevronIcon />
            </span>
            <span className="group-title-text">Image cleanup</span>
            {report && <span className="muted"> ({unused})</span>}
          </button>
        </h2>
        {open && (
          <button className="button" onClick={refresh} disabled={busy}>
            {busy ? "Reading…" : "Read again"}
          </button>
        )}
      </div>
      {open && (
        <div className="panel">
          <p className="muted small">
            Images that no container uses, stopped ones included. Ops only reports them and never removes an image. To
            free the space, run <code>docker image prune</code> on the node for untagged images, or remove single ones
            with <code>docker image rm</code>. <code>docker image prune -a</code> removes every unused image, Ops's
            rollback copies too.
          </p>
          {message && (
            <p className="banner" data-tone="warning" role="status">
              {message}
            </p>
          )}
          {report === null ? (
            <p className="muted">Reading…</p>
          ) : (
            report.nodes.map((n) => <NodeSection key={n.node} n={n} />)
          )}
        </div>
      )}
    </section>
  );
}
