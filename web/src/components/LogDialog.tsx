// SPDX-License-Identifier: AGPL-3.0-or-later
// The last lines of one container's log, read from its agent when asked.
// Nothing is stored: closing the dialog forgets them.
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api";
import { clock } from "../format";
import { useNodeName } from "../nodeNames";
import { useLoad, usePoll } from "../polling";
import type { LogLine, LogTail } from "../types";
import { Modal } from "./Modal";

const SIZES = [100, 200, 500, 1000];
const FOLLOW_MS = 5_000;

/** "10:00:01" from Docker's RFC 3339 timestamp, in the browser's time
 * zone, with the date in front when it isn't today. */
export function lineTime(time?: string, now = new Date()): string {
  if (!time) return "";
  const t = Date.parse(time);
  if (Number.isNaN(t)) return "";
  const d = new Date(t);
  const hms = d.toLocaleTimeString(undefined, { hour12: false });
  return d.toDateString() === now.toDateString()
    ? hms
    : `${d.toLocaleDateString(undefined, { day: "numeric", month: "short" })} ${hms}`;
}

/** Lines that contain the filter text, ignoring case. */
export function filterLines(lines: LogLine[], filter: string): LogLine[] {
  const f = filter.trim().toLowerCase();
  return f ? lines.filter((l) => l.text.toLowerCase().includes(f)) : lines;
}

export function LogDialog({
  node,
  container,
  title,
  onClose,
}: {
  node: string;
  container: string;
  title: string;
  onClose: () => void;
}) {
  const nodeName = useNodeName();
  const [lines, setLines] = useState(200);
  const [tail, setTail] = useState<LogTail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [follow, setFollow] = useState(false);
  const [filter, setFilter] = useState("");
  const box = useRef<HTMLPreElement>(null);
  const atBottom = useRef(true);

  const load = useCallback(() => {
    setBusy(true);
    api
      .containerLogs(node, container, lines)
      .then((t) => {
        setTail(t);
        setError(null);
      })
      .catch((err) => {
        setError(err instanceof ApiError ? err.message : "Could not read the log.");
        setFollow(false);
      })
      .finally(() => setBusy(false));
  }, [node, container, lines]);

  useLoad(load);
  usePoll(load, FOLLOW_MS, follow && !busy);

  // Stay at the newest line, unless someone scrolled up to read.
  useEffect(() => {
    const el = box.current;
    if (el && atBottom.current) el.scrollTop = el.scrollHeight;
  }, [tail]);

  const shown = tail ? filterLines(tail.lines, filter) : [];

  return (
    <Modal title={`Log: ${title}`} onClose={onClose} wide>
      <div className="log-toolbar">
        <label className="small">
          Lines{" "}
          <select value={lines} onChange={(e) => setLines(Number(e.target.value))}>
            {SIZES.map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        <input
          type="search"
          className="log-filter"
          placeholder="Filter"
          aria-label="Show only lines containing"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
        <label className="small">
          <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> Follow
        </label>
        <button className="button" onClick={load} disabled={busy}>
          {busy ? "Reading…" : "Read again"}
        </button>
      </div>
      {error && (
        <p className="banner" data-tone="warning" role="status">
          {error}
        </p>
      )}
      {tail && (
        <>
          <pre
            ref={box}
            className="log-lines"
            tabIndex={0}
            aria-label={`Last ${tail.lines.length} log lines of ${container} on ${nodeName(node)}`}
            onScroll={(e) => {
              const el = e.currentTarget;
              atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
            }}
          >
            {shown.length === 0 ? (
              <span className="muted">{tail.lines.length ? "No line matches the filter." : "The log is empty."}</span>
            ) : (
              shown.map((l, i) => (
                <div key={i} className="log-line" data-stream={l.stream || undefined}>
                  {l.time && <span className="log-time">{lineTime(l.time)} </span>}
                  {l.text}
                </div>
              ))
            )}
          </pre>
          <p className="muted small">
            {container} on {nodeName(node)}, read {clock(tail.read_at)}
            {tail.truncated ? "; the oldest lines were left out to keep the answer small" : ""}. Lines in the error
            stream are marked. Read from the node just now and not stored by Ops.
          </p>
        </>
      )}
      {!tail && !error && <p className="muted">Reading…</p>}
    </Modal>
  );
}
