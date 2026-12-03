// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { iconUrl, isMono, parseIndex, parseRef, searchIcons } from "./icons";

const CDN = "https://cdn.example.com";

describe("icon names", () => {
  it("follows the usual dashboard convention", () => {
    expect(parseRef("sonarr")).toEqual({ set: "di", name: "sonarr", ext: "png" });
    expect(parseRef("Sonarr.SVG")).toEqual({ set: "di", name: "sonarr", ext: "svg" });
    expect(parseRef("sh-immich")).toEqual({ set: "sh", name: "immich", ext: "png" });
    expect(parseRef("sh-immich.webp")).toEqual({ set: "sh", name: "immich", ext: "webp" });
    expect(parseRef("mdi-router")).toEqual({ set: "mdi", name: "router", ext: "svg" });
    expect(parseRef("si-github")).toEqual({ set: "si", name: "github", ext: "svg" });
    expect(parseRef("../x")).toBeNull();
    expect(parseRef("https://example.com/x.png")).toBeNull();
    expect(parseRef("")).toBeNull();
    expect(isMono("mdi-router") && isMono("si-github") && !isMono("sonarr")).toBe(true);
  });

  it("builds CDN addresses, or none when icons are off", () => {
    expect(iconUrl(CDN, "sonarr")).toBe(`${CDN}/gh/homarr-labs/dashboard-icons/png/sonarr.png`);
    expect(iconUrl(CDN, "sonarr.svg")).toBe(`${CDN}/gh/homarr-labs/dashboard-icons/svg/sonarr.svg`);
    expect(iconUrl(CDN, "sh-immich")).toBe(`${CDN}/gh/selfhst/icons@main/png/immich.png`);
    expect(iconUrl(CDN, "mdi-router")).toBe(`${CDN}/npm/@mdi/svg@7/svg/router.svg`);
    expect(iconUrl(CDN, "si-github")).toBe(`${CDN}/npm/simple-icons@16/icons/github.svg`);
    expect(iconUrl(null, "sonarr")).toBeNull();
    expect(iconUrl(CDN, null)).toBeNull();
  });
});

describe("icon indexes", () => {
  it("reads each set's own index format", () => {
    const di = parseIndex("di", { png: ["sonarr.png"], svg: ["sonarr.svg", "only-svg.svg"], webp: ["only-webp.webp"] });
    expect(di.map((e) => e.ref).sort()).toEqual(["only-svg.svg", "only-webp.webp", "sonarr"]);
    const sh = parseIndex("sh", [
      { Name: "Immich", Reference: "immich", PNG: "Yes", Light: "Yes", Dark: "No", Category: "Self-Hosted", Tags: "photos" },
    ]);
    expect(sh.map((e) => e.ref)).toEqual(["sh-immich", "sh-immich-light"]);
    expect(sh[0].keywords).toContain("photos");
    const mdi = parseIndex("mdi", [
      { name: "router", aliases: ["network"], tags: [] },
      { name: "old-brand", deprecated: true },
    ]);
    expect(mdi.map((e) => e.ref)).toEqual(["mdi-router"]);
    const si = parseIndex("si", [{ title: "GitHub", slug: "github", aliases: { aka: ["gh"] } }]);
    expect(si).toEqual([{ ref: "si-github", name: "github", set: "si", keywords: "github gh" }]);
    expect(parseIndex("mdi", { unexpected: true })).toEqual([]);
  });

  it("ranks exact names first, then prefixes, then keywords", () => {
    const entries = [
      ...parseIndex("mdi", [
        { name: "router-wireless", aliases: [], tags: [] },
        { name: "router", aliases: [], tags: [] },
        { name: "lan", aliases: ["router network"], tags: [] },
      ]),
      ...parseIndex("di", { png: ["openwrt-router.png"] }),
    ];
    expect(searchIcons(entries, "router").map((e) => e.ref)).toEqual([
      "mdi-router",
      "mdi-router-wireless",
      "openwrt-router",
      "mdi-lan",
    ]);
    expect(searchIcons(entries, "Router Wireless")[0].ref).toBe("mdi-router-wireless");
    expect(searchIcons(entries, "", 2)).toHaveLength(2);
  });
});
