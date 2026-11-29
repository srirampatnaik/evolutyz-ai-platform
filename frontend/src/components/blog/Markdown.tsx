import React from "react";

// Minimal, safe markdown view: builds React elements only (no dangerouslySetInnerHTML), so raw HTML stays inert text.
// Supports headings, paragraphs, bold/italic, inline code, links (http/https/mailto only), lists, quotes, rules, fenced code.
const safeHref = (h: string) => (/^(https?:\/\/|mailto:)/i.test(h) ? h : null);

function inline(text: string, keyBase: string): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  const re = /(`([^`]+)`|\[([^\]]+)\]\(([^)\s]+)\)|\*\*(.+?)\*\*|\*(.+?)\*)/g;
  let last = 0; let m: RegExpExecArray | null; let i = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const k = `${keyBase}-${i++}`;
    if (m[2] !== undefined) out.push(<code key={k}>{m[2]}</code>);
    else if (m[3] !== undefined) { const h = safeHref(m[4]); out.push(h ? <a key={k} href={h} target="_blank" rel="noopener noreferrer">{m[3]}</a> : m[3]); }
    else if (m[5] !== undefined) out.push(<strong key={k}>{m[5]}</strong>);
    else out.push(<em key={k}>{m[6]}</em>);
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

/** Removes the leading "# Title" line, for views that render the title separately. */
export function stripTitle(source: string): string {
  return source.replace(/^\s*#\s+.*\n?/, "");
}

/** `afterHeading` lets the studio place a figure under a section heading (images live in the article, not below it). `afterTitle` follows the H1. */
export function Markdown({ source, className = "prose-article", afterHeading, afterTitle }: { source: string; className?: string; afterHeading?: (text: string) => React.ReactNode; afterTitle?: React.ReactNode }) {
  const blocks: React.ReactNode[] = [];
  let para: string[] = []; let items: string[] = []; let listTag: "ul" | "ol" | "" = ""; let quote: string[] = [];
  let code: string[] | null = null;
  const flushPara = () => { if (para.length) { blocks.push(<p key={`p${blocks.length}`}>{inline(para.join(" "), `p${blocks.length}`)}</p>); para = []; } };
  const flushQuote = () => { if (quote.length) { blocks.push(<blockquote key={`q${blocks.length}`}>{inline(quote.join(" "), `q${blocks.length}`)}</blockquote>); quote = []; } };
  const flushList = () => {
    if (items.length) {
      const Tag = listTag === "ol" ? "ol" : "ul";
      blocks.push(<Tag key={`l${blocks.length}`}>{items.map((t, n) => <li key={n}>{inline(t, `l${blocks.length}-${n}`)}</li>)}</Tag>);
      items = [];
    }
    listTag = "";
  };
  const flushAll = () => { flushPara(); flushList(); flushQuote(); };
  for (const raw of source.split("\n")) {
    const line = raw.trimEnd();
    if (/^```/.test(line.trim())) {
      if (code === null) { flushAll(); code = []; } else { blocks.push(<pre key={`c${blocks.length}`}><code>{code.join("\n")}</code></pre>); code = null; }
      continue;
    }
    if (code !== null) { code.push(raw); continue; }
    const h = /^(#{1,4})\s+(.*)$/.exec(line); const b = /^\s*[-*+]\s+(.*)$/.exec(line); const n = /^\s*\d+[.)]\s+(.*)$/.exec(line); const q = /^>\s?(.*)$/.exec(line);
    if (h) {
      flushAll();
      blocks.push(React.createElement(`h${Math.min(h[1].length, 4)}`, { key: `h${blocks.length}` }, inline(h[2], `h${blocks.length}`)));
      const extra = h[1].length === 2 ? afterHeading?.(h[2].trim()) : h[1].length === 1 ? afterTitle : null;
      if (extra) blocks.push(<React.Fragment key={`x${blocks.length}`}>{extra}</React.Fragment>);
    }
    else if (/^(-{3,}|\*{3,})$/.test(line.trim())) { flushAll(); blocks.push(<hr key={`r${blocks.length}`} />); }
    else if (q) { flushPara(); flushList(); quote.push(q[1]); }
    else if (b || n) { flushPara(); flushQuote(); const tag = b ? "ul" : "ol"; if (listTag && listTag !== tag) flushList(); listTag = tag; items.push((b || n)![1]); }
    else if (!line.trim()) flushAll();
    else { flushList(); flushQuote(); para.push(line.trim()); }
  }
  if (code !== null) blocks.push(<pre key="cend"><code>{code.join("\n")}</code></pre>);
  flushAll();
  return <div className={className}>{blocks}</div>;
}
