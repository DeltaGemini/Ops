<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Custom themes

Ops ships with four themes: Light, Dark, Console (an original sci-fi look)
and Jefferies (amber section bars, a column of section buttons and cut
corners). You can add your own as JSON files in a folder the hub reads:

```yaml
    environment:
      OPS_THEMES_DIR: /themes
    volumes:
      - /etc/ops/themes:/themes:ro
```

Each file is one theme; its file name (without `.json`, lowercase letters,
digits and dashes) is the theme's id. New files appear in the theme menu
after the hub restarts. On a standby, put the same files in its folder too:
theme files aren't copied between hubs (the choice of theme is).

## The file

```json
{
  "label": "Amber panels",
  "base": "occupation",
  "swatches": ["#0c0905", "#e8a33d", "#c8642a"],
  "tokens": {
    "color-bg": "#0c0905",
    "color-accent": "#e8a33d",
    "color-section-1": "#e8a33d",
    "color-section-2": "#c8642a",
    "group-title-section": "100%",
    "section-nav": "block",
    "section-nav-width": "11rem"
  }
}
```

- `label`: the name in the theme menu.
- `base`: the built-in theme it builds on: `light`, `dark` (default),
  `jefferies` (a condensed font, uppercase titles and rounded colour-blocked
  frames) or `occupation` (the same font, amber, with cut corners). Your
  tokens override the base's. Themes written for 0.11 with the base
  `console` get `jefferies`.
- `swatches`: up to five colours shown in the menu.
- `tokens`: design tokens, by their CSS variable name without `--ops-`.
  Values may not contain `;`, `{`, `}`, `<`, `>`, `\`, `url(` or
  `@import`, and are at most 200 characters.

Every colour, font, spacing value and corner shape in Ops comes from these
tokens (see `web/src/styles/tokens.css` for the full list and defaults).
Keep readable contrast for the healthy, warning and critical colours.

## Useful tokens

| Token | What it does |
|---|---|
| `color-bg`, `color-surface`, `color-surface-2`, `color-text`, `color-text-muted`, `color-border`, `color-accent` | the main palette |
| `color-healthy`, `color-warning`, `color-critical` (and `-bg`) | status colours |
| `color-section-1` … `color-section-8` | a colour per section, in order, repeating after eight |
| `group-frame-top`, `group-frame-left`, `group-radius`, `group-padding` | a coloured frame along the top and left of each section, in its section colour |
| `group-title-section` | how much of the section colour fills the section title: `0%` (none) to `100%` (a solid bar) |
| `group-title-grow` | `1 1 auto` stretches the title bar across the section |
| `group-title-color`, `group-title-padding`, `group-title-radius` | the title's text colour and shape |
| `section-nav` | `block` shows a column of section buttons beside the dashboard (hidden on narrow screens) |
| `section-nav-width`, `section-nav-gap`, `section-nav-radius`, `section-nav-item-height`, `section-nav-text` | that column's size and buttons |
| `tile-radius`, `tile-height` | tile corners, and the smallest tile height (tiles in a row share a height) |
| `tile-clip`, `stat-clip`, `section-clip` | a CSS `clip-path` such as `polygon(…)` for cut corners on tiles, stat boxes and section bars and buttons; `none` by default |
| `stat-bg`, `stat-radius`, `stat-value-color` | the boxes service stats sit in |

Themes may use only fonts the browser already has or that Ops bundles
(Antonio, through the jefferies or occupation base): Ops loads nothing from outside.
Don't use other people's trademarks, logos or fonts in a theme you share.
