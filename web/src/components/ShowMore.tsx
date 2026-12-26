// SPDX-License-Identifier: AGPL-3.0-or-later
import { useId, useState, type ReactNode } from "react";

/** Technical detail (commands, their output) kept out of the way until asked for. */
export function ShowMore({ what, children }: { what: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const label = open ? "Show Less" : "Show More";
  return (
    <div className="show-more">
      <button
        type="button"
        className="link-button"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={`${label}: ${what}`}
        onClick={() => setOpen((o) => !o)}
      >
        {label}
      </button>
      {open && <div id={id}>{children}</div>}
    </div>
  );
}
