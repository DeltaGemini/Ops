// SPDX-License-Identifier: AGPL-3.0-or-later
import { useContext, useEffect, useMemo, useState } from "react";
import { ICON_SETS, loadIndex, parseRef, searchIcons, type IconEntry, type IconSet } from "../icons";
import { AppIcon, IconCdn } from "./AppIcon";

interface Props {
  value: string;
  onChange: (ref: string) => void;
  /** Shown as the letter when no icon is chosen. */
  label: string;
  /** The tile's own icon, used when nothing is chosen. */
  fallback?: string | null;
}

/** Search the four icon sets and pick one, or type a name. */
export function IconPicker({ value, onChange, label, fallback }: Props) {
  const cdn = useContext(IconCdn);
  const [query, setQuery] = useState("");
  const [set, setSet] = useState<IconSet | "all">("all");
  const [entries, setEntries] = useState<IconEntry[]>([]);
  const [failedSets, setFailedSets] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!cdn) return;
    let live = true;
    const wanted = set === "all" ? ICON_SETS.map((s) => s.id) : [set];
    setLoading(true);
    Promise.allSettled(wanted.map((s) => loadIndex(cdn, s))).then((results) => {
      if (!live) return;
      setEntries(results.flatMap((r) => (r.status === "fulfilled" ? r.value : [])));
      setFailedSets(
        results.flatMap((r, i) => (r.status === "rejected" ? [ICON_SETS.find((s) => s.id === wanted[i])!.label] : [])),
      );
      setLoading(false);
    });
    return () => {
      live = false;
    };
  }, [cdn, set]);

  const results = useMemo(() => (query.trim() ? searchIcons(entries, query, 48) : []), [entries, query]);
  const typed = value.trim();
  const invalid = typed !== "" && !parseRef(typed);

  return (
    <fieldset className="icon-picker">
      <legend>Icon</legend>
      <div className="icon-picker-current">
        <AppIcon icon={typed || fallback} label={label} />
        <label>
          Icon name
          <input
            type="text"
            spellCheck={false}
            autoComplete="off"
            maxLength={128}
            placeholder={fallback ?? "for example sonarr, mdi-router, si-github, sh-immich"}
            value={value}
            aria-invalid={invalid}
            onChange={(e) => onChange(e.target.value)}
          />
        </label>
        {typed && (
          <button type="button" className="button" onClick={() => onChange("")}>
            {fallback ? "Use default" : "No icon"}
          </button>
        )}
      </div>
      {invalid && (
        <p className="error-text" role="alert">
          Icon names use lower-case letters, digits, dots and hyphens.
        </p>
      )}
      {cdn ? (
        <>
          <div className="icon-picker-search">
            <label>
              Search
              <input
                type="search"
                placeholder="router, plex, github…"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </label>
            <label>
              Set
              <select value={set} onChange={(e) => setSet(e.target.value as IconSet | "all")}>
                <option value="all">All sets</option>
                {ICON_SETS.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {loading && <p className="muted">Loading the icon lists…</p>}
          {failedSets.length > 0 && (
            <p className="widget-note" data-tone="warning">
              Couldn't load {failedSets.join(", ")} from {new URL(cdn).host}.
            </p>
          )}
          {results.length > 0 && (
            <div className="icon-grid" role="listbox" aria-label="Matching icons">
              {results.map((r) => (
                <button
                  type="button"
                  key={r.ref}
                  role="option"
                  aria-selected={r.ref === typed}
                  className="icon-choice"
                  title={`${r.ref} (${ICON_SETS.find((s) => s.id === r.set)?.label})`}
                  onClick={() => onChange(r.ref)}
                >
                  <AppIcon icon={r.ref} label={r.name} small />
                  <span>{r.name}</span>
                </button>
              ))}
            </div>
          )}
          {query.trim() && !loading && results.length === 0 && <p className="muted">No icons match.</p>}
          <small>
            Icons load in your browser from {new URL(cdn).host}: Dashboard Icons, selfh.st icons, Material Design Icons
            and Simple Icons. Logos belong to their owners.
          </small>
        </>
      ) : (
        <small>Icons are switched off on this hub (OPS_ICON_CDN=off), so tiles show letters.</small>
      )}
    </fieldset>
  );
}
