// SPDX-License-Identifier: AGPL-3.0-or-later
/** The Updates page's table: one section per node, rows with policy and pin details. */
import { useEffect, useRef, useState } from "react";
import { POLICY_HELP, POLICY_NAMES } from "../jobs";
import { useNodeName } from "../nodeNames";
import type { UpdateItem, UpdatePolicy } from "../types";
import { AppIcon } from "./AppIcon";
import { ChevronIcon } from "./Icons";
import { updateBadge, updateText } from "./Tiles";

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

export interface Selection {
  selected: Set<string>;
  /** Ticking a container also ticks the rest of its stack that has updates. */
  toggle: (key: string) => void;
  /** Other containers in its stack that tick with it. */
  mates: (key: string) => UpdateItem[];
  setMany: (keys: string[], on: boolean) => void;
}

/** Changes a container's update policy; absent on a standby. */
export type PolicyChange = (u: UpdateItem, policy: UpdatePolicy) => void;

const POLICIES: UpdatePolicy[] = ["manual", "auto-patch", "auto-all"];

function PolicyCell({ u, onPolicy }: { u: UpdateItem; onPolicy?: PolicyChange }) {
  const nodeName = useNodeName();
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
          aria-label={`Update policy for ${u.container} on ${nodeName(u.node)}`}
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
  const nodeName = useNodeName();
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
              aria-label={`Update ${u.container} on ${nodeName(u.node)}`}
              title={`Update ${u.container}`}
              checked={selection.selected.has(u.key)}
              onChange={() => selection.toggle(u.key)}
            />
          )}
          {selection && u.blocked && <span className="updates-select updates-select-none" aria-hidden="true" />}
          <AppIcon icon={u.icon ?? null} label={u.container} small />
          <span>
            <strong>{u.container}</strong>
            <span className="muted small"> on {nodeName(u.node)}</span>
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
            {u.pin ? null : " · "}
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
        {u.safety && (
          <span
            className="updates-safety small"
            data-tone={u.safety.urgent ? "critical" : u.safety.state === "held" ? "warning" : undefined}
          >
            {u.safety.text}
          </span>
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

export function Section({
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
      {closed ? null : note && <p className="panel muted small updates-section-note">{note}</p>}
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
