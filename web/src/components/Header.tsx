// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useRef, useState } from "react";
import { ago } from "../format";
import type { HubInfo, Theme } from "../types";
import { AlertsIcon, LogoutIcon, PowerIcon, ThemeIcon, UpdatesIcon, HistoryIcon } from "./Icons";

interface Props {
  hub: HubInfo | null;
  themes: Theme[];
  theme: string;
  onTheme?: (id: string) => void;
  alerts: number;
  alertsCritical: boolean;
  onAlerts?: () => void;
  alertsOpen?: boolean;
  updates: number;
  onUpdates?: () => void;
  onHistory?: () => void;
  historyOpen?: boolean;
  updatesOpen?: boolean;
  onActions?: () => void;
  actionsOpen?: boolean;
  onHome: () => void;
  onLogout?: () => void;
}

export function Header({ hub, themes, theme, onTheme, alerts, alertsCritical, onAlerts, alertsOpen, updates, onUpdates, updatesOpen, onHistory, historyOpen, onActions, actionsOpen, onHome, onLogout }: Props) {
  const [menuOpen, setMenuOpen] = useState(false);
  const anchor = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!menuOpen) return;
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !anchor.current?.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
    };
  }, [menuOpen]);

  return (
    <header className="header">
      <button className="logo" onClick={onHome} aria-label="Ops dashboard">
        OP<span>S</span>
      </button>
      {hub && (
        <span className="hub-chip" data-role={hub.role} title={hubTitle(hub)}>
          <span className="hub-name">{hub.name}</span>
          <strong>{roleText(hub)}</strong>
        </span>
      )}
      <span className="spacer" />
      <button
        className="icon-button"
        title="Actions"
        aria-label="Actions"
        aria-pressed={actionsOpen}
        disabled={!onActions}
        onClick={onActions}
      >
        <PowerIcon />
      </button>
      <button
        className="icon-button"
        title={updates ? `${updates} image update${updates === 1 ? "" : "s"} waiting` : "Image updates"}
        aria-label={`Updates: ${updates}`}
        aria-pressed={updatesOpen}
        disabled={!onUpdates}
        onClick={onUpdates}
      >
        <UpdatesIcon />
        {updates > 0 && (
          <span className="badge" data-severity="warning">
            {updates}
          </span>
        )}
      </button>
      <button
        className="icon-button"
        title="History"
        aria-label="History"
        aria-pressed={historyOpen}
        disabled={!onHistory}
        onClick={onHistory}
      >
        <HistoryIcon />
      </button>
      <button
        className="icon-button"
        title={alerts ? `${alerts} alert${alerts === 1 ? "" : "s"}` : "Alerts"}
        aria-label={`Alerts: ${alerts}`}
        aria-pressed={alertsOpen}
        disabled={!onAlerts}
        onClick={onAlerts}
      >
        <AlertsIcon />
        {alerts > 0 && (
          <span className="badge" data-severity={alertsCritical ? "critical" : undefined}>
            {alerts}
          </span>
        )}
      </button>
      {onTheme && themes.length > 0 && (
        <div className="menu-anchor" ref={anchor}>
          <button
            className="icon-button"
            aria-label="Theme"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            onClick={() => setMenuOpen((o) => !o)}
          >
            <ThemeIcon />
          </button>
          {menuOpen && (
            <div className="menu" role="menu">
              <div className="menu-label">Theme{hub && !hub.writable ? " (change it on the primary)" : ""}</div>
              {themes.map((t) => (
                <button
                  key={t.id}
                  className="menu-item"
                  role="menuitemradio"
                  aria-checked={t.id === theme}
                  disabled={hub ? !hub.writable : true}
                  onClick={() => {
                    onTheme(t.id);
                    setMenuOpen(false);
                  }}
                >
                  <span className="swatches">
                    {t.swatches.map((s, i) => (
                      <span key={i} className="swatch" ref={(el) => el?.style.setProperty("background", s)} />
                    ))}
                  </span>
                  {t.label}
                </button>
              ))}
            </div>
          )}
        </div>
      )}
      {onLogout && (
        <button className="icon-button" aria-label="Log out" title="Log out" onClick={onLogout}>
          <LogoutIcon />
        </button>
      )}
    </header>
  );
}

function roleText(hub: HubInfo): string {
  const c = hub.control;
  if (c?.event === "took_over" && hub.role === "primary") return "In control · took over";
  if (c?.event === "superseded") return "Read-only · taken over";
  return hub.role === "primary" ? "Primary" : "Standby · read-only";
}

function hubTitle(hub: HubInfo): string {
  const parts = [`Term ${hub.term}`, `version ${hub.version}`];
  if (hub.primary) {
    parts.push(
      hub.primary.last_setup_at
        ? `setup copied from ${hub.primary.name ?? "the primary"} ${ago(hub.primary.last_setup_at)}`
        : "setup not copied from the primary yet",
    );
  }
  for (const s of hub.standbys ?? []) {
    const state = s.online
      ? s.in_sync
        ? "checking in, setup current"
        : "checking in, copying the setup"
      : s.last_checkin_at
        ? `no check-in since ${ago(s.last_checkin_at)}`
        : "never checked in";
    parts.push(`standby ${s.name}: ${state}`);
  }
  return parts.join(" · ");
}
