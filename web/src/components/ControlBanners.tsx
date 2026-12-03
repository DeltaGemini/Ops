// SPDX-License-Identifier: AGPL-3.0-or-later
// Who is in control: the standby's Take over, and the primary's Take control back.
import { useState } from "react";
import { api, ApiError } from "../api";
import { ago, clock } from "../format";
import type { HubInfo } from "../types";
import { Modal } from "./Modal";

/** Banners for a takeover in progress; null when control is normal. */
export function TakeoverBanner({ hub }: { hub: HubInfo }) {
  const [dialog, setDialog] = useState(false);
  const c = hub.control;
  if (!c) return null;
  const other = c.other ?? "the other hub";

  if (c.event === "took_over" && c.role === "primary") {
    const back = hub.primary?.reachable;
    return (
      <div className="banner" data-tone="critical" role="status">
        This standby took over from {other} at {c.at ? clock(c.at) : "?"} (term {c.term}) and makes the changes now.{" "}
        {back
          ? `The other hub, ${other}, is back, read-only, and gets a copy of this hub's setup and update history at every check-in.`
          : `The other hub, ${other}, can't be reached; when it's back it becomes read-only and gets a copy of this hub's setup.`}{" "}
        To hand control back, log in to {other} and choose Take control back.
        {(c.jobs_during ?? 0) > 0 && (
          <span className="banner-detail">
            {c.jobs_during} update job{c.jobs_during === 1 ? " has" : "s have"} run here since the takeover.
          </span>
        )}
      </div>
    );
  }

  if (c.event === "superseded") {
    return (
      <>
        <div className="banner" data-tone="critical" role="status">
          <span>
            {other} took over at {c.took_over_at ? clock(c.took_over_at) : "?"} (term {c.term}). This hub is read-only
            until you take control back.{" "}
            {c.copied_at
              ? `Last copy of ${other}'s setup and update history: ${ago(c.copied_at)}.`
              : `No copy from ${other} yet.`}
            {(c.jobs_during ?? 0) > 0 &&
              ` ${c.jobs_during} update job${c.jobs_during === 1 ? "" : "s"} ran on ${other} during the takeover; they're listed on the Updates page.`}
          </span>
          <span>
            <button className="button" onClick={() => setDialog(true)}>
              Take control back…
            </button>
          </span>
        </div>
        {dialog && <HandBackDialog hub={hub} onClose={() => setDialog(false)} />}
      </>
    );
  }
  return null;
}

/** The Take over button for a standby that isn't in control. */
export function TakeOverButton({ hub }: { hub: HubInfo }) {
  const [dialog, setDialog] = useState(false);
  if (hub.control?.configured_role !== "standby" || hub.writable) return null;
  return (
    <>
      <button className="button" onClick={() => setDialog(true)}>
        Take over…
      </button>
      {dialog && <TakeOverDialog hub={hub} onClose={() => setDialog(false)} />}
    </>
  );
}

function useAction(run: () => Promise<unknown>) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function go() {
    setBusy(true);
    setError(null);
    try {
      await run();
      window.location.reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "That didn't work; try again.");
      setBusy(false);
    }
  }
  return { busy, error, go };
}

function TakeOverDialog({ hub, onClose }: { hub: HubInfo; onClose: () => void }) {
  const { busy, error, go } = useAction(() => api.takeOver());
  const primary = hub.primary?.name ?? "the primary";
  const reachable = hub.primary?.reachable ?? false;
  return (
    <Modal title="Take over" onClose={onClose}>
      <p>
        <strong>{hub.name}</strong> becomes the hub in control: it runs update checks, automatic updates and the
        changes you make, and sends every alert. Its term goes up by one, so executors refuse commands from{" "}
        {primary} from now on.
      </p>
      {reachable ? (
        <p className="banner" data-tone="warning" role="status">
          {primary} is still checking in. Taking over makes it read-only at its next check-in. Only do this if you mean
          to move control away from a working primary.
        </p>
      ) : (
        <p className="muted small">
          {hub.primary?.name ?? "The primary"} isn't reachable
          {hub.primary?.last_checkin_at ? ` (last check-in ${ago(hub.primary.last_checkin_at)})` : ""}.
        </p>
      )}
      <p className="muted small">
        Nothing is handed back by itself. When {primary} is back it becomes read-only and gets a copy of this hub's
        setup and update history; you take control back on {primary} when you choose.
      </p>
      {error && (
        <p className="banner" data-tone="warning" role="status">
          {error}
        </p>
      )}
      <div className="form-actions">
        <button className="button primary" disabled={busy} onClick={go}>
          Take over
        </button>
        <button className="button" onClick={onClose}>
          Cancel
        </button>
      </div>
    </Modal>
  );
}

function HandBackDialog({ hub, onClose }: { hub: HubInfo; onClose: () => void }) {
  const { busy, error, go } = useAction(() => api.handBack());
  const c = hub.control!;
  const other = c.other ?? "the standby";
  const otherUp = (hub.standbys ?? []).some((s) => (s.name === c.other || s.peer === c.other) && s.online);
  return (
    <Modal title="Take control back" onClose={onClose}>
      <p>
        <strong>{hub.name}</strong> becomes the hub in control again with a new term. {other} returns to standby at its
        next check-in and copies this hub's setup again.
      </p>
      {otherUp ? (
        <p className="muted small">
          {other} is checking in, and this hub has its setup and update history
          {c.copied_at ? ` from ${ago(c.copied_at)}` : ""}.
        </p>
      ) : (
        <p className="banner" data-tone="warning" role="status">
          {other} isn't checking in right now.{" "}
          {c.copied_at
            ? `Changes made on ${other} after the last copy (${ago(c.copied_at)}) aren't here and will be lost.`
            : `This hub has no copy of ${other}'s setup: changes made on ${other} during the takeover will be lost.`}
        </p>
      )}
      {error && (
        <p className="banner" data-tone="warning" role="status">
          {error}
        </p>
      )}
      <div className="form-actions">
        <button className="button primary" disabled={busy} onClick={go}>
          Take control back
        </button>
        <button className="button" onClick={onClose}>
          Cancel
        </button>
      </div>
    </Modal>
  );
}
