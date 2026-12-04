// SPDX-License-Identifier: AGPL-3.0-or-later
// Live tiles: quick readings from the hub's live stream, laid over the
// stored metrics while the dashboard is open.
import { useEffect, useState } from "react";
import type { Dashboard, Metrics } from "./types";

export type LiveReadings = Record<string, Metrics>;

/** A reading older than this is ignored (the node went quiet). */
export const LIVE_STALE_S = 30;

/** The dashboard with each online node's newest live reading in place of
 * its stored one, and its tile temperature taken from the same sensor. */
export function overlay(data: Dashboard | null, live: LiveReadings, now = Date.now() / 1000): Dashboard | null {
  if (!data) return data;
  let changed = false;
  const nodes = data.nodes.map((n) => {
    const m = live[n.name];
    if (!m || !n.online || now - m.collected_at > LIVE_STALE_S) return n;
    if (n.metrics_at && m.collected_at <= n.metrics_at) return n;
    changed = true;
    const sensor = n.temp ? m.temps.find((t) => t.label === n.temp?.label) : undefined;
    return {
      ...n,
      metrics: { ...(n.metrics ?? {}), ...m },
      metrics_at: m.collected_at,
      temp: n.temp && sensor ? { ...n.temp, value: sensor.value } : n.temp,
    };
  });
  return changed ? { ...data, nodes } : data;
}

/** Opens the live stream while `on` and the page is visible. */
export function useLive(on: boolean): LiveReadings {
  const [live, setLive] = useState<LiveReadings>({});
  const [visible, setVisible] = useState(() => document.visibilityState !== "hidden");
  useEffect(() => {
    const onVis = () => setVisible(document.visibilityState !== "hidden");
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, []);
  useEffect(() => {
    if (!on || !visible || typeof EventSource === "undefined") return;
    const es = new EventSource("/api/v1/live");
    es.addEventListener("live", (e) => {
      try {
        const { node, metrics } = JSON.parse((e as MessageEvent).data) as { node: string; metrics: Metrics };
        setLive((l) => ({ ...l, [node]: metrics }));
      } catch {
        // ignore a malformed event
      }
    });
    // The browser reconnects by itself; a 404 (live tiles off) closes it.
    es.onerror = () => {
      if (es.readyState === EventSource.CLOSED) setLive({});
    };
    return () => es.close();
  }, [on, visible]);
  return live;
}
