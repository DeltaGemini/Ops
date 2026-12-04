// SPDX-License-Identifier: AGPL-3.0-or-later
import { useRef, useState } from "react";
import { api, ApiError } from "../api";
import { Modal } from "./Modal";

type Bg = { version: string; opacity: number };

const url = (version: string) => `/api/v1/background?v=${encodeURIComponent(version)}`;

/** The owner's image behind the dashboard, faded by its opacity. Set through
 * the CSS object model: the page's CSP allows no inline style attributes. */
export function AppBackground({ bg }: { bg: Bg }) {
  return (
    <div
      className="app-background"
      aria-hidden="true"
      ref={(el) => {
        if (!el) return;
        el.style.setProperty("background-image", `url("${url(bg.version)}")`);
        el.style.setProperty("--ops-background-opacity", String(bg.opacity));
      }}
    />
  );
}

/** Show a different opacity while the slider moves, before it is saved. */
function preview(opacity: number) {
  document.querySelector<HTMLElement>(".app-background")?.style.setProperty("--ops-background-opacity", String(opacity));
}

export function BackgroundDialog({
  current,
  writable,
  onClose,
  onSaved,
}: {
  current: Bg | null | undefined;
  writable: boolean;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [opacity, setOpacity] = useState(current?.opacity ?? 0.25);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const file = useRef<HTMLInputElement>(null);

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      onSaved();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save that.");
    } finally {
      setBusy(false);
    }
  }

  function close() {
    if (current) preview(current.opacity);
    onClose();
  }

  return (
    <Modal title="Background image" onClose={close}>
      <div className="form">
        {!writable && <p className="muted small">Change the background on the hub in control.</p>}
        {current ? (
          <img className="background-preview" src={url(current.version)} alt="The current background image" />
        ) : (
          <p className="muted">No background image. The theme's own background colour shows instead.</p>
        )}
        <label>
          {current ? "Replace the image" : "Choose an image"}
          <input
            ref={file}
            type="file"
            accept="image/png,image/jpeg,image/webp"
            disabled={!writable || busy}
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) run(() => api.uploadBackground(f));
              e.target.value = "";
            }}
          />
          <small>PNG, JPEG or WebP, up to 3 MB. It is kept on the hub and copied to the standby.</small>
        </label>
        {current && (
          <label>
            Strength: {Math.round(opacity * 100)} %
            <input
              type="range"
              min={0}
              max={100}
              step={5}
              value={Math.round(opacity * 100)}
              disabled={!writable || busy}
              onChange={(e) => {
                const v = Number(e.target.value) / 100;
                setOpacity(v);
                preview(v);
              }}
            />
            <small>Lower keeps the tiles easy to read; tiles stay solid either way.</small>
          </label>
        )}
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <div className="form-actions">
          {current && (
            <button
              type="button"
              className="button primary"
              disabled={!writable || busy || opacity === current.opacity}
              onClick={() => run(() => api.backgroundOpacity(opacity))}
            >
              Save strength
            </button>
          )}
          {current && (
            <button type="button" className="button" disabled={!writable || busy} onClick={() => run(() => api.removeBackground())}>
              Remove image
            </button>
          )}
          <button type="button" className="button" onClick={close}>
            Close
          </button>
        </div>
      </div>
    </Modal>
  );
}
