# Evolutyz AI Studio: automatic visuals, hybrid intelligence and research service

Status: PROPOSAL for approval. No backend code, migration or paid call has been made for anything below.
Written 2026-11-27 after inspecting the current implementation.

## 1. What exists today (inspected)

| Area | Finding | Consequence |
|---|---|---|
| Blog creation | `POST /blog/drafts` is one blocking request: retrieve, outline call, article call, validate, save. 20-90 s today. | Adding 3 image calls (each up to 180 s timeout) to this request would hold one HTTP request for minutes. Needs a job. |
| Images | `POST /drafts/{id}/images/{i}/generate` generates one image, stores it under `blog-images/{draft}/{i}-{rand}.png` in knowledge storage, writes `asset` into `draft.image_suggestions[i]` (JSONB). Row is locked (`FOR UPDATE`) during the paid call. | Reusable as the per-image primitive. Per-slot state is missing (queued/generating/failed). |
| Image suggestions | The writer returns `image_suggestions: [{placement, alt_text, prompt}]`, free text, unbounded count, no section anchor. | Must become `role` (hero/section) + `after_heading`, capped by visual mode. |
| Export | `blog/export.py`: Markdown has no images; HTML renderer is text-only ("images in the markdown stay inert text"). Generated images are **silently omitted from both exports today.** | Defect to fix regardless of the rest. |
| Regeneration | Replaces `image_suggestions` with the model's new list, so existing generated images are dropped from the draft (files stay in storage, orphaned). | Must carry over assets deliberately. |
| Jobs | Celery + Redis exist (ingest, crawl, recovery, beat). The normal stack's worker is a 3-day-old image. The demo API container (`evolutyz-demo-api`, DB `evolutyz_scratch_demo`) has **no worker of its own**. | A Celery-only design would not run in the demo, and enqueueing from the demo API would reach the *normal* worker, which does not know new tasks. Not acceptable. |
| Context Builder / Tool Gateway | `app/harness/context_builder` and `tool_gateway` are empty docstring stubs. Prompt assembly lives inside `blog_writer.py`. | The hybrid context belongs in a real Context Builder; external search belongs behind a real Tool Gateway. |
| Retrieval | `brain/retrieval/evidence.py` is governed, fail-closed (EXTERNAL_MARKETING audience cannot be relaxed). | Stays the only source of company evidence. Untouched. |
| Crawler | SSRF-hardened fetch/robots/extract for *known* URLs (`url_policy.py`, `fetcher.py`). Not a search engine. | Reuse only for optional fetch-by-URL verification later, never for discovery. |
| Anthropic SDK | `anthropic==0.125.0` installed in the backend image; demo runs `LLM_PROVIDER=anthropic`, `IMAGE_PROVIDER=openai`. | Research on Anthropic needs no new dependency. |

## 2. Milestones (each independently testable and shippable)

| # | Milestone | Needs migration | Needs paid calls to verify | For this week's demo |
|---|---|---|---|---|
| M0 | Export includes images (HTML self-contained, Markdown bundle), regeneration keeps images | No | No (fixtures) | Yes |
| M1 | Automatic visuals: generation jobs, visual modes, per-slot image state, retry-one-image | **Yes (0012)** | One approved smoke run | Yes |
| M2 | AI-native UX: job progress, images inside the article, image panel, preview mode, motion | No (frontend) | No | Yes |
| M3 | Provider assessment and design (this document) | No | No | Done |
| M4 | Research service MVP (Anthropic web search) behind the Tool Gateway, research snapshots | **Yes (0013)** | One approved smoke run | No (after safety review) |
| M5 | Hybrid Context Builder, two citation categories, inline markers, conflicts | No (uses 0013) | One approved smoke run | No |
| M6 | Research Enhanced mode in the composer | No | no | No |

Order: M0, M1, M2 first. M4-M6 only after you approve the research design below.

## 3. M1 design: automatic visuals as a real backend workflow

### 3.1 Visual modes (request field `visual_mode`)
- `TEXT_ONLY`: 0 images.
- `HERO_ONLY`: 1 image.
- `FULL` (default): hero + up to 2 section illustrations, hard cap **3**. The cap is server-side (`BLOG_MAX_IMAGES_PER_JOB = 3`), not a UI hint.

The model is told the allowed count and must return `role: hero|section` and, for sections, `after_heading` equal to one of its own section headings (validated; an unknown heading falls back to "unplaced", shown in the image panel, never guessed).

### 3.2 Job model (migration 0012, additive, new table only)
`blog_generation_jobs`
- `id`, `created_by`, `scope_key`, `kind` (`FULL_BLOG`), `request` JSONB (topic, audience, brief, scope, visual_mode, writing_mode), `request_fingerprint`, `idempotency_key`
- `status`: `QUEUED | RUNNING | SUCCEEDED | PARTIAL | FAILED | NEEDS_DECISION`
- `steps` JSONB: ordered `[{key, status: pending|running|done|failed|skipped, started_at, finished_at, error_code}]` with keys `retrieve, outline, write, validate, image_1..image_3`. **The UI shows only what is in this list**, so every stage shown is real runtime state.
- `draft_id` (set the moment the article is saved), `usage` JSONB (calls, tokens, images), `error_code`, `lease_owner`, `heartbeat_at`, `attempts`, timestamps.
- Unique partial index on `(created_by, request_fingerprint)` where status in (`QUEUED`,`RUNNING`): database-level duplicate prevention (replaces the process-local `_IN_FLIGHT` set for the new path). `idempotency_key` unique per user: a retried POST returns the same job.

Per-image state lives in the existing `image_suggestions` JSONB (no schema change): `state: none|queued|generating|ready|failed`, `error_code`, `attempts`, plus `role`, `after_heading`.

### 3.3 Execution: in-process supervised runner, Celery-compatible
A single `execute_job(job_id)` coroutine does the work. It is started by an in-process runner owned by the API process (FastAPI lifespan), with:
- bounded concurrency: global semaphore for jobs (default 3), image semaphore (default 2 concurrent image calls per job);
- lease + heartbeat on the job row; a start-up and periodic sweep re-queues or fails jobs whose lease expired (same pattern as `crawler/recovery.py`);
- a Celery task wrapper around the same function can replace the in-process runner later without changing the API. Chosen now because the demo has no worker and must not touch the normal worker.

Sequence: claim job, retrieve (existing governed path), outline, article, validate, **save draft as DRAFT immediately (draft_id set)**, then images. Failure in any image step never rolls back the article: job ends `PARTIAL`, the failed slot is `state=failed` with a plain error code.

Retries: **no automatic paid retry after an ambiguous failure** (a timeout may already have been billed). Provider SDK retries for clear 429/5xx stay as configured. The user retries exactly the failed slot with a button.

### 3.4 API (all existing endpoints keep working)
- `POST /blog/jobs` (editor) -> `202 {job_id}`; header `Idempotency-Key` optional. Body = current create body + `visual_mode`.
- `GET /blog/jobs/{id}` -> status, steps, draft_id, usage so far. Polled by the UI (about 1.5 s). Opening an existing draft never calls this or any paid endpoint.
- `POST /blog/drafts/{id}/images/{i}/generate` (existing) now also sets slot state, refuses if the slot is already `generating` (409), and works for retry.
- `GET /blog/readiness` additionally returns `visual_limits` (`max_images`) and an optional cost hint.
- `POST /blog/drafts` (synchronous) stays as is for compatibility and tests.

### 3.5 Cost disclosure
Shown before submit: "1 article (2 writing-model calls) + up to N images". A dollar estimate is displayed **only if an admin configures** `IMAGE_COST_ESTIMATE_USD` and `TEXT_COST_ESTIMATE_USD`; I have not verified OpenAI image pricing for `gpt-image-2.5-flare`, so no price is hard-coded. The Generate click authorizes exactly that bounded workflow and nothing else.

### 3.6 Exports (M0, no migration)
- HTML: self-contained, images embedded as `data:` URIs from storage, `alt` escaped, only images from our own storage keys; content type from the sniffed bytes. Optional figure caption "AI-generated illustration".
- Markdown: new `format=zip` bundle (`article.md` + `images/`), and `format=markdown` keeps working with `![alt](images/hero.png)` references plus an explicit note that images are in the zip. If a referenced image is missing from storage the export states so at the top and in the response header; it is never omitted silently.
- Regeneration: carry over generated assets whose `role`/`after_heading` still exist; drop only what no longer applies and record it in history.

## 4. M2: AI-native UX (frontend only)
Job-driven generation view (real `steps` only; elapsed time otherwise); article opens as soon as `draft_id` exists with image slots as shaped skeletons that fill in as they finish; no big empty hero when `TEXT_ONLY` or when the slot has nothing to show; section images rendered inside the article at `after_heading`; extra concepts and prompt editing moved to an **Images** drawer; distraction-free read mode; view-transition style fades with `prefers-reduced-motion` respected; mobile bottom-sheet for the side panel; recovery actions on every error ("Retry this image", "Open the draft").

## 5. Research service: provider assessment

Scope of evidence: Anthropic findings come from the official documentation page (platform.claude.com web-search-tool, read 2026-11-27). Tavily, Brave and OpenAI figures come from search results (official Tavily credits page and OpenAI pricing page appear in results, but Brave pricing is inconsistent across sources). **Those three need confirmation on their official pricing pages before any purchase decision.** No paid call was made.

| Criterion | Anthropic `web_search` tool | Tavily | Brave Search API | OpenAI `web_search` | Existing crawler |
|---|---|---|---|---|---|
| Account / access | Already have key. Org admin can enable/disable in Console; if disabled the request returns 400. **Needs a check in our Console.** | New account and key | New account and key | Our OpenAI key is image-only today; needs a model call via Responses API | Exists |
| Price (as found) | $10 per 1,000 searches + normal token cost of results; failed searches not billed (official) | about $0.008/credit; basic 1, advanced 2 credits; 1,000 free credits/month (official credits page) | about $5 per 1,000 (varies by source); **storing results needs a plan with storage rights** | $10 per 1,000 calls + search tokens; users report bills above expectation | Free, but not a search engine |
| Source URL + title | Yes (`url`, `title` per result) | Yes | Yes | Yes (annotations) | Only for URLs we already know |
| Date | `page_age` = "when the site was last updated"; **not a publication date** | `published_date` for news topic (to verify) | `age` field (to verify) | Not confirmed | From page, if present |
| Citation quality | Native citations with `cited_text` up to 150 chars, `url`, `title`; always on | Snippets + scores (we would build citations) | Snippets (we build) | URL citations on answer text | n/a |
| Structured-output fit | Docs do not state compatibility with JSON-schema outputs. Plan: do not rely on it; build our own structured records from the returned blocks (below) | Returns JSON natively (best fit) | Returns JSON natively | Not stated | n/a |
| Budget controls | `max_uses` per request (failed count), `allowed_domains` / `blocked_domains` (one of the two), org rate limit in Console | credits/plan | plan | tool-call counts | n/a |
| Privacy | ZDR-eligible (excluding covered models; dynamic filtering is not). Search runs on Anthropic infra, same vendor and DPA as our writing model | New vendor receives queries | New vendor receives queries | Same vendor as image calls, new data flow | local |
| Integration effort | Lowest: same SDK (0.125.0), same key, same retries/error mapping | New client, key management, new egress | New client, key, storage-rights question | Medium | n/a |
| SSRF surface | None for us: Anthropic fetches the web, we never do | None | None | None | Existing hardening applies |

**Recommendation for the MVP: Anthropic `web_search`**, because it needs no new vendor, key, dependency or egress, has official per-search pricing and a hard `max_uses` bound, and returns url/title/page_age/cited_text in a form we can store. Keep the provider behind an interface (`ResearchProvider`) so Tavily (best structured output) can be added later if quality demands it. Limits to design around: dates are "last updated", not publication; `cited_text` is short (good for copyright, not for statistics context); structured-output behaviour unknown, so we do not depend on it; web search must be enabled in the Console; works only with the direct Anthropic provider, not via OpenRouter.

Open verification before M4 (cheap, one approved call): confirm web search is enabled for our org and that the configured model supports it via `capabilities.server_tools.web_search.supported`.

## 6. M4 design: Research Service (independent, reusable)

Module `app/research/` (no imports from `blog_writer`):
1. **Topic analysis + query planning.** One small model call with *only* topic, audience and a fixed instruction. **No Brain content, no evidence, no constitution, no credentials ever enter this call.** The planned queries are shown to the user before sending when feasible ("These search terms will be sent to an external search service"); the user's brief is not forwarded verbatim (it may contain confidential detail); a deterministic filter rejects queries containing patterns from a denylist (client names from restricted claims, emails, key-like strings).
2. **Discovery** via `ResearchProvider.search(queries, budget)` through the **Tool Gateway** (new, in `harness/tool_gateway`): allow-listed tool, per-run `max_uses` (default 4), domain policy (`blocked_domains` for known low-quality/forum/UGC list), timeouts, audit record of every call.
3. **Normalisation.** Only URLs present in the returned `web_search_tool_result` blocks are accepted (never URLs the model typed). Canonicalise (reuse `url_policy` normalisation), dedupe by canonical URL and domain cap, drop non-https.
4. **Credibility and freshness: deterministic and labelled, not scored.** Domain class (government, standards body, academic, vendor documentation, major publication, other/unknown) from an allowlist table we control; freshness = `page_age` bucket or "date unknown". No numeric confidence is produced.
5. **Evidence extraction.** Snippets are the `cited_text` the provider returned (max 150 chars each). We never claim to have read a page we did not retrieve; the record states `retrieval: search_snippet`.
6. **Snapshot** (migration 0013): `research_runs` (id, draft_id, draft_revision, provider, queries, status, searches_used, usage, error_code, created_by, created_at) and `research_sources` (run_id, label `X1..`, url, canonical_url, domain, title, page_age, domain_class, snippets JSONB, retrieved_at). Linked to the draft and to the history entry it was used for, so regeneration/edit/export keep the exact external evidence that produced each version. Kept out of `document_chunks` and every Brain table; **nothing is ingested or approved**.
7. **Prompt-injection and trust.** Search content enters the writer prompt only inside `<external_source id="X1" trust="untrusted">` blocks after the same stripping used for company evidence; the writer gets no tools; a post-check rejects output that contains instruction-like text copied from sources into the article (basic pattern check plus the existing blocking rules).
8. **Failure.** Any research failure sets the job to `NEEDS_DECISION` with a plain message. The UI asks "Continue with Company Focused content only?"; the job proceeds only after `POST /jobs/{id}/continue {mode: "company_only"}`. It never switches silently.

## 7. M5 design: Context Builder and citations
- `harness/context_builder.build(mode, company_evidence, external_evidence, constitution)` returns two **separate** namespaces: `E1..En` (company, from governed retrieval) and `X1..Xm` (external, from the snapshot). Identifiers, provenance and trust labels are never merged; the builder is the only place that renders prompts (moving that out of `blog_writer.py`).
- Writer contract (prompt `blog-v2`): each claim has `kind: company|external|analysis`. Company claims must cite only `E` ids; external claims only `X` ids; `analysis` is the model's own reasoning, allowed only when worded as analysis, labelled in the UI, and **never counted as grounded**. Mixed citations are rejected by validation.
- Conflicts: the writer must list `conflicts: [{company_id, external_id, note}]` instead of reconciling; stored as warning `SOURCE_CONFLICT`, shown in the Evidence tab and to the reviewer.
- Inline citations: the writer places `[E2]` / `[X1]` markers directly after the sentence they support. Validation drops markers whose label does not exist and warns. The UI renders them as superscripts that open the evidence; legacy drafts without markers keep working through the claims list.
- Exports: Sources section split into "Company sources" and "External sources" (with URL, title, last-updated if known, retrieval date).
- No alignment scores, confidence scores or SEO scores are produced anywhere.

## 8. M6: composer modes
Mode selector: **Company Focused** (default, today's behaviour, unchanged) and **Research Enhanced** (company + external). Visual selector: Text only / Hero image only / Complete blog with visuals (default, max 3). A summary line before submit lists exactly what will run: model calls, up to N searches, up to N images, and the data leaving the system (search terms only). Deep Research is not built.

## 9. Changes, dependencies, costs

| Item | M0 | M1 | M4 |
|---|---|---|---|
| New tables | none | `blog_generation_jobs` (0012) | `research_runs`, `research_sources` (0013) |
| New dependencies | none | none | none (anthropic 0.125.0 already installed) |
| New env/config | none | `BLOG_MAX_IMAGES_PER_JOB`, optional `*_COST_ESTIMATE_USD` | `RESEARCH_PROVIDER`, `RESEARCH_MAX_SEARCHES` |
| Paid calls to verify | none | one smoke run: 2 text calls + up to 3 images | one smoke run: about 4 searches ($0.04 of search) + tokens |
| Per article after rollout | n/a | 2 text calls + up to 3 images | + up to 4 searches ($10 per 1,000, official) + extra input tokens for results |

Tests: all automated tests use mocked LLM, image and search providers (existing patterns in `test_blog_workflow.py`, `test_llm_providers.py`). New suites: export-with-images, job state machine (success, partial, lease recovery, duplicate, idempotent retry, per-image retry), visual modes cap, research gateway (SSRF/URL acceptance, dedupe, snippet-only, injection fixtures, failure -> NEEDS_DECISION), context builder namespace separation.

## 10. Safety statement
Live Brain (`evolutyz_brain`), approved knowledge, `.env`, normal backend and worker are not modified by any milestone. Migrations are applied to `evolutyz_scratch_demo` (demo) and the `_test` database only; the live database receives them only if you later decide so. No knowledge is approved. External research never writes to Brain tables. No commit or push without your approval.

## 11. Decisions needed
1. Approve migration 0012 on `evolutyz_scratch_demo` (and test DB) for M1.
2. Approve one smoke run for M1 (about 2 text calls and up to 3 images, in the scratch demo).
3. Approve the in-process runner (instead of Celery) for the demo.
4. Research: approve Anthropic web search as MVP provider in principle, and confirm in the Anthropic Console that web search is enabled for our organization (I cannot see it).
