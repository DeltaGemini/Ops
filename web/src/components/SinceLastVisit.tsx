// SPDX-License-Identifier: AGPL-3.0-or-later
/** "Since your last visit": what changed while the dashboard was closed. */
import { useEffect, useState } from "react";
import { api } from "../api";
import { ago, clock, when } from "../format";
import type { TimelineEvent } from "../types";
import { markVisit, readLastVisit, timelineSummary, wasAway } from "../visits";

const SHOWN = 4;

export function SinceLastVisit({ shown }: { /** Only on the dashboard view. */ shown: boolean }) {
  // Read once per page load: the visit being looked at stays put.
  const [since] = useState(() => readLastVisit());
  const [events, setEvents] = useState<TimelineEvent[] | null>(null);
  const [all, setAll] = useState(false);
  const [dismissed, setDismissed] = useState(false);

  useEffect(() => {
    if (since === null) markVisit();
    const hidden = () => {
      if (document.visibilityState === "hidden") markVisit();
    };
    const leave = () => markVisit();
    document.addEventListener("visibilitychange", hidden);
    window.addEventListener("pagehide", leave);
    return () => {
      document.removeEventListener("visibilitychange", hidden);
      window.removeEventListener("pagehide", leave);
    };
  }, [since]);

  useEffect(() => {
    if (!wasAway(since)) return;
    api
      .timeline(since)
      .then((r) => setEvents(r.events))
      .catch(() => setEvents([]));
  }, [since]);

  if (!shown || dismissed || since === null || !events || events.length === 0) return null;
  const list = all ? events : events.slice(0, SHOWN);
  return (
    <div className="page page-notice">
      <section className="panel since-visit" aria-labelledby="since-visit-title">
        <div className="since-visit-head">
          <h2 id="since-visit-title">Since your last visit</h2>
          <span className="muted small" title={clock(since)}>
            {ago(since)}
          </span>
          <button
            className="link-button small"
            onClick={() => {
              markVisit();
              setDismissed(true);
            }}
          >
            Dismiss
          </button>
        </div>
        <p className="small">{timelineSummary(events)}</p>
        <ul className="timeline">
          {list.map((e, i) => (
            <li key={`${e.at}-${i}`} data-tone={e.tone}>
              <time className="muted small" dateTime={new Date(e.at * 1000).toISOString()} title={clock(e.at)}>
                {when(e.at)}
              </time>
              <span>
                <strong>{e.title}</strong>
                {e.detail && <span className="muted small"> · {e.detail}</span>}
              </span>
            </li>
          ))}
        </ul>
        {events.length > SHOWN && (
          <button className="link-button small" aria-expanded={all} onClick={() => setAll((v) => !v)}>
            {all ? "Show fewer" : `Show all ${events.length}`}
          </button>
        )}
      </section>
    </div>
  );
}
