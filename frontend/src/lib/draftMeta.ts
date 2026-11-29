import { Draft, DraftSummary, blogApi } from "@/lib/blogApi";

export const wordCount = (md: string) => (md.replace(/[#*_>`\-\[\]()]/g, " ").trim().match(/\S+/g) || []).length;
export const readingMinutes = (words: number) => Math.max(1, Math.round(words / 220));

/** First real paragraph of the article, for cards and previews. */
export function excerptOf(md: string, max = 170): string {
  const para = md.split(/\n{2,}/).map((p) => p.trim()).find((p) => p && !p.startsWith("#") && !/^[-*\d]/.test(p)) || "";
  const clean = para.replace(/\*\*?|__?|`/g, "").replace(/\[([^\]]+)\]\([^)]*\)/g, "$1").replace(/\s+/g, " ");
  return clean.length > max ? `${clean.slice(0, max).replace(/\s+\S*$/, "")}…` : clean;
}

export function relativeTime(iso: string): string {
  const diff = (Date.now() - new Date(iso).getTime()) / 1000;
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} h ago`;
  if (diff < 86400 * 7) return `${Math.floor(diff / 86400)} d ago`;
  return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

/** index of the suggestion used as hero (first one that has generated an image, else the first). */
export const heroIndex = (d: Pick<Draft, "image_suggestions">) => {
  const i = d.image_suggestions.findIndex((s) => s.asset);
  return i >= 0 ? i : 0;
};

// Module-level caches so the sidebar, overview and library share one fetch per draft / image.
const details = new Map<string, Promise<Draft>>();
export const loadDetail = (id: string, force = false) => {
  if (force || !details.has(id)) details.set(id, blogApi.get(id).catch((e) => { details.delete(id); throw e; }));
  return details.get(id)!;
};
export const invalidateDetail = (id: string) => details.delete(id);

const thumbs = new Map<string, Promise<string>>();
export const loadThumb = (draftId: string, index: number, stamp: string) => {
  const k = `${draftId}:${index}:${stamp}`;
  if (!thumbs.has(k)) thumbs.set(k, blogApi.fetchBlob(`/drafts/${draftId}/images/${index}`).then((b) => URL.createObjectURL(b)).catch((e) => { thumbs.delete(k); throw e; }));
  return thumbs.get(k)!;
};

export type { DraftSummary };
