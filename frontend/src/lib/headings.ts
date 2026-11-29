export const normHeading = (t?: string | null) => (t || "").replace(/[#*_`]/g, "").replace(/\s+/g, " ").trim().toLowerCase();
export const articleHeadings = (md: string): string[] => Array.from((md || "").matchAll(/^##\s+(.+?)\s*$/gm)).map((m) => m[1].trim());
export const article_headings_norm = normHeading;

/** Section a slot belongs to. Drafts from before slots existed only carry a free-text placement like "Section: <heading>". */
export function effectiveHeading(slot: { after_heading?: string; placement?: string }, headings: string[]): string {
  if (slot.after_heading) return slot.after_heading;
  const p = normHeading(slot.placement);
  return (p && headings.find((h) => normHeading(h) && p.includes(normHeading(h)))) || "";
}
