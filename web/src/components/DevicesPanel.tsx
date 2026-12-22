// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useState } from "react";
import { useLoad } from "../polling";
import { api, ApiError } from "../api";
import { ago } from "../format";
import type { DeviceToken, NewDeviceToken, TokenScope } from "../types";
import { Modal } from "./Modal";

export const SCOPE_HELP: Record<TokenScope, string> = {
  read: "status summary, live events and the list of actions",
  actions: "run actions",
  updates: "see image updates and start a check",
};

/** Device tokens for companion apps: made here, shown once, revocable. */
export function DevicesPanel({ writable }: { writable: boolean }) {
  const [tokens, setTokens] = useState<DeviceToken[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [made, setMade] = useState<NewDeviceToken | null>(null);

  const load = useCallback(async () => {
    try {
      setTokens((await api.tokens()).tokens);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't load device tokens.");
    }
  }, []);

  useLoad(load);

  async function revoke(t: DeviceToken) {
    if (!window.confirm(`Revoke the token for ${t.name}? That device stops working with Ops at once.`)) return;
    try {
      await api.deleteToken(t.id);
      load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't revoke.");
    }
  }

  return (
    <section className="panel">
      <div className="group-head">
        <h2 className="group-title">Companion devices</h2>
        {writable && (
          <button className="button" onClick={() => setAdding(true)}>
            Add device
          </button>
        )}
      </div>
      <p className="muted small">
        Each phone or app gets its own token for the API. Ops keeps only a hash, so a token is shown once. Both hubs accept
        it; only the hub in control runs actions.
      </p>
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
      {tokens && tokens.length === 0 && <p className="muted small">No devices yet.</p>}
      {tokens && tokens.length > 0 && (
        <ul className="device-list">
          {tokens.map((t) => (
            <li key={t.id}>
              <strong>{t.name}</strong> <span className="muted small">…{t.hint}</span>
              <span className="muted small">
                {" "}
                {t.scopes.join(", ")}; added {ago(t.created_at)}; last used {ago(t.last_used_at)}
              </span>
              {writable && (
                <button className="link-button" onClick={() => revoke(t)}>
                  Revoke
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {adding && (
        <AddDevice
          onClose={() => setAdding(false)}
          onMade={(t) => {
            setAdding(false);
            setMade(t);
            load();
          }}
        />
      )}
      {made && (
        <Modal title={`Token for ${made.name}`} onClose={() => setMade(null)}>
          <div className="form">
            <p>Copy it into the app now. It won't be shown again.</p>
            <input className="token-value" readOnly value={made.token} onFocus={(e) => e.currentTarget.select()} />
            <small>The app sends it as an HTTP header: Authorization: Bearer followed by the token.</small>
            <div className="form-actions">
              <button className="button" onClick={() => navigator.clipboard?.writeText(made.token)}>
                Copy
              </button>
              <button className="button primary" onClick={() => setMade(null)}>
                Done
              </button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}

function AddDevice({ onClose, onMade }: { onClose: () => void; onMade: (t: NewDeviceToken) => void }) {
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<TokenScope[]>(["read", "actions"]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (scopes.length === 0) return setError("Choose at least one permission.");
    setBusy(true);
    try {
      onMade(await api.createToken(name.trim(), scopes));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't make the token.");
      setBusy(false);
    }
  }

  return (
    <Modal title="Add device" onClose={onClose}>
      <form className="form" onSubmit={save} autoComplete="off">
        <label>
          Device name
          <input required maxLength={60} value={name} onChange={(e) => setName(e.target.value)} placeholder="Phone" />
        </label>
        <fieldset>
          <legend>It may</legend>
          {(Object.keys(SCOPE_HELP) as TokenScope[]).map((s) => (
            <label key={s} className="check">
              <input
                type="checkbox"
                checked={scopes.includes(s)}
                onChange={() => setScopes((v) => (v.includes(s) ? v.filter((x) => x !== s) : [...v, s]))}
              />
              {SCOPE_HELP[s]}
            </label>
          ))}
        </fieldset>
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <div className="form-actions">
          <button type="submit" className="button primary" disabled={busy}>
            Make token
          </button>
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
        </div>
      </form>
    </Modal>
  );
}
