"use client";

import React, { useRef, useState } from "react";
import { Check, ShieldAlert, X } from "lucide-react";
import { Draft, blogApi, notifyDraftsChanged } from "@/lib/blogApi";
import { ErrorBox, Notice, StatusBadge, btn, input } from "@/components/blog/ui";
import { warningInfo } from "@/components/studio/labels";

interface Props { draft: Draft; canReview: boolean; userId: string; dirty: boolean; onChange: (d: Draft) => void }

export function ReviewPanel({ draft, canReview, userId, dirty, onChange }: Props) {
  const [comment, setComment] = useState(""); const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>(null);
  const [ack, setAck] = useState(false);
  const lock = useRef(false);
  const open = draft.status === "DRAFT";
  const own = draft.created_by === userId;
  const serious = draft.warnings.filter((w) => warningInfo(w).severity === "high");
  async function decide(decision: "APPROVE" | "REJECT") {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError(null);
    try { onChange(await blogApi.review(draft.id, decision, comment.trim())); notifyDraftsChanged(); } catch (e) { setError(e); } finally { setBusy(false); lock.current = false; }
  }
  const disabled = !canReview || own || busy || dirty || comment.trim().length < 3;
  const evaluation = !!draft.is_evaluation;               // evaluation drafts can never be approved for publication (the API refuses it too)
  const approveBlocked = evaluation || (serious.length > 0 && !ack);

  return (
    <div className="space-y-5">
      <section aria-label="Review state" className="rounded-xl border border-line bg-subtle/60 p-3.5">
        <div className="flex items-center justify-between gap-2"><span className="text-sm font-semibold text-ink">Human review</span><StatusBadge status={draft.status} /></div>
        {open ? <p className="mt-1.5 text-xs leading-relaxed text-ink-2">A reviewer other than the requester must approve or reject this draft before it can be used.</p>
          : <div className="mt-1.5 space-y-1 text-xs text-ink-2">
              <p>{draft.status === "APPROVED" ? "Approved" : "Rejected"} by <strong className="font-medium text-ink">{draft.reviewer_id}</strong>{draft.reviewed_at ? ` on ${new Date(draft.reviewed_at).toLocaleString()}` : ""}.</p>
              {draft.review_comment && <blockquote className="border-l-2 border-line-strong pl-2.5 italic">“{draft.review_comment}”</blockquote>}
            </div>}
      </section>

      {evaluation && <Notice tone="warn"><strong className="font-semibold">Evaluation draft.</strong> {draft.evaluation_notice || "Written from unapproved sample knowledge and a proposed Brand Constitution."} It cannot be approved here: use your feedback to improve it, or reject it.</Notice>}
      {!open && draft.status === "APPROVED" && <Notice tone="info">Approval records that the text is acceptable. <strong className="font-medium">It has not been published anywhere</strong>; this system never publishes. Export the article to use it.</Notice>}

      {open && (
        <section aria-label="Review decision">
          <h3 className="mb-2 text-sm font-semibold text-ink">Your decision</h3>
          {!canReview && <p className="mb-2 text-xs text-ink-3">Only a reviewer can decide.</p>}
          {canReview && own && <Notice tone="warn" className="mb-2">You requested this draft, so you cannot review it. Ask a different reviewer.</Notice>}
          {canReview && dirty && <Notice tone="warn" className="mb-2">Save or discard your edits before reviewing.</Notice>}
          <label htmlFor="rv-comment" className="sr-only">Review comment</label>
          <textarea id="rv-comment" className={`${input} min-h-[84px]`} value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Add a review comment (required, at least 3 characters)." disabled={!canReview || own || busy} />
          {serious.length > 0 && canReview && !own && (
            <label className="mt-3 flex items-start gap-2 rounded-lg border border-danger/25 bg-danger-soft p-2.5 text-xs text-ink">
              <input type="checkbox" className="mt-0.5 accent-[rgb(var(--danger))]" checked={ack} onChange={(e) => setAck(e.target.checked)} />
              <span><ShieldAlert className="mr-1 inline h-3.5 w-3.5 text-danger" />I have read the {serious.length} serious content check{serious.length > 1 ? "s" : ""} (unsupported or restricted claims) and still approve this text. Rejecting does not need this.</span>
            </label>
          )}
          <div className="mt-3"><ErrorBox error={error} /></div>
          <div className="mt-3 grid grid-cols-2 gap-2">
            <button className={`${btn} bg-ok text-white hover:opacity-90`} disabled={disabled || approveBlocked} title={evaluation ? "Evaluation drafts cannot be approved for publication" : undefined} onClick={() => void decide("APPROVE")}><Check className="h-4 w-4" /> Approve</button>
            <button className={`${btn} border border-danger/40 bg-surface text-danger hover:bg-danger-soft`} disabled={disabled} onClick={() => void decide("REJECT")}><X className="h-4 w-4" /> Reject</button>
          </div>
          <p className="mt-2 text-[11px] text-ink-3">Approving does not publish anything.</p>
        </section>
      )}
    </div>
  );
}
