// SPDX-License-Identifier: AGPL-3.0-or-later
import { useContext, useEffect, useMemo, useState } from "react";
import { api, ApiError } from "../api";
import { ICON_SETS, loadIndex, parseRef, searchIcons, type IconEntry, type IconSet } from "../icons";
import type { UploadedIcon } from "../types";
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
const NO_ENTRIES: IconEntry[] = [];

export function IconPicker({ value, onChange, label, fallback }: Props) {
  const cdn = useContext(IconCdn);
  const [query, setQuery] = useState("");
  const [set, setSet] = useState<IconSet | "all">("all");
  // The icon lists last loaded, and for which CDN and set; loading while
  // they are for another choice than the current one.
  const [loaded, setLoaded] = useState<{ key: string; entries: IconEntry[]; failed: string[] } | null>(null);
  const wantedKey = `${cdn ?? ""} ${set}`;
  const loading = !!cdn && loaded?.key !== wantedKey;
  const entries = loaded?.entries ?? NO_ENTRIES;
  const failedSets = loaded?.failed ?? [];

  useEffect(() => {
    if (!cdn) return;
    let live = true;
    const wanted = set === "all" ? ICON_SETS.map((s) => s.id) : [set];
    const key = `${cdn} ${set}`;
    Promise.allSettled(wanted.map((s) => loadIndex(cdn, s))).then((results) => {
      if (!live) return;
      setLoaded({
        key,
        entries: results.flatMap((r) => (r.status === "fulfilled" ? r.value : [])),
        failed: results.flatMap((r, i) =>
          r.status === "rejected" ? [ICON_SETS.find((s) => s.id === wanted[i])!.label] : [],
        ),
      });
    });
    return () => {
      live = false;
    };
  }, [cdn, set]);

  const [uploaded, setUploaded] = useState<UploadedIcon[]>([]);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  useEffect(() => {
    api
      .uploadedIcons()
      .then((r) => setUploaded(r.icons))
      .catch(() => undefined);
  }, []);

  async function upload(file: File | undefined) {
    if (!file) return;
    setUploading(true);
    setUploadError(null);
    try {
      const icon = await api.uploadIcon(file);
      setUploaded((list) => [...list.filter((i) => i.ref !== icon.ref), icon].sort((a, b) => a.name.localeCompare(b.name)));
      onChange(icon.ref);
    } catch (err) {
      setUploadError(err instanceof ApiError ? err.message : "Couldn't upload the icon.");
    } finally {
      setUploading(false);
    }
  }

  async function remove(icon: UploadedIcon) {
    if (!window.confirm(`Remove the uploaded icon "${icon.name}"? Tiles using it show a letter instead.`)) return;
    try {
      await api.removeIcon(icon.ref);
      setUploaded((list) => list.filter((i) => i.ref !== icon.ref));
      if (value.trim() === icon.ref) onChange("");
    } catch (err) {
      setUploadError(err instanceof ApiError ? err.message : "Couldn't remove the icon.");
    }
  }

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
      <div className="icon-picker-uploaded">
        <div className="icon-picker-uploaded-head">
          <span>Your icons</span>
          <label className="button">
            {uploading ? "Uploading…" : "Upload icon…"}
            <input
              type="file"
              accept="image/png,image/webp"
              className="visually-hidden"
              disabled={uploading}
              onChange={(e) => {
                upload(e.target.files?.[0]);
                e.target.value = "";
              }}
            />
          </label>
        </div>
        {uploaded.length > 0 ? (
          <div className="icon-grid" role="listbox" aria-label="Uploaded icons">
            {uploaded.map((i) => (
              <div key={i.ref} className="icon-choice-wrap">
                <button
                  type="button"
                  role="option"
                  aria-selected={i.ref === typed}
                  className="icon-choice"
                  title={`${i.name} (${i.ref})`}
                  onClick={() => onChange(i.ref)}
                >
                  <AppIcon icon={i.ref} label={i.name} small />
                  <span>{i.name}</span>
                </button>
                <button
                  type="button"
                  className="icon-remove"
                  aria-label={`Remove ${i.name}`}
                  title="Remove this uploaded icon"
                  onClick={() => remove(i)}
                >
                  ×
                </button>
              </div>
            ))}
          </div>
        ) : (
          <small>PNG or WebP, at most 256 KB; square images of 128 to 256 pixels look best. Kept on the hub and copied to the standby.</small>
        )}
        {uploadError && (
          <p className="error-text" role="alert">
            {uploadError}
          </p>
        )}
      </div>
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
