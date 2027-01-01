<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Custom themes

Ops ships with eight themes: Light, Dark, Jefferies (amber section bars, a
column of section buttons and cut corners), Occupation (colour blocks
with black seams and segmented meters) and Collective (glowing green
nodes, gold lines and beaded meters), all three original sci-fi looks,
and Island Base (a light 1960s seaside-modern look: sand and cream,
lagoon teal, coral and palm green, pill-shaped section bars and striped
bands), Vaporwave (a dark 1980s-revival look: a sunset sky with a
striped sun sinking into a cyan grid, see-through tiles and neon pink,
purple and cyan section bars), and Sortie (a black and amber command
room: bracketed tiles over a faint honeycomb, hazard stripes, and red kept
for trouble). You can add your own as JSON files in a folder the hub reads:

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
  frames) or `occupation` (the same font; aqua and dusty-rose colour
  blocks with black seams, angular tiles, segmented meters and chevron
  section bars) or `collective` (system fonts; neon-green rings and glows,
  thin gold lines, capsule shapes and beaded meters) or `island` (Light's
  layout in sand, cream, teal and coral, with striped bands) or `vaporwave`
  (Dark's layout over a sunset sky, sun and grid, in neon pink, purple and
  cyan) or `sortie` (a condensed font; amber outlines, square corners and
  hazard stripes on black). Your tokens override
  the base's. Themes written for 0.11 with the base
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
| `group-title-spacing` | letter spacing of section titles |
| `group-head-section`, `group-head-padding`, `group-head-radius`, `group-head-color` | fill the whole section head (title and buttons) with the section colour, so the title becomes the frame's top bar |
| `group-head-inset`, `group-elbow` | how far the head reaches left to join the frame's left bar, and the size of the inside curve where they meet |
| `section-nav` | `block` shows a column of section buttons beside the dashboard (hidden on narrow screens) |
| `section-nav-width`, `section-nav-gap`, `section-nav-radius`, `section-nav-item-height`, `section-nav-text` | that column's size and buttons |
| `tile-radius`, `tile-height` | tile corners, and the smallest tile height (tiles in a row share a height) |
| `tile-clip`, `stat-clip`, `section-clip` | a CSS `clip-path` such as `polygon(…)` for cut corners on tiles, stat boxes and section bars and buttons; `none` by default |
| `callout-radius`, `icon-button-radius` | corners of banners and callouts (several lines of text, so not a pill), and of the icon buttons in the header and dialogs |
| `stat-bg`, `stat-radius`, `stat-value-color` | the boxes service stats sit in |
| `tile-bg` | the tile background: a colour or a CSS gradient |
| `tile-band`, `tile-band-height` | a band along each tile's top edge (a colour or gradient); `0px` high by default |
| `tile-critical-band`, `banner-critical-bg` | the band on tiles whose state is critical (the same as `tile-band` by default; needs a `tile-band-height`), and the background of critical banners |
| `bar-height`, `bar-radius`, `bar-mask` | meter bars; `bar-mask` is a CSS mask such as `repeating-linear-gradient(110deg, #000 0 7px, transparent 7px 10px)` that cuts track and fill into segments |
| `group-head-mask`, `group-head-pattern-opacity`, `group-head-link-bg` | a pattern in the section colour behind the section head, drawn through a CSS mask (shows beside the title when `group-title-grow` is `0 1 auto`), and a background for links in the head so they stay readable over it |
| `header-band`, `header-band-height` | a band along the bottom of the header |
| `logo-color`, `logo-style`, `logo-shadow` | the Ops name in the header: its colour, `italic` or `normal`, and a CSS `text-shadow` for a glow |
| `page-bg` | the page behind everything: a colour or CSS gradients; add `fixed` to keep it still while the page scrolls. Defaults to `color-bg` (a theme that sets `page-bg` doesn't follow a later `color-bg` change) |
| `page-horizon`, `page-sun`, `page-sun-mask`, `page-sun-size` | a half-disc (a colour or gradient) rising from a horizon line (`62vh` by default), fixed to the screen; `page-sun-mask` is a CSS mask that can cut it into bands. Off by default |
| `page-floor`, `page-floor-mask` | a floor below the horizon tilted away in perspective, such as two `repeating-linear-gradient`s for a grid, and a mask to fade it in. Off by default |

Themes may use only fonts the browser already has or that Ops bundles
(Antonio, through the jefferies or occupation base; Barlow Condensed,
through the sortie base): Ops loads nothing from outside.
Don't use other people's trademarks, logos or fonts in a theme you share.

## Background image

Any theme can show an image behind the dashboard: open the theme menu and
choose **Background image…**. Upload a PNG, JPEG or WebP of up to 3 MB
(a WebP 1920 pixels across is plenty) and set how strongly it shows; tiles
stay solid, so a low strength keeps them easy to read. The image is kept in
the hub's database and copied to a standby with the rest of the setup. SVG
isn't accepted, because it can carry scripts.
