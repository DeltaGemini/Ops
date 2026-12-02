// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Theme } from "./types";

const applied = new Set<string>();

/** Applies a theme: built-ins switch data-theme, custom themes also set tokens. */
export function applyTheme(themeId: string, themes: Theme[]): void {
  const root = document.documentElement;
  for (const name of applied) root.style.removeProperty(name);
  applied.clear();

  const theme = themes.find((t) => t.id === themeId);
  if (!theme || theme.builtin) {
    root.dataset.theme = theme ? theme.id : themeId === "light" ? "light" : "dark";
    return;
  }
  root.dataset.theme = theme.base ?? "dark";
  for (const [token, value] of Object.entries(theme.tokens ?? {})) {
    const name = `--ops-${token}`;
    root.style.setProperty(name, value);
    applied.add(name);
  }
}
