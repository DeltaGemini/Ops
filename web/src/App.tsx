// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { Dashboard } from "./components/Dashboard";
import { Header } from "./components/Header";
import { Login } from "./components/Login";
import { applyTheme } from "./theme";
import type { Dashboard as DashboardData, HubInfo, Layout, Theme } from "./types";

const REFRESH_MS = 10_000;

type Status = "loading" | "login" | "ready" | "error";

export function App() {
  const [status, setStatus] = useState<Status>("loading");
  const [hub, setHub] = useState<HubInfo | null>(null);
  const [data, setData] = useState<DashboardData | null>(null);
  const [themes, setThemes] = useState<Theme[]>([]);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<number | undefined>(undefined);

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
    load();
  }, [load]);

  useEffect(() => {
    if (status !== "ready" && status !== "error") return;
    timer.current = window.setInterval(load, REFRESH_MS);
    return () => window.clearInterval(timer.current);
  }, [status, load]);

  useEffect(() => {
    if (status === "ready") api.themes().then(setThemes).catch(() => undefined);
  }, [status]);

  useEffect(() => {
    if (data) applyTheme(data.theme, themes);
  }, [data?.theme, themes]); // eslint-disable-line react-hooks/exhaustive-deps

  async function chooseTheme(id: string) {
    const previous = data?.theme;
    setData((d) => (d ? { ...d, theme: id } : d));
    try {
      await api.setTheme(id);
    } catch {
      setData((d) => (d && previous ? { ...d, theme: previous } : d));
    }
  }

  async function logout() {
    await api.logout().catch(() => undefined);
    setData(null);
    setStatus("login");
  }

  const offline = data?.nodes.filter((n) => !n.online).length ?? 0;

  return (
    <>
      <Header
        hub={hub}
        themes={themes}
        theme={data?.theme ?? "dark"}
        onTheme={status === "ready" ? chooseTheme : undefined}
        alerts={offline}
        alertsCritical={offline > 0}
        onHome={() => window.scrollTo({ top: 0 })}
        onLogout={status === "ready" || status === "error" ? logout : undefined}
      />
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
          {error && (
            <div className="page">
              <div className="banner" data-tone="critical" role="alert">
                {error}
              </div>
            </div>
          )}
          <Dashboard data={data} onSaved={(layout: Layout) => setData((d) => (d ? { ...d, layout } : d))} />
        </>
      )}
    </>
  );
}
