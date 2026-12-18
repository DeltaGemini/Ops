// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useRef, useState } from "react";
import { ago } from "../format";
import type { Density, HubInfo, Theme } from "../types";
import { AlertsIcon, HistoryIcon, LogoutIcon, MenuIcon, PowerIcon, SearchIcon, ThemeIcon, UpdatesIcon } from "./Icons";
import { DropMenu } from "./DropMenu";

/** Screens where the search box takes the focus when the dashboard opens:
 * wider than the folded header (48rem) and with a mouse or trackpad. */
const SEARCH_AUTOFOCUS_QUERY = "(min-width: 48.0625rem) and (hover: hover) and (pointer: fine)";

/** Where a page puts its own controls, next to the hub's name (the dashboard's Edit). */
export const HEADER_TOOLS_ID = "header-tools";

interface Props {
  hub: HubInfo | null;
  themes: Theme[];
  theme: string;
  onTheme?: (id: string) => void;
  density: Density;
  onDensity?: (density: Density) => void;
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
  onLogout?: (everywhere?: boolean) => void;
  /** The tile search, shown between the buttons and Log out. */
  search?: { query: string; onQuery: (q: string) => void };
  /** Opens the background image settings. */
  onBackground?: () => void;
  /** Receives the element where a page puts its own header buttons. */
  toolsRef?: (el: HTMLDivElement | null) => void;
}

export function Header({ hub, themes, theme, onTheme, density, onDensity, alerts, alertsCritical, onAlerts, alertsOpen, updates, onUpdates, updatesOpen, onHistory, historyOpen, onActions, actionsOpen, onHome, onLogout, search, onBackground, toolsRef }: Props) {
  const [menuOpen, setMenuOpen] = useState(false);
  const anchor = useRef<HTMLDivElement>(null);
  const searchBox = useRef<HTMLInputElement>(null);
  // On narrow screens the box folds into a button until it is opened.
  const [searchOpen, setSearchOpen] = useState(false);

  // When the dashboard first opens, the search box has the focus so typing
  // filters straight away. Only with a mouse and a wide screen: on a phone or
  // tablet it would pop up the on-screen keyboard. Never takes the focus from
  // something already focused.
  const autoFocused = useRef(false);
  useEffect(() => {
    if (!search || autoFocused.current) return;
    autoFocused.current = true;
    if (!window.matchMedia?.(SEARCH_AUTOFOCUS_QUERY).matches) return;
    requestAnimationFrame(() => {
      const active = document.activeElement;
      if (active && active !== document.body) return;
      searchBox.current?.focus({ preventScroll: true });
    });
  }, [search]);

  // "/" jumps to the search box, as on many sites.
  useEffect(() => {
    if (!search) return;
    function onKey(e: KeyboardEvent) {
      if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
      const t = e.target as HTMLElement | null;
      if (t && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName))) return;
      e.preventDefault();
      setSearchOpen(true);
      // The box may only just have been shown.
      requestAnimationFrame(() => searchBox.current?.focus());
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [search]);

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
          {hub.version && <span className="hub-version">v{hub.version}</span>}
          <strong>{roleText(hub)}</strong>
        </span>
      )}
      <div className="header-tools" id={HEADER_TOOLS_ID} ref={toolsRef} />
      <span className="spacer" />
      <button
        className="icon-button header-wide"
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
        className="icon-button header-wide"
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
        <div className="menu-anchor header-wide" ref={anchor}>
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
              {onDensity && (
                <DensityItems
                  density={density}
                  disabled={hub ? !hub.writable : true}
                  onDensity={(d) => {
                    onDensity(d);
                    setMenuOpen(false);
                  }}
                />
              )}
              {onBackground && (
                <button
                  className="menu-item"
                  role="menuitem"
                  onClick={() => {
                    onBackground();
                    setMenuOpen(false);
                  }}
                >
                  Background image…
                </button>
              )}
            </div>
          )}
        </div>
      )}
      <DropMenu className="header-more" title="More: actions, history, theme, log out" label={<MenuIcon />}>
        {(close) => (
          <>
            {onActions && (
              <button
                className="menu-item"
                role="menuitem"
                onClick={() => {
                  close();
                  onActions();
                }}
              >
                <PowerIcon /> Actions
              </button>
            )}
            {onHistory && (
              <button
                className="menu-item"
                role="menuitem"
                onClick={() => {
                  close();
                  onHistory();
                }}
              >
                <HistoryIcon /> History
              </button>
            )}
            {onTheme && themes.length > 0 && (
              <>
                <div className="menu-label">Theme{hub && !hub.writable ? " (change it on the primary)" : ""}</div>
                {themes.map((t) => (
                  <button
                    key={t.id}
                    className="menu-item"
                    role="menuitemradio"
                    aria-checked={t.id === theme}
                    disabled={hub ? !hub.writable : true}
                    onClick={() => {
                      close();
                      onTheme(t.id);
                    }}
                  >
                    <span className="swatches">
                      {t.swatches.map((c, i) => (
                        <span key={i} className="swatch" ref={(el) => el?.style.setProperty("background", c)} />
                      ))}
                    </span>
                    {t.label}
                  </button>
                ))}
                {onDensity && (
                  <DensityItems
                    density={density}
                    disabled={hub ? !hub.writable : true}
                    onDensity={(d) => {
                      close();
                      onDensity(d);
                    }}
                  />
                )}
                {onBackground && (
                  <button
                    className="menu-item"
                    role="menuitem"
                    onClick={() => {
                      close();
                      onBackground();
                    }}
                  >
                    Background image…
                  </button>
                )}
              </>
            )}
            {onLogout && (
              <>
                <div className="menu-label">Signed in</div>
                <button className="menu-item" role="menuitem" onClick={() => onLogout(false)}>
                  <LogoutIcon /> Log out
                </button>
                <button
                  className="menu-item"
                  role="menuitem"
                  title="Every browser and phone signed in to this hub has to sign in again"
                  onClick={() => onLogout(true)}
                >
                  Log out everywhere
                </button>
              </>
            )}
          </>
        )}
      </DropMenu>
      {search && (
        <div className={`search header-search${searchOpen || search.query ? " open" : ""}`} role="search">
          <button
            className="icon-button search-toggle"
            aria-label="Search tiles"
            title="Search tiles (/)"
            aria-expanded={searchOpen || !!search.query}
            onClick={() => {
              setSearchOpen(true);
              requestAnimationFrame(() => searchBox.current?.focus());
            }}
          >
            <SearchIcon />
          </button>
          <span className="search-icon" aria-hidden="true">
            <SearchIcon />
          </span>
          <label className="visually-hidden" htmlFor="tile-search">
            Search tiles by name
          </label>
          <input
            id="tile-search"
            ref={searchBox}
            type="search"
            placeholder="Search  /"
            autoComplete="off"
            spellCheck={false}
            maxLength={100}
            value={search.query}
            onChange={(e) => search.onQuery(e.target.value)}
            onBlur={() => setSearchOpen(false)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                search.onQuery("");
                e.currentTarget.blur();
              }
            }}
          />
        </div>
      )}
      {onLogout && <LogoutMenu onLogout={onLogout} />}
    </header>
  );
}

/** Log out of this browser, or everywhere (every browser signed in to this hub). */
function LogoutMenu({ onLogout }: { onLogout: (everywhere?: boolean) => void }) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !anchor.current?.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
    };
  }, [open]);
  return (
    <div className="menu-anchor header-wide" ref={anchor}>
      <button
        className="icon-button"
        aria-label="Log out"
        title="Log out"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        <LogoutIcon />
      </button>
      {open && (
        <div className="menu" role="menu">
          <button className="menu-item" role="menuitem" onClick={() => onLogout(false)}>
            Log out
          </button>
          <button
            className="menu-item"
            role="menuitem"
            title="Every browser and phone signed in to this hub has to sign in again"
            onClick={() => onLogout(true)}
          >
            Log out everywhere
          </button>
        </div>
      )}
    </div>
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

const DENSITIES: { id: Density; label: string }[] = [
  { id: "auto", label: "Theme default" },
  { id: "comfortable", label: "Comfortable" },
  { id: "compact", label: "Compact" },
];

/** How tightly tiles are packed, under the themes in the theme menu. */
function DensityItems({ density, disabled, onDensity }: { density: Density; disabled: boolean; onDensity: (d: Density) => void }) {
  return (
    <>
      <div className="menu-label">Tiles</div>
      {DENSITIES.map((d) => (
        <button
          key={d.id}
          className="menu-item"
          role="menuitemradio"
          aria-checked={d.id === density}
          disabled={disabled}
          onClick={() => onDensity(d.id)}
        >
          {d.label}
        </button>
      ))}
    </>
  );
}
