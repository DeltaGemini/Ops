// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * A small Markdown renderer for release notes. It understands the parts
 * release notes use (headings, lists, quotes, code, emphasis, links) and
 * builds React elements only: HTML in the source is dropped, never inserted,
 * links must be http(s), and images become links (nothing is loaded from
 * outside the hub).
 */
import type { ReactNode } from "react";

export type Inline =
  | { t: "text"; v: string }
  | { t: "code"; v: string }
  | { t: "strong"; c: Inline[] }
  | { t: "em"; c: Inline[] }
  | { t: "link"; href: string; c: Inline[] };

export type Block =
  | { t: "h"; level: number; c: Inline[] }
  | { t: "p"; c: Inline[] }
  | { t: "list"; ordered: boolean; items: { depth: number; c: Inline[] }[] }
  | { t: "quote"; c: Inline[] }
  | { t: "code"; v: string }
  | { t: "hr" };

const TAG = /<\/?[A-Za-z][^>]*>|<!--[\s\S]*?-->/g;

export function safeHref(url: string): string | null {
  try {
    const u = new URL(url);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch {
    return null;
  }
}

// Order matters: code first (its content is literal), then images and links,
// bare URLs, bold, italics.
const INLINE =
  /(`+)([\s\S]*?[^`])\1(?!`)|!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)|\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)|(https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"])|\*\*([\s\S]+?)\*\*|__([\s\S]+?)__|\*([^*\s][^*]*?)\*|(?<![A-Za-z0-9])_([^_\s][^_]*?)_(?![A-Za-z0-9])/g;

export function parseInline(text: string): Inline[] {
  const out: Inline[] = [];
  const push = (v: string) => {
    if (!v) return;
    const last = out[out.length - 1];
    if (last?.t === "text") last.v += v;
    else out.push({ t: "text", v });
  };
  let at = 0;
  for (const m of text.matchAll(INLINE)) {
    push(text.slice(at, m.index));
    at = (m.index ?? 0) + m[0].length;
    const [, , code, imgAlt, imgUrl, linkText, linkUrl, bare, b1, b2, i1, i2] = m;
    if (code !== undefined) out.push({ t: "code", v: code.trim() || code });
    else if (imgUrl !== undefined) {
      const href = safeHref(imgUrl);
      const label = imgAlt || "image";
      if (href) out.push({ t: "link", href, c: [{ t: "text", v: `[${label}]` }] });
      else push(label);
    } else if (linkUrl !== undefined) {
      const href = safeHref(linkUrl);
      const c = parseInline(linkText);
      if (href) out.push({ t: "link", href, c });
      else out.push(...c);
    } else if (bare !== undefined) {
      const href = safeHref(bare);
      if (href) out.push({ t: "link", href, c: [{ t: "text", v: bare }] });
      else push(bare);
    } else if (b1 !== undefined || b2 !== undefined) out.push({ t: "strong", c: parseInline(b1 ?? b2) });
    else if (i1 !== undefined || i2 !== undefined) out.push({ t: "em", c: parseInline(i1 ?? i2) });
  }
  push(text.slice(at));
  return out;
}

/** Appends inline nodes, merging neighbouring text. */
function append(target: Inline[], nodes: Inline[]): void {
  for (const n of nodes) {
    const last = target[target.length - 1];
    if (n.t === "text" && last?.t === "text") last.v += n.v;
    else target.push(n.t === "text" ? { ...n } : n);
  }
}

const LIST = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;

export function parseBlocks(source: string): Block[] {
  const blocks: Block[] = [];
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  let para: string[] = [];
  const flush = () => {
    const text = para.join(" ").replace(TAG, "").trim();
    if (text) blocks.push({ t: "p", c: parseInline(text) });
    para = [];
  };
  for (let i = 0; i < lines.length; i++) {
    const raw = lines[i];
    const fence = /^\s*(```|~~~)/.exec(raw);
    if (fence) {
      flush();
      const code: string[] = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith(fence[1]); i++) code.push(lines[i]);
      blocks.push({ t: "code", v: code.join("\n") });
      continue;
    }
    const hidden = /<(script|style)\b/i.exec(raw);
    if (hidden) {
      // Drop the whole element, not just its tags.
      const end = new RegExp(`</${hidden[1]}\\s*>`, "i");
      let rest = raw.slice(hidden.index);
      while (!end.test(rest) && i + 1 < lines.length) rest = lines[++i];
      const after = rest.split(end).slice(1).join("");
      const before = raw.slice(0, hidden.index);
      lines[i] = before + after;
      if (!(before + after).trim()) continue;
      i--;
      continue;
    }
    const line = raw.replace(TAG, "");
    if (!line.trim()) {
      if (raw.trim() === "" || para.length) flush();
      continue;
    }
    const h = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line);
    if (h) {
      flush();
      blocks.push({ t: "h", level: h[1].length, c: parseInline(h[2]) });
      continue;
    }
    if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) {
      flush();
      blocks.push({ t: "hr" });
      continue;
    }
    const q = /^\s{0,3}>\s?(.*)$/.exec(line);
    if (q) {
      flush();
      const prev = blocks[blocks.length - 1];
      const c = parseInline(q[1]);
      if (prev?.t === "quote") append(prev.c, [{ t: "text", v: " " }, ...c]);
      else blocks.push({ t: "quote", c });
      continue;
    }
    const li = LIST.exec(line);
    if (li) {
      flush();
      const ordered = /\d/.test(li[2]);
      const depth = Math.min(3, Math.floor(li[1].replace(/\t/g, "  ").length / 2));
      const prev = blocks[blocks.length - 1];
      const item = { depth, c: parseInline(li[3]) };
      if (prev?.t === "list" && (prev.ordered === ordered || depth > 0)) prev.items.push(item);
      else blocks.push({ t: "list", ordered, items: [item] });
      continue;
    }
    const prev = blocks[blocks.length - 1];
    if (!para.length && prev?.t === "list" && /^\s+\S/.test(line)) {
      // A wrapped list item.
      const last = prev.items[prev.items.length - 1];
      append(last.c, [{ t: "text", v: " " }, ...parseInline(line.trim())]);
      continue;
    }
    para.push(line.trim());
  }
  flush();
  return blocks;
}

function inlines(nodes: Inline[]): ReactNode[] {
  return nodes.map((n, i) => {
    switch (n.t) {
      case "text":
        return n.v;
      case "code":
        return <code key={i}>{n.v}</code>;
      case "strong":
        return <strong key={i}>{inlines(n.c)}</strong>;
      case "em":
        return <em key={i}>{inlines(n.c)}</em>;
      case "link":
        return (
          <a key={i} href={n.href} target="_blank" rel="noreferrer noopener">
            {inlines(n.c)}
          </a>
        );
    }
  });
}

export function Markdown({ source }: { source: string }) {
  return (
    <div className="markdown">
      {parseBlocks(source).map((b, i) => {
        switch (b.t) {
          case "h": {
            // Release notes sit under the release's own heading.
            const Tag = `h${Math.min(6, b.level + 3)}` as "h4";
            return <Tag key={i}>{inlines(b.c)}</Tag>;
          }
          case "p":
            return <p key={i}>{inlines(b.c)}</p>;
          case "quote":
            return <blockquote key={i}>{inlines(b.c)}</blockquote>;
          case "code":
            return (
              <pre key={i}>
                <code>{b.v}</code>
              </pre>
            );
          case "hr":
            return <hr key={i} />;
          case "list": {
            const Tag = b.ordered ? "ol" : "ul";
            return (
              <Tag key={i}>
                {b.items.map((it, j) => (
                  <li key={j} data-depth={it.depth || undefined}>
                    {inlines(it.c)}
                  </li>
                ))}
              </Tag>
            );
          }
        }
      })}
    </div>
  );
}
