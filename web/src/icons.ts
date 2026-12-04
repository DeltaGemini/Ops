// SPDX-License-Identifier: AGPL-3.0-or-later
// Tile icons. Like other homelab dashboards, Ops bundles no icon sets: the
// browser loads them from a public CDN (jsDelivr unless the hub sets another
// with OPS_ICON_CDN, or none). Names follow the usual convention:
//
//   sonarr, sonarr.svg   Dashboard Icons (PNG unless a format is given)
//   sh-immich[.svg]      selfh.st icons (PNG unless a format is given)
//   mdi-router           Material Design Icons (single colour)
//   si-github            Simple Icons (single colour)
//   up-0123456789ab      an icon uploaded to the hub (PNG or WebP), served by the hub

export type IconSet = "di" | "sh" | "mdi" | "si";

export const ICON_SETS: { id: IconSet; label: string; licence: string }[] = [
  { id: "di", label: "Dashboard Icons", licence: "Apache-2.0" },
  { id: "sh", label: "selfh.st", licence: "CC-BY-4.0" },
  { id: "mdi", label: "Material Design", licence: "Apache-2.0" },
  { id: "si", label: "Simple Icons", licence: "CC0-1.0, brand terms apply" },
];

const REF = /^[a-z0-9][a-z0-9._+-]{0,127}$/;

export interface ParsedRef {
  set: IconSet | "up";
  name: string;
  ext: "svg" | "png" | "webp";
}

export function parseRef(input: string | null | undefined): ParsedRef | null {
  const ref = (input ?? "").trim().toLowerCase();
  if (!REF.test(ref)) return null;
  const up = ref.match(/^up-([a-f0-9]{12})$/);
  if (up) return { set: "up", name: up[1], ext: "png" };
  const m = ref.match(/^(.*?)(?:\.(svg|png|webp))?$/)!;
  let name = m[1];
  const ext = m[2] as ParsedRef["ext"] | undefined;
  for (const set of ["mdi", "si", "sh"] as const) {
    if (name.startsWith(`${set}-`) && name.length > set.length + 1) {
      name = name.slice(set.length + 1);
      // Single-colour sets only come as SVG.
      return { set, name, ext: set === "sh" ? ext ?? "png" : "svg" };
    }
  }
  return name ? { set: "di", name, ext: ext ?? "png" } : null;
}

/** Paths are the ones jsDelivr serves; a mirror set with OPS_ICON_CDN must
 * serve the same. Major versions are pinned so names stay stable. */
export function iconUrl(cdn: string | null | undefined, ref: string | null | undefined): string | null {
  const p = parseRef(ref);
  // Uploaded icons come from the hub itself, even with the CDN off.
  if (p?.set === "up") return `/api/v1/icons/uploaded/${p.name}`;
  if (!cdn || !p) return null;
  const name = encodeURIComponent(p.name);
  switch (p.set) {
    case "di":
      return `${cdn}/gh/homarr-labs/dashboard-icons/${p.ext}/${name}.${p.ext}`;
    case "sh":
      return `${cdn}/gh/selfhst/icons@main/${p.ext}/${name}.${p.ext}`;
    case "mdi":
      return `${cdn}/npm/@mdi/svg@7/svg/${name}.svg`;
    case "si":
      return `${cdn}/npm/simple-icons@16/icons/${name}.svg`;
  }
}

export function isMono(ref: string | null | undefined): boolean {
  const p = parseRef(ref);
  return p?.set === "mdi" || p?.set === "si";
}

// --- the picker's index --------------------------------------------------------

export interface IconEntry {
  ref: string;
  name: string;
  set: IconSet;
  keywords: string;
}

const INDEXES: Record<IconSet, string> = {
  di: "/gh/homarr-labs/dashboard-icons/tree.json",
  sh: "/gh/selfhst/icons@main/index.json",
  mdi: "/npm/@mdi/svg@7/meta.json",
  si: "/npm/simple-icons@16/data/simple-icons.json",
};

type Json = Record<string, unknown>;
const str = (v: unknown) => (typeof v === "string" ? v : "");
const list = (v: unknown) => (Array.isArray(v) ? v.map(str) : []);

/** Turns each set's own index file into entries. Exported for tests. */
export function parseIndex(set: IconSet, data: unknown): IconEntry[] {
  const out: IconEntry[] = [];
  const add = (name: string, ref: string, keywords = "") => {
    if (parseRef(ref)) out.push({ ref, name, set, keywords: keywords.toLowerCase() });
  };
  if (set === "di" && data && typeof data === "object") {
    // { png: ["x.png"], svg: [...], webp: [...] }
    const files = data as Record<string, unknown>;
    const formats = new Map<string, Set<string>>();
    for (const ext of ["png", "svg", "webp"]) {
      for (const f of list(files[ext])) {
        const n = f.replace(/\.[a-z]+$/, "").toLowerCase();
        if (!formats.has(n)) formats.set(n, new Set());
        formats.get(n)!.add(ext);
      }
    }
    for (const [n, exts] of formats) add(n, exts.has("png") ? n : `${n}.${exts.has("svg") ? "svg" : "webp"}`);
  } else if (set === "sh" && Array.isArray(data)) {
    for (const e of data as Json[]) {
      const ref = str(e.Reference).toLowerCase();
      if (!ref) continue;
      const kw = [e.Name, e.Category, e.Tags].map(str).join(" ");
      const png = str(e.PNG) !== "No";
      add(ref, `sh-${ref}${png ? "" : ".svg"}`, kw);
      if (str(e.Light) === "Yes") add(`${ref}-light`, `sh-${ref}-light${png ? "" : ".svg"}`, kw);
      if (str(e.Dark) === "Yes") add(`${ref}-dark`, `sh-${ref}-dark${png ? "" : ".svg"}`, kw);
    }
  } else if (set === "mdi" && Array.isArray(data)) {
    for (const e of data as Json[]) {
      // Deprecated icons may disappear in the next major version.
      if (e.deprecated) continue;
      const n = str(e.name);
      add(n, `mdi-${n}`, [...list(e.aliases), ...list(e.tags)].join(" "));
    }
  } else if (set === "si") {
    const entries = Array.isArray(data) ? data : ((data as Json)?.icons as unknown[]) ?? [];
    for (const e of entries as Json[]) {
      const slug = str(e.slug);
      if (!slug) continue;
      const aka = list((e.aliases as Json | undefined)?.aka);
      add(slug, `si-${slug}`, [str(e.title), ...aka].join(" "));
    }
  }
  return out;
}

const cache = new Map<string, Promise<IconEntry[]>>();

/** Loads one set's index (once per page load; the browser caches the file). */
export function loadIndex(cdn: string, set: IconSet): Promise<IconEntry[]> {
  const key = `${cdn}|${set}`;
  let p = cache.get(key);
  if (!p) {
    p = fetch(cdn + INDEXES[set], { credentials: "omit", referrerPolicy: "no-referrer" })
      .then((r) => {
        if (!r.ok) throw new Error(`${r.status}`);
        return r.json();
      })
      .then((data) => parseIndex(set, data));
    p.catch(() => cache.delete(key));
    cache.set(key, p);
  }
  return p;
}

const flat = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "");

/** Best matches first: exact name, name prefix, name contains, keyword. */
export function searchIcons(entries: IconEntry[], query: string, limit = 60): IconEntry[] {
  const q = flat(query);
  const words = query.toLowerCase().trim();
  const scored: [number, number, IconEntry][] = [];
  for (const e of entries) {
    const n = flat(e.name);
    let rank: number;
    if (!q) rank = 4;
    else if (n === q) rank = 0;
    else if (n.startsWith(q)) rank = 1;
    else if (n.includes(q)) rank = 2;
    else if (words && e.keywords.includes(words)) rank = 3;
    else continue;
    scored.push([rank, e.name.length, e]);
  }
  scored.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2].name.localeCompare(b[2].name));
  return scored.slice(0, limit).map((s) => s[2]);
}
