// SPDX-License-Identifier: AGPL-3.0-or-later
// A button that opens a small menu below it; closes on a click outside,
// on Escape, or when an item is chosen.
import { useEffect, useRef, useState, type ReactNode } from "react";

interface Props {
  /** The button's content (icon and/or text). */
  label: ReactNode;
  /** For screen readers and the tooltip. */
  title: string;
  className?: string;
  buttonClassName?: string;
  /** Items get a close() to call once chosen. */
  children: (close: () => void) => ReactNode;
}

export function DropMenu({ label, title, className, buttonClassName = "icon-button", children }: Props) {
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
  return (
    <div className={`menu-anchor${className ? ` ${className}` : ""}`} ref={anchor}>
      <button
        className={buttonClassName}
        aria-label={title}
        title={title}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        {label}
      </button>
      {open && (
        <div className="menu" role="menu">
          {children(() => setOpen(false))}
        </div>
      )}
    </div>
  );
}
