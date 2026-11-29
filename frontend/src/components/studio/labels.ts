import { Warning, WARNING_LABELS } from "@/lib/blogApi";

/** Human-readable text for backend codes. No numbers or scores are invented here. */
export const PROVENANCE: Record<string, string> = {
  INTERNAL_CURATED: "Curated by Evolutyz",
  PUBLIC_CRAWLED: "Public website",
};
export const provenanceLabel = (p?: string) => (p ? PROVENANCE[p] || p.replace(/_/g, " ").toLowerCase() : "");

export const SOURCE_TYPE: Record<string, string> = { WEBSITE: "Website", BLOG: "Blog", INTERNAL_DOCUMENT: "Evolutyz document", DOCUMENT: "Document" };
export const humanize = (v?: string | null) => (v ? v.replace(/_/g, " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase()) : "");

export const WARNING_PLAIN: Record<string, { title: string; help: string }> = {
  UNGROUNDED_CLAIM: { title: "Claim without supporting evidence", help: "The writer made a statement that no approved source supports. Edit or remove it before approving." },
  RESTRICTED_CLAIM: { title: "Restricted claim", help: "The text touches a claim the Brand Constitution restricts. A reviewer should check it carefully." },
  BANNED_PHRASE: { title: "Discouraged phrase", help: "The text uses wording the Brand Constitution asks writers to avoid." },
  EDITED_AFTER_GENERATION: { title: "Edited by a person", help: "Citations describe the generated version; edited passages may no longer match their sources." },
};
export function warningInfo(w: Warning) {
  const meta = WARNING_LABELS[w.type] || { label: w.type, severity: "medium" as const };
  const plain = WARNING_PLAIN[w.type];
  return { severity: meta.severity, title: plain?.title || meta.label, help: plain?.help, detail: (w.claim || w.phrase || w.note) as string | undefined };
}

export const REFINEMENTS = [
  { label: "Improve the introduction", text: "Rewrite the introduction so it opens with the reader's problem and gets to the point faster. Keep the rest of the article and its facts unchanged." },
  { label: "Make it more engaging", text: "Make the article more engaging: stronger opening lines, more varied sentences and clearer transitions, without adding claims that are not supported by the sources." },
  { label: "Simplify the language", text: "Simplify the language: shorter sentences, plainer words, and explain any acronym on first use. Keep the meaning unchanged." },
  { label: "Make it more professional", text: "Make the tone more professional and authoritative for senior enterprise technology leaders, in line with the Brand Constitution." },
  { label: "Shorten the article", text: "Shorten the article by roughly a quarter. Remove repetition and keep every section that carries the main argument." },
  { label: "Strengthen the conclusion", text: "Strengthen the conclusion with a clear takeaway and a call to action that follows the Brand Constitution's CTA guidelines." },
];
