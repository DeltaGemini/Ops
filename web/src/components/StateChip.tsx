// SPDX-License-Identifier: AGPL-3.0-or-later
// The state chip at the top right of container and node tiles: shows the
// current state in its colour and, when there is something to do, opens a
// small dropdown of actions (start, stop, restart; reboot, shut down, wake).
import { useEffect, useRef, useState, type ReactNode } from "react";
import type { Health } from "../layout";

export interface ChipAction {
  key: string;
  label: string;
  icon: ReactNode;
  disabled?: boolean;
  /** Why it's disabled, or what it does. */
  title?: string;
  onSelect: () => void;
}

interface Props {
  health: Health;
  label: string;
  /** The state in words, at the top of the dropdown. */
  summary?: string;
  actions?: ChipAction[];
  /** An action is running: the chip shows it and stays closed. */
  busy?: string | null;
  /** For screen readers, such as "Start, stop or restart shelfmark". */
  menuLabel?: string;
}

const Caret = () => (
  <svg
    className="state-chip-caret"
    viewBox="0 0 16 16"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
    strokeLinecap="round"
    strokeLinejoin="round"
    aria-hidden="true"
  >
    <path d="M4 6l4 4 4-4" />
  </svg>
);

export function StateChip({ health, label, summary, actions = [], busy = null, menuLabel }: Props) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !anchor.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
    };
  }, [open]);

  // Close the menu when an action starts (state adjusted while rendering,
  // so there is no extra render with the menu still open).
  const [wasBusy, setWasBusy] = useState(busy);
  if (busy !== wasBusy) {
    setWasBusy(busy);
    if (busy) setOpen(false);
  }

  if (busy) {
    return (
      <div className="state-chip-anchor">
        <span className="state-chip" data-health="warning" role="status">
          <span className="state-chip-spin" aria-hidden="true" />
          {busy}…
        </span>
      </div>
    );
  }

  if (!actions.length) {
    return (
      <div className="state-chip-anchor">
        <span className="state-chip" data-health={health}>
          <span className="state-chip-dot" aria-hidden="true" />
          {label}
        </span>
      </div>
    );
  }

  return (
    <div className="state-chip-anchor" ref={anchor}>
      <button
        className="state-chip"
        data-health={health}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={menuLabel ? `${label}. ${menuLabel}` : undefined}
        title={menuLabel}
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
          setOpen((o) => !o);
        }}
      >
        <span className="state-chip-dot" aria-hidden="true" />
        {label}
        <Caret />
      </button>
      {open && (
        <div className="state-chip-menu" role="menu">
          {summary && <p className="state-chip-summary">{summary}</p>}
          {actions.map((a) => (
            <button
              key={a.key}
              className="state-chip-item"
              role="menuitem"
              disabled={a.disabled}
              title={a.title}
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                setOpen(false);
                a.onSelect();
              }}
            >
              {a.icon}
              {a.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
