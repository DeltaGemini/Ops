// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useRef, useState } from "react";

/** Runs requests so that only the latest one's answer is used: an older
 *  request that finishes after a newer one (a slow poll, or a filter changed
 *  meanwhile) is ignored instead of overwriting newer data. */
export type Latest = <T>(request: Promise<T>, onDone: (value: T) => void, onError?: (err: unknown) => void) => void;

export function latestOnly(): Latest {
  let seq = 0;
  return (request, onDone, onError) => {
    const n = ++seq;
    request.then(
      (value) => {
        if (n === seq) onDone(value);
      },
      (err) => {
        if (n === seq) onError?.(err);
      },
    );
  };
}

export function useLatest(): Latest {
  const [latest] = useState(latestOnly);
  return latest;
}

/** Loads data from the hub when the component appears, and again whenever
 *  `load` changes (a new useCallback because what it asks for changed).
 *  `load` updates state from the hub's answer: this keeps the component in
 *  step with the hub, the one thing an effect is for. */
export function useLoad(load: () => unknown): void {
  useEffect(() => {
    void load();
  }, [load]);
}

/** Calls `fn` every `ms` while `enabled`, skipping turns while the page is
 *  hidden (a background tab costs the hub nothing) and catching up as soon
 *  as it is shown again. */
export function usePoll(fn: () => void, ms: number, enabled = true): void {
  const latest = useRef(fn);
  useEffect(() => {
    latest.current = fn;
  });
  useEffect(() => {
    if (!enabled) return;
    const tick = () => {
      if (!document.hidden) latest.current();
    };
    const t = window.setInterval(tick, ms);
    const shown = () => {
      if (!document.hidden) latest.current();
    };
    document.addEventListener("visibilitychange", shown);
    return () => {
      window.clearInterval(t);
      document.removeEventListener("visibilitychange", shown);
    };
  }, [ms, enabled]);
}
