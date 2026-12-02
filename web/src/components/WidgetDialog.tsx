// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import type { Container, WidgetType } from "../types";
import { Modal } from "./Modal";

interface Props {
  container: Container;
  title: string;
  onClose: () => void;
  onSaved: () => void;
}

/** Paste a service's API key (or login). Stored credentials are never shown
 * again; leaving a field empty keeps what is stored. */
export function WidgetDialog({ container, title, onClose, onSaved }: Props) {
  const widget = container.widget;
  const [types, setTypes] = useState<WidgetType[] | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});
  const [url, setUrl] = useState(widget?.url ?? "");
  const [insecure, setInsecure] = useState(widget?.insecure_tls ?? false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.widgetTypes().then(setTypes).catch(() => setTypes([]));
  }, []);

  const type = types?.find((t) => t.id === widget?.type);

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      onSaved();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save.");
      setBusy(false);
    }
  }

  function save(e: React.FormEvent) {
    e.preventDefault();
    const body: Record<string, unknown> = { item: container.key, url: url.trim() || null, insecure_tls: insecure };
    for (const [k, v] of Object.entries(values)) if (v) body[k] = v;
    run(() => api.saveWidget(body));
  }

  return (
    <Modal title={`Widget: ${title}`} onClose={onClose}>
      <form className="form" onSubmit={save} autoComplete="off">
        {type ? (
          <>
            <p className="muted">
              {type.name} shows more once Ops can read its API. Where to find it: {type.help}.
            </p>
            {type.fields.map((f) => (
              <label key={f.id}>
                {f.label}
                <input
                  type={f.secret ? "password" : "text"}
                  autoComplete="off"
                  spellCheck={false}
                  maxLength={512}
                  placeholder={widget?.configured ? "Stored. Leave empty to keep it." : ""}
                  value={values[f.id] ?? ""}
                  onChange={(e) => setValues((v) => ({ ...v, [f.id]: e.target.value }))}
                />
              </label>
            ))}
            <small>Credentials are encrypted on the hub and never shown again.</small>
          </>
        ) : (
          <p className="muted">
            {types === null ? "Loading…" : "Ops checks that this service answers. There is no richer widget for it yet."}
          </p>
        )}
        <label>
          Address Ops uses to reach it
          <input
            type="url"
            placeholder={container.url ?? "http://192.0.2.10:8080"}
            value={url}
            onChange={(e) => setUrl(e.target.value)}
          />
          <small>Leave empty to use the discovered address.</small>
        </label>
        <label className="check">
          <input type="checkbox" checked={insecure} onChange={(e) => setInsecure(e.target.checked)} />
          Accept a self-signed certificate
        </label>
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <div className="form-actions">
          <button type="submit" className="button primary" disabled={busy}>
            Save and test
          </button>
          {widget?.configured && (
            <button type="button" className="button" disabled={busy} onClick={() => run(() => api.deleteWidget(container.key))}>
              Forget credentials
            </button>
          )}
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
        </div>
      </form>
    </Modal>
  );
}
