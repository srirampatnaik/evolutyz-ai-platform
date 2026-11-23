import React from "react";

// Minimal, safe markdown view: builds React elements only (no dangerouslySetInnerHTML), so raw HTML stays inert text.
function inline(text: string, keyBase: string): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  const re = /(\*\*(.+?)\*\*|\*(.+?)\*)/g;
  let last = 0; let m: RegExpExecArray | null; let i = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    out.push(m[2] !== undefined ? <strong key={`${keyBase}-${i++}`}>{m[2]}</strong> : <em key={`${keyBase}-${i++}`}>{m[3]}</em>);
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export function Markdown({ source }: { source: string }) {
  const blocks: React.ReactNode[] = [];
  let para: string[] = []; let items: string[] = []; let listTag: "ul" | "ol" | "" = "";
  const flushPara = () => { if (para.length) { blocks.push(<p key={`p${blocks.length}`} className="text-slate-700 leading-7 mb-4">{inline(para.join(" "), `p${blocks.length}`)}</p>); para = []; } };
  const flushList = () => {
    if (items.length) {
      const Tag = listTag === "ol" ? "ol" : "ul";
      blocks.push(<Tag key={`l${blocks.length}`} className={`mb-4 pl-6 space-y-1 text-slate-700 ${listTag === "ol" ? "list-decimal" : "list-disc"}`}>
        {items.map((t, n) => <li key={n}>{inline(t, `l${blocks.length}-${n}`)}</li>)}</Tag>);
      items = [];
    }
    listTag = "";
  };
  for (const raw of source.split("\n")) {
    const line = raw.trimEnd();
    const h = /^(#{1,3})\s+(.*)$/.exec(line); const b = /^\s*[-*]\s+(.*)$/.exec(line); const n = /^\s*\d+[.)]\s+(.*)$/.exec(line);
    if (h) {
      flushPara(); flushList();
      const cls = h[1].length === 1 ? "text-3xl font-bold text-slate-900 mb-4" : h[1].length === 2 ? "text-xl font-semibold text-slate-900 mt-8 mb-3" : "text-lg font-semibold text-slate-900 mt-6 mb-2";
      blocks.push(React.createElement(`h${h[1].length}`, { key: `h${blocks.length}`, className: cls }, inline(h[2], `h${blocks.length}`)));
    } else if (b || n) {
      flushPara(); const tag = b ? "ul" : "ol"; if (listTag && listTag !== tag) flushList(); listTag = tag; items.push((b || n)![1]);
    } else if (!line.trim()) { flushPara(); flushList(); }
    else { flushList(); para.push(line.trim()); }
  }
  flushPara(); flushList();
  return <div>{blocks}</div>;
}
