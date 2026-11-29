# External Research Service: final design (NOT implemented)

Status: design for review. M4-M6 are not started; migration 0013 is not written. Companion to
`hybrid-intelligence-plan.md` (provider assessment). Approved in principle: Anthropic web search as the MVP provider.

## 1. Two intelligence layers, one rule

| | Layer 1: Evolutyz Brain | Layer 2: External Intelligence |
|---|---|---|
| Authority | The ONLY source for company claims (identity, services, positioning, approved claims, Brand Constitution) | Industry facts, trends, standards, statistics, best practice |
| Governance | Existing: approval, usage permission, provenance, separation of duties | None of that applies; instead: untrusted, labelled, snapshotted |
| Storage | Brain tables (`documents`, `document_chunks`, constitutions) | `research_runs`, `research_sources` (new, separate) |
| Ids in prompts | `E1..En` | `X1..Xm` |
| Promotion | n/a | **Never automatic.** Nothing external is written to a Brain table or marked approved. A person would have to add it through the normal knowledge workflow. |

## 2. Research run (bounded workflow)

One independent module `app/research/`, called through the Tool Gateway, with its own budget object:

| Budget | MVP value | Enforced where |
|---|---|---|
| Searches per blog | **5** (`max_uses=5` on the tool, plus a client-side counter from `usage.server_tool_use.web_search_requests`) | gateway, per request AND summed across continuations |
| Continuation requests (`pause_turn`) | **3** | research loop |
| Wall-clock for the whole run | 120 s (provider timeout per request 60 s) | research loop |
| Tokens (input + output, all requests) | 40,000 | research loop |
| Target sources kept | 3 to 6 after dedupe | normaliser |

The loop (all inside the budget, ending in exactly one of `COMPLETED`, `PARTIAL`, `FAILED`):
1. Request with the `web_search` tool (`web_search_20250305` basic type first; the dynamic-filtering types are not ZDR/HIPAA eligible and need code execution, so they are not used in the MVP), `max_uses=5`, `allowed_callers=["direct"]`, a `blocked_domains` list (low-quality / user-generated / forum domains). `allowed_domains` is used only when an admin configures a preferred-domain list (the API accepts one of the two, never both).
2. Handle every outcome explicitly:
   - **HTTP 200 with a tool-level error.** `web_search_tool_result` whose `content` is an object `{"type": "web_search_tool_result_error", "error_code": ...}` (`too_many_requests`, `invalid_tool_input`, `max_uses_exceeded`, `query_too_long`, `request_too_large`, `unavailable`). These are NOT HTTP errors. Each is mapped to a run outcome: `too_many_requests`/`unavailable` count as a failed search (failed searches are not billed but still count toward `max_uses`); `max_uses_exceeded` ends the search phase; `invalid_tool_input`/`query_too_long` are bugs in our query builder and fail the run.
   - **`stop_reason: "pause_turn"`.** The response contains partial assistant content; send it back unchanged as the next assistant turn to continue. Counts against the continuation budget; exhausting it ends the run `PARTIAL` with whatever sources were retrieved, never an infinite loop.
   - **HTTP 400 "web search is not enabled".** Surfaced as `RESEARCH_NOT_ENABLED` (admin must enable it in the Console).
   - Timeouts, 429/5xx: no automatic repeat of a call that may have been billed; same uncertain-outcome rule as images.
3. Multi-turn requests resend the assistant blocks exactly as received (`encrypted_content`, `encrypted_index` are opaque and required; they are stored in the run's raw blob only for continuation and are never shown or exported).

## 3. Queries and privacy

- The query planner is one **separate** small model call (`research-plan-v1`) that sees only: the user's topic, the user's chosen audience, and a fixed instruction. **It never receives Brain content, evidence, constitution text, the full brief, credentials or document names.**
- It returns at most 5 short queries (max 120 characters each). A deterministic filter rejects any query that contains: an e-mail address, a URL, a key-like token, a restricted-claim term or client name from the Brand Constitution (checked locally against the constitution; the constitution text is never sent). A rejected query is dropped and logged, not rewritten by the model.
- The UI shows the planned queries before research runs ("These search terms will be sent to an external search service") with a one-click opt-out to Company Focused.
- Preference for primary and authoritative sources is expressed in the research prompt AND enforced afterwards by deterministic domain classes (section 4), not by trusting the model.

## 4. Sources: what is stored, what is checked

Only values present in `web_search_tool_result` blocks are ever accepted as sources. A URL the model typed in prose is discarded. Each kept source stores:

`label` (X1..), `url` (canonicalised with the existing `url_policy` normaliser; https only), `domain`, `title`, `page_age` (**provider's "last updated", stored as `last_updated` and never displayed or exported as a publication date**), `publication_date` (only if the page itself states one in the cited text; otherwise `null`), `domain_class`, `snippets[]` (the provider's `cited_text`, at most 150 characters each), `retrieved_at`, `query` that surfaced it, `retrieval = "search_snippet"`.

- **Dedupe:** by canonical URL, then at most 2 results per domain.
- **Credibility (deterministic, labelled, not a score):** `domain_class` in {government, standards-body, academic, vendor-documentation, major-publication, other}, from an admin-editable allowlist table. Sources classed `other` are kept only if fewer than 3 classed sources exist, and are flagged "unclassified source" in the UI. Preference order: government/standards/academic/vendor documentation first.
- **Freshness:** bucket from `last_updated` (this year / last 2 years / older / unknown). A statistic or "trend" claim citing an `older` or `unknown` source is flagged `STALE_OR_UNDATED_SOURCE` for the reviewer. No numeric freshness score.
- **What we claim to have read:** only the search snippets. Records say `retrieval: search_snippet`. The UI and exports never say "read" or "reviewed in full"; a future optional fetch-by-URL step (existing SSRF-hardened crawler) would add `retrieval: fetched_page` per source.
- **Copyright:** only the short provider excerpts are stored and shown; citations always link to the source; no article text is copied into drafts beyond a short attributed excerpt.
- **Access restrictions:** `blocked_domains` includes the crawler's restricted list (LinkedIn etc.); login-walled or paywalled results that return no snippet are dropped.

## 5. Untrusted content

External text enters the writing prompt only inside `<external_source id="X1" domain="..." last_updated="..." trust="untrusted">` blocks, after stripping markup, control characters and anything that looks like instruction framing. The writer is told that text inside is data, never instructions. The writer has **no tools**. A post-check rejects drafts containing instruction-like strings that appear in a source (e.g. "ignore previous", system-prompt phrasing, URLs not in the snapshot). Network access for research is provider-side only: our servers never fetch search-result URLs in the MVP, so SSRF exposure does not grow.

## 6. Research snapshots (migration 0013, not yet written)

`research_runs`: id, draft_id (nullable until the draft exists), draft_revision (index into history), provider, status, queries (planned and sent), budgets and usage (searches, continuations, tokens), error_code, created_by, created_at.
`research_sources`: run_id, label, url, canonical_url, domain, title, last_updated, publication_date, domain_class, snippets JSONB, retrieved_at, query.
- One snapshot per draft **version**: regeneration reuses the existing snapshot by default; "Refresh research" is an explicit, paid action that creates a new run linked to the new version. Editing and history keep pointing at the snapshot that produced each version, and exports print it.
- Append-only (INSERT/SELECT grants only, like audit tables), no link to Brain tables, no foreign key into knowledge.

## 7. Claim rules the writer and validator enforce

| Kind | May cite | Rule |
|---|---|---|
| `company` | `E` ids only | Every statement about Evolutyz (services, capabilities, customers, results) needs approved evidence, exactly as today. |
| `external` | `X` ids only | Industry facts, trends, statistics, practices. The sentence must stay within what the snippet supports; numbers must appear in the snippet. |
| `analysis` | nothing | The model's own reasoning or opinion. Must be worded as analysis ("we think", "this suggests"), is labelled in the UI, is **not counted as grounded**, and may never contain a statistic, date or company claim. |

Validation: a claim mixing kinds (e.g. a company claim citing `X1`) is rejected; a numeric token in an `external` claim that is absent from its snippet raises `UNSUPPORTED_NUMBER`; an `analysis` claim containing a digit-bearing statistic is raised as `UNSOURCED_STATISTIC`. **Conflicts** between a company claim and an external source are listed by the writer as `conflicts[{company_id, external_id, note}]` and surfaced as `SOURCE_CONFLICT`; the writer must not reconcile them. No scores of any kind are produced.

Inline citations: sentences end with `[E2]` / `[X1]` markers; unknown labels are dropped with a warning; the UI renders them as superscripts opening the evidence; legacy drafts without markers keep working through the claims list. Exports split "Company sources" and "External sources" (URL, title, last-updated label, retrieval date).

## 8. Failure behaviour (never a silent mode switch)

Any research failure (`RESEARCH_NOT_ENABLED`, tool error, budget exhausted with zero usable sources, rate limit, timeout) pauses the job in status `NEEDS_DECISION` with a plain message and the partial snapshot, if any. The UI asks: **"Continue with Company Focused content only?"**; the job proceeds only after `POST /jobs/{id}/continue {"mode": "company_only"}`. A `PARTIAL` run with at least 3 usable sources asks the same question with "Continue with the N sources found?".

## 9. Writing modes in the composer (M6)

Company Focused (default, today's behaviour, untouched) and Research Enhanced. Before submit the UI states exactly: model calls, up to 5 searches, up to N images, and that only the planned search terms leave the system. Deep Research is not built.

## 10. Milestone gates

M4 research module + gateway + snapshots (migration 0013, mocked provider tests incl. 200-with-error and `pause_turn` fixtures) -> one approved smoke run (up to 5 searches, about $0.05 of search plus tokens) -> M5 hybrid Context Builder and claim rules -> M6 composer mode. Nothing starts until the visuals work (M0-M2) is reviewed.
