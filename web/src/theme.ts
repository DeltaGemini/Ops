// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Density, Theme } from "./types";

const applied = new Set<string>();

/** Applies a theme: built-ins switch data-theme, custom themes also set tokens. */
export function applyTheme(themeId: string, themes: Theme[]): void {
  const root = document.documentElement;
  for (const name of applied) root.style.removeProperty(name);
  applied.clear();

  const theme = themes.find((t) => t.id === themeId);
  if (!theme || theme.builtin) {
    root.dataset.theme = theme ? theme.id : themeId === "light" ? "light" : "dark";
  } else {
    root.dataset.theme = theme.base ?? "dark";
    for (const [token, value] of Object.entries(theme.tokens ?? {})) {
      const name = `--ops-${token}`;
      root.style.setProperty(name, value);
      applied.add(name);
    }
  }
  syncThemeColour();
}

/** Compact or comfortable tiles; "auto" leaves it to the theme (Jefferies is
 * compact, the others comfortable). */
export function applyDensity(density: Density | undefined): void {
  const root = document.documentElement;
  if (density === "compact" || density === "comfortable") root.dataset.density = density;
  else delete root.dataset.density;
}

/** The phone's status bar (installed app or browser) takes the header's colour. */
function syncThemeColour(): void {
  const colour = getComputedStyle(document.documentElement).getPropertyValue("--ops-color-header").trim();
  const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
  if (meta && colour) meta.content = colour;
}
