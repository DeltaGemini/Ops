// SPDX-License-Identifier: AGPL-3.0-or-later
import { createContext, useContext, useEffect, useState } from "react";
import { iconUrl, isMono } from "../icons";

/** The hub's icon CDN (null: icons switched off). */
export const IconCdn = createContext<string | null>(null);

// Icons that failed to load, so tiles don't ask again on every refresh.
const failed = new Set<string>();

function initial(text: string): string {
  return (text.match(/[A-Za-z0-9]/)?.[0] ?? "?").toUpperCase();
}

interface Props {
  icon: string | null | undefined;
  /** Shown as a letter when there is no icon or it doesn't load. */
  label: string;
  category?: string;
  small?: boolean;
}

/** A tile's icon, or its first letter. Single-colour icons are painted with
 * the theme's text colour through a CSS mask, so they suit every theme. */
export function AppIcon({ icon, label, category, small = false }: Props) {
  const cdn = useContext(IconCdn);
  const url = iconUrl(cdn, icon);
  const mono = isMono(icon);
  const [, setBroken] = useState(0);
  const markBroken = () => {
    if (url) failed.add(url);
    setBroken((n) => n + 1);
  };

  useEffect(() => {
    // A mask can't report a missing file, so check it with a plain image.
    if (!url || !mono || failed.has(url)) return;
    const probe = new Image();
    probe.referrerPolicy = "no-referrer";
    probe.onerror = markBroken;
    probe.src = url;
    return () => {
      probe.onerror = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url, mono]);

  const cls = `avatar${small ? " avatar-small" : ""}`;
  if (!url || failed.has(url)) {
    return (
      <span className={cls} data-category={category ?? "other"} aria-hidden="true">
        {initial(label)}
      </span>
    );
  }
  if (mono) {
    return (
      <span
        className={`${cls} avatar-icon`}
        aria-hidden="true"
        ref={(el) => el?.style.setProperty("--icon", `url("${url}")`)}
      >
        <span className="icon-mono" />
      </span>
    );
  }
  return (
    <span className={`${cls} avatar-icon`} aria-hidden="true">
      <img src={url} alt="" loading="lazy" decoding="async" referrerPolicy="no-referrer" onError={markBroken} />
    </span>
  );
}
