// SPDX-License-Identifier: AGPL-3.0-or-later
import { useState } from "react";
import { parseRef } from "../icons";
import type { ItemOverride, Link } from "../types";
import { IconPicker } from "./IconPicker";
import { Modal } from "./Modal";

function validUrl(v: string): boolean {
  try {
    const u = new URL(v);
    return (u.protocol === "http:" || u.protocol === "https:") && !!u.hostname && !u.username && !u.password;
  } catch {
    return false;
  }
}

interface LinkProps {
  link: Link | null;
  onSave: (link: Link) => void;
  onDelete?: () => void;
  onClose: () => void;
}

/** Create or edit a link tile. Changes are kept with the layout. */
export function LinkDialog({ link, onSave, onDelete, onClose }: LinkProps) {
  const [title, setTitle] = useState(link?.title ?? "");
  const [url, setUrl] = useState(link?.url ?? "");
  const [description, setDescription] = useState(link?.description ?? "");
  const [icon, setIcon] = useState(link?.icon ?? "");
  const [error, setError] = useState<string | null>(null);

  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!title.trim()) return setError("Give the link a name.");
    if (!validUrl(url.trim())) return setError("The address must start with http:// or https:// and hold no password.");
    if (icon.trim() && !parseRef(icon)) return setError("That icon name isn't valid.");
    const out: Link = { title: title.trim(), url: url.trim() };
    if (icon.trim()) out.icon = icon.trim().toLowerCase();
    if (description.trim()) out.description = description.trim();
    onSave(out);
  }

  return (
    <Modal title={link ? `Link: ${link.title}` : "New link"} onClose={onClose}>
      <form className="form" onSubmit={submit} autoComplete="off">
        <label>
          Name
          <input type="text" maxLength={80} required value={title} onChange={(e) => setTitle(e.target.value)} />
        </label>
        <label>
          Address
          <input
            type="url"
            maxLength={500}
            required
            placeholder="http://192.0.2.1/"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
          />
        </label>
        <label>
          Description
          <input
            type="text"
            maxLength={120}
            placeholder="Optional. The address is shown otherwise."
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </label>
        <IconPicker value={icon} onChange={setIcon} label={title || "?"} />
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <div className="form-actions">
          <button type="submit" className="button primary">
            {link ? "Apply" : "Add link"}
          </button>
          {onDelete && (
            <button type="button" className="button" onClick={onDelete}>
              Delete link
            </button>
          )}
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
        </div>
        <small>Changes are saved with the layout.</small>
      </form>
    </Modal>
  );
}

interface TileProps {
  name: string;
  override: ItemOverride | undefined;
  defaultIcon: string | null;
  defaultUrl: string | null;
  /** Nodes don't open anything unless an address is set. */
  kind: "node" | "container";
  onSave: (override: ItemOverride) => void;
  onClose: () => void;
}

/** Name, icon and the address a node or container tile opens. */
export function TileSettingsDialog({ name, override, defaultIcon, defaultUrl, kind, onSave, onClose }: TileProps) {
  const [title, setTitle] = useState(override?.title ?? "");
  const [icon, setIcon] = useState(override?.icon ?? "");
  const [url, setUrl] = useState(override?.url ?? "");
  const [error, setError] = useState<string | null>(null);

  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (url.trim() && !validUrl(url.trim())) {
      return setError("The address must start with http:// or https:// and hold no password.");
    }
    if (icon.trim() && !parseRef(icon)) return setError("That icon name isn't valid.");
    const out: ItemOverride = { ...override };
    for (const [k, v] of [
      ["title", title.trim()],
      ["icon", icon.trim().toLowerCase()],
      ["url", url.trim()],
    ] as const) {
      if (v) out[k] = v;
      else delete out[k];
    }
    onSave(out);
  }

  return (
    <Modal title={`Tile: ${name}`} onClose={onClose}>
      <form className="form" onSubmit={submit} autoComplete="off">
        <label>
          Name
          <input type="text" maxLength={80} placeholder={name} value={title} onChange={(e) => setTitle(e.target.value)} />
          {kind === "node" && <small>Shown for this node everywhere in Ops and in notifications.</small>}
        </label>
        <label>
          Opens when clicked
          <input
            type="url"
            maxLength={500}
            placeholder={defaultUrl ?? (kind === "node" ? "Nothing. Optional address" : "No web address found")}
            value={url}
            onChange={(e) => setUrl(e.target.value)}
          />
          <small>
            {kind === "container"
              ? "Leave empty to open the address Ops found from the container's ports."
              : "Optional, for example the node's admin page."}
          </small>
        </label>
        <IconPicker value={icon} onChange={setIcon} label={title || name} fallback={defaultIcon} />
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <div className="form-actions">
          <button type="submit" className="button primary">
            Apply
          </button>
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
        </div>
        <small>Changes are saved with the layout.</small>
      </form>
    </Modal>
  );
}
