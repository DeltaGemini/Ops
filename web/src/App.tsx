// SPDX-License-Identifier: AGPL-3.0-or-later
import { staleVersion, WEB_VERSION } from "./version";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { SinceLastVisit } from "./components/SinceLastVisit";
import { useLoad, usePoll } from "./polling";
import { api, ApiError } from "./api";
import { ActionsPage } from "./components/ActionsPage";
import { AlertsPage } from "./components/AlertsPage";
import { Dashboard } from "./components/Dashboard";
import { Header } from "./components/Header";
import { AppBackground, BackgroundDialog } from "./components/Background";
import { HistoryPage } from "./components/History";
import { Login } from "./components/Login";
import { UpdatesPage } from "./components/UpdatesPage";
import { overlay, useLive } from "./live";
import { NodeNames, nodeNames } from "./nodeNames";
import { applyDensity, applyTheme } from "./theme";
import type { Dashboard as DashboardData, Density, HubInfo, Layout, Theme } from "./types";

const REFRESH_MS = 10_000;

type Status = "loading" | "login" | "ready" | "error";
type View = "dashboard" | "alerts" | "updates" | "history" | "actions";

function viewFromHash(): View {
  if (window.location.hash === "#/alerts") return "alerts";
  if (window.location.hash === "#/updates") return "updates";
  if (window.location.hash === "#/actions") return "actions";
  if (window.location.hash === "#/history") return "history";
  return "dashboard";
}

export function App() {
  const [status, setStatus] = useState<Status>("loading");
  const [hub, setHub] = useState<HubInfo | null>(null);
  const [data, setData] = useState<DashboardData | null>(null);
  // The page header's slot for the dashboard's own buttons.
  const [toolsSlot, setToolsSlot] = useState<HTMLElement | null>(null);
  const [themes, setThemes] = useState<Theme[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<View>(viewFromHash);
  const [query, setQuery] = useState("");
  const [bgOpen, setBgOpen] = useState(false);

  useEffect(() => {
    const onHash = () => setView(viewFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  // Each page has its own title, and moving to another page moves the
  // keyboard and screen reader focus to its heading.
  useEffect(() => {
    const label = { dashboard: "Dashboard", alerts: "Alerts", updates: "Updates", history: "History", actions: "Actions" }[view];
    document.title = status === "login" ? "Log in · Ops" : `${label} · ${hub?.name ? `${hub.name} · ` : ""}Ops`;
  }, [view, status, hub?.name]);

  // Only a move to another page moves the focus, not the first load or
  // signing in (the dashboard then gives the search box the focus).
  const shownView = useRef(view);
  useEffect(() => {
    if (shownView.current === view) return;
    shownView.current = view;
    requestAnimationFrame(() => document.querySelector<HTMLElement>("main h1")?.focus({ preventScroll: true }));
  }, [view]);

  function go(next: View) {
    window.location.hash = next === "dashboard" ? "" : `#/${next}`;
    setView(next);
    window.scrollTo({ top: 0 });
  }

  const load = useCallback(async () => {
    try {
      const d = await api.dashboard();
      setData(d);
      setHub(d.hub);
      setStatus("ready");
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setStatus("login");
      } else {
        // Keep showing the last data we had; just flag the problem.
        setError("Lost contact with the hub. Retrying…");
        setStatus((s) => (s === "loading" ? "error" : s));
      }
    }
  }, []);

  useEffect(() => {
    api.hub().then(setHub).catch(() => undefined);
  }, []);
  useLoad(load);

  // Paused while the tab is hidden; refreshed as soon as it's shown again.
  usePoll(load, REFRESH_MS, status === "ready" || status === "error");

  useEffect(() => {
    if (status === "ready") api.themes().then(setThemes).catch(() => undefined);
  }, [status]);

  useEffect(() => {
    if (data) applyTheme(data.theme, themes);
  }, [data?.theme, themes]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    applyDensity(data?.density);
  }, [data?.density]);

  async function chooseDensity(density: Density) {
    const previous = data?.density;
    setData((d) => (d ? { ...d, density } : d));
    try {
      await api.setDensity(density);
    } catch {
      setData((d) => (d ? { ...d, density: previous } : d));
    }
  }

  async function chooseTheme(id: string) {
    const previous = data?.theme;
    setData((d) => (d ? { ...d, theme: id } : d));
    try {
      await api.setTheme(id);
    } catch {
      setData((d) => (d && previous ? { ...d, theme: previous } : d));
    }
  }

  async function logout(everywhere = false) {
    await (everywhere ? api.logoutAll() : api.logout()).catch(() => undefined);
    setData(null);
    setStatus("login");
  }

  const live = useLive(status === "ready" && view === "dashboard");
  const shown = useMemo(() => overlay(data, live), [data, live]);

  const alerts = data?.alerts ?? [];
  const layout = data?.layout;
  const nodeName = useMemo(() => nodeNames(layout), [layout]);

  return (
    <NodeNames.Provider value={nodeName}>
      <Header
        toolsRef={setToolsSlot}
        hub={hub}
        themes={themes}
        theme={data?.theme ?? "dark"}
        onTheme={status === "ready" ? chooseTheme : undefined}
        density={data?.density ?? "auto"}
        onDensity={status === "ready" ? chooseDensity : undefined}
        alerts={alerts.length + (data?.security?.alerting ?? 0)}
        alertsCritical={
          alerts.some((a) => a.severity === "critical") ||
          (data?.security?.by_severity.critical ?? 0) + (data?.security?.by_severity.high ?? 0) > 0
        }
        onAlerts={data ? () => go(view === "alerts" ? "dashboard" : "alerts") : undefined}
        alertsOpen={view === "alerts"}
        updates={data?.updates?.waiting ?? 0}
        onUpdates={data ? () => go(view === "updates" ? "dashboard" : "updates") : undefined}
        updatesOpen={view === "updates"}
        onHistory={data ? () => go(view === "history" ? "dashboard" : "history") : undefined}
        historyOpen={view === "history"}
        onActions={data ? () => go(view === "actions" ? "dashboard" : "actions") : undefined}
        actionsOpen={view === "actions"}
        onHome={() => go("dashboard")}
        onBackground={status === "ready" ? () => setBgOpen(true) : undefined}
        search={
          data && status !== "login"
            ? {
                query,
                onQuery: (q: string) => {
                  setQuery(q);
                  // Searching from another page goes back to the tiles.
                  if (q.trim() && view !== "dashboard") go("dashboard");
                },
              }
            : undefined
        }
        onLogout={status === "ready" || status === "error" ? logout : undefined}
      />
      {data?.background && status !== "login" && <AppBackground bg={data.background} />}
      {bgOpen && data && (
        <BackgroundDialog
          current={data.background}
          writable={data.hub.writable}
          onClose={() => setBgOpen(false)}
          onSaved={load}
        />
      )}
      {status === "loading" && <main className="page" aria-busy="true" />}
      {status === "login" && (
        <Login
          onLoggedIn={() => {
            setStatus("loading");
            load();
          }}
        />
      )}
      {status === "error" && !data && (
        <main className="page">
          <div className="banner" data-tone="critical" role="alert">
            {error}
          </div>
        </main>
      )}
      {data && status !== "login" && (
        <>
          {staleVersion(data.hub.version) && (
            <div className="page page-notice">
              <div className="banner" data-tone="warning" role="status">
                This hub now runs Ops {data.hub.version}; this page is still {WEB_VERSION}.
                <button className="button" onClick={() => window.location.reload()}>
                  Reload
                </button>
              </div>
            </div>
          )}
          {error && (
            <div className="page">
              <div className="banner" data-tone="critical" role="alert">
                {error}
              </div>
            </div>
          )}
          <SinceLastVisit shown={view === "dashboard"} />
          {view === "alerts" ? (
            <AlertsPage data={data} />
          ) : view === "updates" ? (
            <UpdatesPage data={data} />
          ) : view === "history" ? (
            <HistoryPage data={data} />
          ) : view === "actions" ? (
            <ActionsPage data={data} />
          ) : (
            <Dashboard
              data={shown ?? data}
              query={query}
              toolsSlot={toolsSlot}
              onQuery={setQuery}
              onRefresh={load} onSaved={(layout: Layout) => setData((d) => (d ? { ...d, layout } : d))} />
          )}
        </>
      )}
    </NodeNames.Provider>
  );
}

