// SPDX-License-Identifier: AGPL-3.0-or-later
/** Dashboard choices kept in this browser: phone details, Problems only, collapsed sections. */
import { useState } from "react";

const DETAILS_KEY = "ops.phone-details";
export const PROBLEMS_KEY = "ops.problems-only";

/** An on/off choice remembered per browser. */
export function useStoredFlag(key: string): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(() => {
    try {
      return window.localStorage.getItem(key) === "1";
    } catch {
      return false;
    }
  });
  return [
    on,
    (next: boolean) => {
      setOn(next);
      try {
        window.localStorage.setItem(key, next ? "1" : "0");
      } catch {
        /* private mode: just for this visit */
      }
    },
  ];
}

/** On a phone, container tiles show only their name, state and updates
 * unless the owner asks for details; remembered per browser. */
export function usePhoneDetails(): [boolean, (on: boolean) => void] {
  return useStoredFlag(DETAILS_KEY);
}

/** Which sections are collapsed is kept in this browser, so it survives
 * reloads and new sessions without needing the right to edit the layout. */
const COLLAPSED_KEY = "ops.collapsed-sections";

export function loadCollapsed(): Set<string> {
  try {
    const raw = JSON.parse(window.localStorage.getItem(COLLAPSED_KEY) ?? "[]");
    return new Set(Array.isArray(raw) ? raw.filter((x): x is string => typeof x === "string") : []);
  } catch {
    return new Set();
  }
}

export function saveCollapsed(ids: Set<string>) {
  try {
    window.localStorage.setItem(COLLAPSED_KEY, JSON.stringify([...ids]));
  } catch {
    // Storage may be off (private browsing); collapsing still works for now.
  }
}
