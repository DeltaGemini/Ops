// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { parseBlocks, parseInline, safeHref } from "./markdown";

describe("parseInline", () => {
  it("handles code, emphasis and links", () => {
    expect(parseInline("a `b*c*` **bold** *em* [x](https://example.internal/y)")).toEqual([
      { t: "text", v: "a " },
      { t: "code", v: "b*c*" },
      { t: "text", v: " " },
      { t: "strong", c: [{ t: "text", v: "bold" }] },
      { t: "text", v: " " },
      { t: "em", c: [{ t: "text", v: "em" }] },
      { t: "text", v: " " },
      { t: "link", href: "https://example.internal/y", c: [{ t: "text", v: "x" }] },
    ]);
  });

  it("refuses unsafe links and turns images into links", () => {
    expect(parseInline("[bad](javascript:alert(1))").some((n) => n.t === "link")).toBe(false);
    expect(parseInline("[bad](javascript:alert)")).toEqual([{ t: "text", v: "bad" }]);
    expect(parseInline("![shot](https://example.internal/a.png)")).toEqual([
      { t: "link", href: "https://example.internal/a.png", c: [{ t: "text", v: "[shot]" }] },
    ]);
    expect(safeHref("data:text/html,x")).toBeNull();
  });

  it("links bare URLs without trailing punctuation and keeps snake_case", () => {
    expect(parseInline("see https://example.internal/x. my_var_name")).toEqual([
      { t: "text", v: "see " },
      { t: "link", href: "https://example.internal/x", c: [{ t: "text", v: "https://example.internal/x" }] },
      { t: "text", v: ". my_var_name" },
    ]);
  });
});

describe("parseBlocks", () => {
  it("parses release-note structure and drops HTML", () => {
    const md = [
      "## Changes",
      "",
      "- one",
      "  - nested",
      "- two",
      "  continued",
      "",
      "<details><summary>More</summary>",
      "text <b>here</b>",
      "</details>",
      "",
      "```",
      "<script>x</script>",
      "```",
      "<script>alert(1)</script>",
      "> quoted",
      "---",
      "1. first",
    ].join("\n");
    const b = parseBlocks(md);
    expect(b.map((x) => x.t)).toEqual(["h", "list", "p", "code", "quote", "hr", "list"]);
    const list = b[1] as Extract<(typeof b)[number], { t: "list" }>;
    expect(list.items.map((i) => i.depth)).toEqual([0, 1, 0]);
    expect(list.items[2].c).toEqual([{ t: "text", v: "two continued" }]);
    expect(b[2]).toEqual({ t: "p", c: [{ t: "text", v: "More text here" }] });
    expect(b[3]).toEqual({ t: "code", v: "<script>x</script>" }); // shown as text, never run
  });
});

describe("hidden elements", () => {
  it("drops script and style content, even unclosed or mid-line", () => {
    expect(parseBlocks("a <script>x()</script> b")).toEqual([{ t: "p", c: [{ t: "text", v: "a  b" }] }]);
    expect(parseBlocks("<style>\n.x{}\n</style>\nkept")).toEqual([{ t: "p", c: [{ t: "text", v: "kept" }] }]);
    expect(parseBlocks("text\n<script>\nnever closed")).toEqual([{ t: "p", c: [{ t: "text", v: "text" }] }]);
  });
});
