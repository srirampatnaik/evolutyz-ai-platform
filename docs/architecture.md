# Evolutyz AI Marketing Platform — System Architecture

## 1. Executive Summary & Vision

The **Evolutyz AI Marketing Platform** is a centralized, enterprise-grade AI system designed to power all marketing operations for Evolutyz. Rather than building disconnected, single-purpose AI wrappers, this platform implements a unified cognitive infrastructure that ensures consistent brand voice, factual enterprise alignment, strict governance, and compounding organizational learning across all marketing channels.

### Core Architectural Principle: Thin Agents, Fat Brain

```mermaid
flowchart TD
    subgraph Brain["EVOLUTYZ BRAIN (Fat Brain - Shared Knowledge Core)"]
        BC["Brand Constitution<br/>(Tone, Rules, Perspectives)"]
        KB["Knowledge Base<br/>(Hybrid RAG & pgvector)"]
        FM["Feedback Memory<br/>(Human Edits & Critiques)"]
        EX["Approved Exemplars<br/>(Gold-Standard Content)"]
        ST["Shared Retrieval Tools<br/>(Semantic & BM25 Search)"]
    end

    subgraph Harness["AI HARNESS (Deterministic Control Plane)"]
        CB["Context Builder & Prompt Assembler"]
        TG["Tool Gateway & External Proxy"]
        PM["Permission Matrix & Policy Engine"]
        GR["Guardrails (Input/Output Safety & Schema Validation)"]
        BU["Execution Budgets & Token Observability"]
        VR["Versioning, Auditing & Rollback Engine"]
    end

    subgraph Agents["MARKETING AGENTS (Thin Agents - Workflows)"]
        BA["Blog Writing Agent<br/>(Initial Agent)"]
        LA["LinkedIn Post Agent<br/>(Future)"]
        EA["Email Marketing Agent<br/>(Future)"]
        SA["SEO Optimization Agent<br/>(Future)"]
    end

    subgraph External["LLMs & External Services"]
        OR["OpenRouter / LLM Providers<br/>(Claude, GPT, Gemini)"]
        EM["Configurable Embedding Provider"]
        DB[(PostgreSQL + pgvector)]
        RD[(Redis Queue & Cache)]
    end

    Agents -->|"Declare Workflow Steps"| Harness
    Harness -->|"Context Queries"| Brain
    Brain <-->|"Vector / Relational Storage"| DB
    Harness -->|"Controlled Calls"| OR
    Harness -->|"Embeddings"| EM
    Harness -->|"Task Dispatch"| RD
    Harness -->|"Validated Artifacts"| Agents
```

Under this architecture:
- **The Brain is Fat:** It holds all institutional knowledge, brand rules, historical feedback, and exemplar content. It persists and grows continuously.
- **The Agents are Thin:** Agents do not hold proprietary prompts, embedded secrets, or hardcoded knowledge. They are declarative LangGraph workflows specifying deterministic stages (e.g., Outline $\rightarrow$ Research $\rightarrow$ Draft $\rightarrow$ Polish).
- **The Harness is Deterministic:** Code controls what the LLM sees (Context Builder), what it can execute (Tool Gateway), what policies it must satisfy (Permissions & Guardrails), and how much compute it may consume (Execution Budgets).

---

## 2. Component Architecture Breakdown

### 2.1 Evolutyz Brain

The Brain provides persistent, shared domain intelligence:

1. **Brand Constitution** (implemented in Milestone 2 — see §2.1.1):
   - Formal, version-controlled rules for identity, positioning, voice/tone, terminology, banned phrases, approved vs. restricted claims, CTAs, content and visual guidelines.
   - Separate **brand scopes**: `corporate` and `product:<slug>`; product messaging is never mixed into corporate content.
   - Only an explicitly approved, active version is ever served to agents.
2. **Knowledge Base (RAG):**
   - Multi-source document repository (whitepapers, service capabilities, case studies, technology competencies).
   - **Ingestion (Milestone 3, implemented — see §2.1.2):** upload, validation, original-file storage, extraction, cleaning and chunking.
   - Chunked storage in PostgreSQL; `pgvector` dense indexing combined with full-text search for hybrid lexical-semantic retrieval arrives in Milestone 4.
3. **Feedback Memory:**
   - Captures human editorial corrections, approvals, rejections, and stylistic feedback.
   - Converts editor critiques into few-shot guidance so subsequent generations avoid repeated errors.
4. **Approved Exemplars:**
   - Catalog of gold-standard blog posts, thought leadership articles, and high-performing social copy.
   - Provides concrete stylistic anchors to eliminate generic LLM prose.
5. **Shared Retrieval Tools:**
   - High-performance retrieval endpoints consumed exclusively through the AI Harness.

#### 2.1.1 Brand Constitution Module

Code: `backend/app/brain/constitution/` (service + `brand.get_rules` interface), `app/models/brand_constitution.py`, `app/schemas/brand.py`, `app/api/v1/endpoints/brand.py`.

**Lifecycle**

```
DRAFT --submit--> IN_REVIEW --approve--> APPROVED (active) --superseded--> ARCHIVED
                      \--reject--> REJECTED
```

- **Draft:** editable by users with the `brand_editor` role. Scope-isolation rules are checked on every write.
- **Submit:** completeness is validated — a brand name, at least one source reference, every approved claim cited to a known source, and no term both preferred and banned.
- **Approve / reject:** requires the `brand_reviewer` role. The author cannot approve or reject their own version (separation of duties). Rejection requires a comment. All decisions are recorded in `brand_constitution_events`.
- **Activation:** approving a version archives the previously active version of the *same scope* in the same transaction. The database guarantees one active version per scope and that a version is active exactly when it is `APPROVED`.

**Version management**
- Version numbers are allocated per scope under a per-scope advisory lock.
- Approved and archived versions are immutable (service checks + database trigger). A change always creates a **new DRAFT** — `POST /brand/constitutions` with `base_constitution_id` copies an existing version as the starting point.
- **Restore** (`POST /brand/constitutions/{id}/restore`) copies an earlier approved version into a *new draft* (`restored_from_id`), which must go through review and approval again. Nothing is rolled back in place.

**Scope isolation:** `corporate` content may not contain `product_positioning`; a product constitution may only describe its own product. `get_rules` never falls back across scopes.

**Authentication and authorization**
- **Secure defaults:** `ENVIRONMENT` defaults to `production` and `DEV_AUTH_ENABLED` defaults to `false`. In that configuration every brand endpoint returns 401 (`AUTHENTICATION_REQUIRED`) until a real identity provider is plugged into `app/core/auth.py::get_current_principal`.
- **Development-only header auth** (`app/core/dev_auth.py`: `X-Dev-User-Id`, `X-Dev-Roles`) is honoured only when **both** `DEV_AUTH_ENABLED=true` is set explicitly **and** `ENVIRONMENT` is exactly `development` or `testing`. In every other situation the headers grant nothing. Local development therefore needs `ENVIRONMENT=development` and `DEV_AUTH_ENABLED=true` in the (untracked) `.env`; `docker-compose.yml` passes `DEV_AUTH_ENABLED` through (default `false`).
- A missing/blank `X-Dev-User-Id` is rejected with 401; a user with no recognised role gets 403. Unknown role names are ignored.
- **Roles:** `brand_editor` creates, edits, submits and restores versions; `brand_reviewer` approves and rejects. Either role can read.
- **Separation of duties:** the author of a version can neither approve nor reject it (403, code `SEPARATION_OF_DUTIES`), even if they hold both roles.
- **Audit:** every lifecycle action and every effective draft edit is recorded in `brand_constitution_events`, ordered by a database sequence.

**Integration with the AI Harness and future agents**

```python
from app.brain.constitution import brand
rules = await brand.get_rules("corporate")        # or "product:<slug>"
# -> NormalizedConstitution(scope, version, approval_status, rules, source_references, effective_date)
```

`get_rules` returns only the active approved constitution. If none exists it raises `NoApprovedConstitutionError` (HTTP 404, code `NO_APPROVED_CONSTITUTION`, with the scope in `details`) — rules are never invented or substituted. The Context Builder (later milestone) will call this once per run, pin the returned `version` in the run record, and inject `rules` into prompts; agents themselves never query the constitution tables.

#### 2.1.2 Knowledge Ingestion Pipeline

Code: `backend/app/brain/ingestion/` (pipeline stages) and `backend/app/brain/knowledge/` (source/document/job management), exposed under `/api/v1/knowledge`.

```
Upload -> Validate -> Store original -> Queue job ──(Celery/Redis)──> Extract -> Clean -> Chunk -> Persist -> Complete
 (API, fast)                                           (worker, sync SQLAlchemy)
```

- **Validate:** extension allow-list (PDF, DOCX, TXT, Markdown), *real* content sniffing (PDF header, DOCX package structure, UTF-8 text), declared-type consistency, configurable size limit (`INGESTION_MAX_UPLOAD_BYTES`), DOCX zip-bomb guard, filename sanitising.
- **Store original:** behind a `FileStorage` abstraction (`LocalFileStorage` now, owner-only permissions, atomic writes, server-generated keys). An S3/R2 backend can be added without changing the pipeline. API and worker share the directory through the `evolutyz_knowledge_data` Docker volume. PostgreSQL stores only the key and a SHA-256.
- **Duplicates:** identical content is rejected (HTTP 409) per brand scope; the same file may exist once per scope.
- **Parsers** (independent, no OCR): `pypdf` (page numbers, outline headings), `python-docx` (heading styles, tables), plain text, Markdown (ATX/setext headings, fences, front matter).
- **Cleaning:** whitespace/invisible-character normalisation, repeated PDF header/footer removal (only when a line repeats across most pages), empty-section removal. Wording, casing and product terminology are never altered.
- **Chunking:** heading-aware, sentence-boundary, configurable size/overlap (`INGESTION_CHUNK_SIZE`, `INGESTION_CHUNK_OVERLAP`); records heading path, page range and chunk index.
- **Failure handling:** documents with no usable text, or that are corrupt or encrypted, **fail visibly** (error code + message on the document and job); they are never silently accepted. Transient infrastructure errors retry automatically with backoff; document errors do not. Jobs are idempotent (atomic claim, atomic chunk replacement), and `POST /knowledge/jobs/{id}/retry` re-queues failed or stuck jobs up to `INGESTION_MAX_ATTEMPTS`.
- **Untrusted content:** every ingested document is treated as untrusted data. Text is stored and chunked verbatim, never executed or interpreted as instructions, and chunks carry `trust: untrusted_source_data` so later stages (retrieval, Context Builder) can fence it from system instructions.
- **Authorization:** `knowledge_editor` creates sources, uploads and retries; `knowledge_reviewer` approves/rejects sources (not their own) and can read `RESTRICTED` content; the same development-only header auth rules as the Brand Constitution apply (see §2.1.1).
- **Out of scope (later milestones):** embeddings, vector/hybrid search, reranking, RAG answering, website crawling, OCR.

#### 2.1.3 Public Website & URL Ingestion

Code: `backend/app/brain/crawler/` (policy, fetcher, robots, discovery, extractor, engine, versioning) and `backend/app/brain/knowledge/crawl_service.py`; API under `/api/v1/knowledge`. Only **public** sources supplied by the project owner; no internal systems.

```
Register source -> reviewer approves -> POST /sources/{id}/crawl -> Celery crawl job
  seed URLs -> domain check -> robots.txt -> discovery (sitemap, index, feeds, links)
  -> fetch -> extract (Trafilatura/BeautifulSoup) -> metadata -> hash/dedupe/version
  -> EXISTING ingestion pipeline (Markdown parse -> clean -> chunk -> persist)
```

**Registering and crawling.** `POST /knowledge/sources` with a public URL, a source type and (optionally) `crawl_config`. The source starts `PENDING`; a knowledge reviewer approves it (the creator cannot). Only then can `POST /knowledge/sources/{id}/crawl` (or `POST /knowledge/crawl` with `source_id`) queue a job. `scripts/register_initial_sources.py` registers the owner's initial sources as `PENDING`.

**What may be crawled.** Only the approved source's own host (`www.` ignored; `blogs.x.com` and `www.x.com` are different sites). External links are never fetched; if a link's host belongs to *another approved source in the same brand scope* it is only recorded as a discovered page under that source. Seeds, feeds and sitemap entries must stay on-domain. Limits: depth, page cap, allowed/excluded paths, request delay, time budget — all clamped to global hard limits. Login, account, admin, search, cart, pagination, tracking parameters and static/binary URLs are skipped.

**Respecting restrictions.** `robots.txt` is parsed per RFC 9309 (longest match, wildcards, `$`, group selection) including `Crawl-delay` and `Sitemap`; 401/403 or an unreachable robots file means *deny*. `noindex`/`nofollow` (meta and header) are honoured. HTTP 401/403, login walls, CAPTCHA/bot challenges and paywall-style blocks are recorded (`BLOCKED`) and **never bypassed**. Requests identify as `EvolutyzBrainBot`, are rate-limited per host, retried with exponential backoff, and HTTP 429 `Retry-After` is honoured (repeated 429s abort the crawl). **LinkedIn and other login-walled platforms** (`CRAWL_RESTRICTED_DOMAINS`) can be registered (`APPROVED_ACCESS_ONLY`) but are never fetched; search-engine result pages are never fetched either. JavaScript rendering (Playwright) is an optional, disabled-by-default fallback: see **JavaScript rendering** below.

**Security.** Only `http`/`https`; no credentials in URLs, no non-standard ports. Every request and every redirect hop is validated: hostname form, DNS resolution (every address must be public — private, loopback, link-local, multicast, reserved and 6to4/mapped forms are blocked), and the connection is pinned to the validated IP (TLS name preserved) so DNS rebinding cannot swap the target. Responses are size-capped on decoded bytes; XML is parsed with entity expansion disabled; env proxies are ignored. Each URL fails independently.

**Provenance and trust.** Each page records original, final and canonical URL, domain, title/description/author, publication and modified dates, fetch time, and the source's trust class (official company/product, approved social, third party). Chunks carry this as `provenance` plus `trust: untrusted_source_data` and `verification: UNVERIFIED`. Third-party content is never treated as verified company fact, and crawled documents are never auto-approved. Hidden text (CSS-hidden, `hidden`, `aria-hidden`) is stripped before extraction; remaining page text is stored verbatim as data and never interpreted as instructions. Company statistics that differ across current pages (founded year, headcount, clients, …) are flagged in `claim_conflicts` with every source preserved.

**Crawl-job recovery.** A worker claims a job atomically and gets a lease token; a background heartbeat (and every page) refreshes `heartbeat_at`, and every state write is conditional on the lease. If the worker dies or the queue message is lost, the job goes *stale* (no heartbeat for 5 minutes / queued for 30 minutes) and is recovered by exactly one conditional `UPDATE`: re-queued (lease cleared, so a zombie worker is fenced out) or failed with `MAX_ATTEMPTS_EXCEEDED` after `CRAWL_MAX_ATTEMPTS`. Recovery runs (a) when a worker starts, (b) every 5 minutes (`CRAWL_RECOVERY_SWEEP_SECONDS`, minimum 30 s) via the `recover_stale_crawls` task, which the dedicated `celery_beat` Compose service schedules and the worker executes (sweeps expire after one interval so they never pile up while no worker is running; **run exactly one Beat instance** because Beat has no leader election: the service has a fixed `container_name` so Compose refuses to scale it, and the worker must not be started with `-B`; the task is idempotent and race-free, so an accidental duplicate would be wasteful but harmless), (c) when someone starts a new crawl (a stale active job is abandoned and replaced, so a source is never locked out), and (d) via `POST /knowledge/crawl-jobs/{id}/retry` for FAILED or stale jobs (permissions re-checked, attempt cap enforced, healthy jobs refused with 409). Re-running is idempotent: pages upsert by URL, unchanged pages are skipped and documents dedupe by content hash. Every recovery is recorded in the job's `events`.

**Concurrent ingestion.** Two workers ingesting identical content (or the same page) race on `uq_documents_scope_content_hash` / `uq_web_page_revisions_*`. The loser's inserts roll back to a SAVEPOINT (the page's pending fetch state survives), its stored objects are removed, and the page is re-evaluated against the winner's committed rows: `DUPLICATE_CONTENT`, `UNCHANGED` or the next revision number. Never an unexpected error, a duplicate document or duplicate chunks. Any *other* integrity error still surfaces.

**Conflict-detection isolation.** Claim-conflict detection runs in a SAVEPOINT inside the document-completion transaction. An application or data error rolls back only the savepoint; the chunks, the revision activation and the `COMPLETED`/`PROCESSED` statuses are kept, the failure is logged with its traceback, and a `CONFLICT_DETECTION_FAILED` warning is recorded on the ingestion job and the document (visible in `GET /knowledge/jobs/{id}`). Serious database failures (lost connection, deadlock, lock timeout, schema errors) are never hidden: they fail/retry the job visibly. Conflicts are recomputed from all current pages on every activation, so the next successful one self-heals.

**One exclusion rule.** `url_policy.exclusion_reason` is the single rule used for seed validation (API and registration), sitemap/feed/link discovery, fetching and reingest. Source-specific `excluded_paths` are explicit restrictions applied to *every* URL including seeds; the built-in heuristics (login/account/admin/search/pagination/static files) and `allowed_paths` apply to *discovered* URLs only, so an explicitly named seed is never dropped by a heuristic, with or without custom exclusions.

**Versions and incremental updates.** Change detection hashes the *extracted* content; unchanged pages (also via ETag / Last-Modified) are skipped. A changed page creates a new revision and document; the previous version is kept (with its chunks) and only marked superseded once the new one is fully processed. Raw HTML is kept as evidence per revision.

#### 2.1.4 Knowledge Governance (public vs curated internal knowledge)

Code: `app/brain/knowledge/governance.py`, `app/brain/retrieval/evidence.py`, `app/brain/crawler/claims.py`; API under `/api/v1/knowledge`.

**Three separate decisions.** `approval_status` = accepted as knowledge. `usage_permission` = may be used as *external marketing* evidence (`INTERNAL_ONLY`, `EXTERNAL_MARKETING_OK`, `REQUIRES_CLIENT_APPROVAL`, `UNDETERMINED`; default `UNDETERMINED`). `access_classification` (on the source) = who may *see* it. An approved document never becomes marketing-usable automatically, and a permitted-but-unapproved one is not retrievable either. Granting `EXTERNAL_MARKETING_OK` requires a **reviewer who is not the document's creator**, a written justification, a `PUBLIC` source and a non-rejected document; any editor may set a more restrictive value. It cannot be set at upload.

**Provenance.** Every document is `PUBLIC_CRAWLED` (fetched by the crawler) or `INTERNAL_CURATED` (uploaded). The class is inherited by every chunk together with a citation-ready `provenance` block; mutable governance state is read from the document at retrieval time.

**Document metadata.** Category, client entity, industry, document date, version label, source filename (`original_filename`), original source URL, approval, permission, provenance and supersession are first-class, filterable fields. Client entities come from a registry (`knowledge_entities`); nothing is inferred for unregistered names.

**Supersession.** A reviewer can make a newer, approved, processed document replace older ones (same brand scope, not older by date). Old documents and their chunks remain fully available; they carry `superseded_at` / `superseded_by_id` / reason, and are excluded from default retrieval and from conflict detection. Only INTERNAL evaluation queries may retrieve them explicitly (`superseded=INCLUDE|ONLY`). Crawled page versions are superseded automatically by the crawler and cannot be changed by hand.

**Entity-scoped conflicts.** Claims are attributed to a *subject*: an explicit registered entity in the sentence, then company self-reference ("we", "our"; "our client" is *not* the company), then an industry cue, then document metadata (document's client, product scope, official company website voice). Anything else is `AMBIGUOUS`: stored, flagged for review (`GET /claims/review`, `POST /claims/{id}/resolve`) and never put into a conflict. Conflicts exist only between claims about the same subject.

**Retrieval isolation.** `EvidenceQuery` / `build_evidence_statement` is the single governed way to select chunks (Milestone 4's vector search must build on it). Every query is bound to one brand scope. The default audience, `EXTERNAL_MARKETING`, is **fail-closed and cannot be relaxed**: it returns only evidence whose document and source are `APPROVED`, whose permission is `EXTERNAL_MARKETING_OK`, whose source is `PUBLIC`, which is processed and **not superseded**. `INTERNAL_ONLY`, `REQUIRES_CLIENT_APPROVAL` and `UNDETERMINED` content is therefore never returned as approved marketing evidence; an attempt to relax these rules raises `EVIDENCE_POLICY_VIOLATION`. The `INTERNAL` audience (evaluation/review) may include other approval states, permissions and historical versions, honours access-classification visibility (`RESTRICTED` only for reviewers and the creator), and every filter (provenance, category, client entity, industry, document) is available to both.

**Audited crawl configuration and source locking.** JavaScript-rendering settings are security-relevant, so they are not editable through the ordinary source endpoints (`POST /sources` rejects `render_js` / `render_allowed_hosts`). They change only through the reviewer-only `PUT /sources/{id}/crawl-config` (`render_js`, `render_allowed_hosts`, mandatory comment): exact lowercase public hostnames only (max 10; no wildcards, schemes, ports, paths, IP literals, restricted platforms, duplicates or the source's own host), `render_allowed_hosts` requires `render_js`, other crawl settings are preserved exactly, and `AUTO`, non-rejected sources only. Each change writes an immutable `knowledge_source_events` row (actor, timestamp, previous and new config, comment) in the same transaction as the change; `GET /sources/{id}/events` reads the trail. The settings are snapshotted into each crawl job's options and only take effect when rendering is also enabled globally (below).

**JavaScript rendering (fallback only).** Many marketing sites are client-side rendered: a plain HTTP fetch returns an empty shell. Rendering is used **only** when all of these hold: `CRAWL_JS_RENDERING_ENABLED=true` (default **false**), the source's `render_js` is true (reviewer-only, audited), robots.txt allowed the page, and the plain extraction found fewer than `CRAWL_MIN_CONTENT_CHARS` characters. It never logs in, fills forms or solves challenges, and conditional GET is not used for render sources. If a source asks for rendering while it is disabled globally the page is skipped with `RENDER_DISABLED` (not a failure).

*Isolation.* Chromium runs in a separate `renderer` container (Playwright 1.60.0 server; image and client pinned; the container is built from a digest-pinned official image) on an **`internal` Docker network**: no route to the internet, to PostgreSQL, Redis, the backend or any secret, no published ports, no environment secrets, non-root (`pwuser`), the **Chromium sandbox enabled** (never `--no-sandbox`), read-only root filesystem, all capabilities dropped except `SYS_CHROOT` (which the sandbox needs), `no-new-privileges`, and Playwright's official seccomp profile (vendored unmodified; it adds only the namespace syscalls the sandbox needs). The worker is the only service on both networks; it has no listening service on the render network and `net.ipv4.ip_forward=0`, so it cannot route between them. `exposeNetwork` is never used and a static test enforces that (together with no `--no-sandbox`, no `route.continue`, no proxy). The internal network is not described as "one-way": the guarantees are the missing route, no DNS, no capabilities and no forwarding.

*Brokering.* The browser does not use the network. Every request it makes is intercepted (`context.route`) and answered by the worker's `RequestBroker`, which applies the crawler's own rules and fetches through `SafeFetcher.fetch_once` (public IPs only, IP pinning, per-hop SSRF checks): GET only; scheme/credentials/port checks; restricted platforms never; an **exact-host allow-list** (the source's own host + the reviewer-approved `render_allowed_hosts`, no wildcards or `www.`/subdomain twins); per-origin robots.txt, **fail closed** for every extra host; cookies and credentials are never forwarded and `Set-Cookie` never reaches the browser. **Redirects are followed by the broker hop by hop (each hop re-validated) and the browser only ever receives the final response**: a spike found that a fulfilled 3xx is followed by Chromium through its own network stack, bypassing interception, so a 3xx is never handed to the browser. WebSockets are blocked in layers: an init script makes them fail in every frame; Playwright's WebSocket routing (registered before any page exists) answers any that get through without connecting to a server; sockets opened from Web Workers are not routed by Playwright and are stopped by the browser having no name resolution (`--host-resolver-rules`) and the container having no egress. Popups are closed, downloads and service workers are disabled.

*Budgets (enforced at runtime).* 30 s per page, 60 brokered requests, 15 MB, 10 redirect hops, 50 rendered pages per crawl job, and at most `CRAWL_RENDER_MAX_CONCURRENT` (2) simultaneous renders cluster-wide (a Redis counter with a TTL). Blocked optional assets (images, fonts, trackers) are recorded (`stats.render_blocked_assets`) without failing the page; a blocked main document, or blocked scripts/XHR that leave the page empty, fails it with `RENDER_BLOCKED`.

*Statuses.* `RENDER_DISABLED` (skip), and failures `RENDERER_UNAVAILABLE`, `RENDER_BUSY`, `RENDER_TIMEOUT`, `RENDER_CRASHED`, `RENDER_BLOCKED`, `RENDER_BUDGET_EXCEEDED`, `RENDER_FAILED`. A failure marks only that page `FAILED`, counts into `pages_failed` and ends the crawl as `COMPLETED_WITH_ERRORS`. Rendered documents go through the unchanged ingestion pipeline and governance: `PENDING` / `UNDETERMINED` / `PUBLIC_CRAWLED`, never marketing-usable until a reviewer says so.

*Verification.* `tests/test_render.py` (policy, broker, budgets, engine integration, static guarantees) needs no browser. `docker exec evolutyz-celery-worker python scripts/verify_renderer.py` drives the real Chromium end to end (31 checks) and prints PASS/FAIL. Enabling needs, in order: set `CRAWL_JS_RENDERING_ENABLED=true` for the worker, start the `renderer` service, then a reviewer enables `render_js` (and any `render_allowed_hosts`) on the specific source through the audited endpoint.

Crawl start, crawl retry and the configuration update all take the **same** `SELECT ... FOR UPDATE` lock on the source row (`lock_source_row`, one shared helper), then check and write inside that transaction. A crawl can therefore never start midway through a configuration change, and a configuration change can never slip in midway through a crawl start; the update is refused while any crawl is `QUEUED` or `RUNNING`, and a started crawl snapshots the configuration it began with.

### 2.2 AI Harness

The AI Harness serves as the deterministic gatekeeper between stochastic LLMs and production systems:

```mermaid
sequenceDiagram
    autonumber
    actor User as Marketer / Editor
    participant Agent as Blog Writing Agent (Thin)
    participant Harness as AI Harness (Deterministic)
    participant Brain as Evolutyz Brain
    participant LLM as OpenRouter (LLM Gateway)

    User->>Agent: Request: "Write blog on Enterprise Data Mesh"
    Agent->>Harness: Request Context for Phase: Outline Generation
    Harness->>Brain: Fetch Brand Constitution & Relevant Exemplars
    Harness->>Brain: Execute Hybrid Search (pgvector + BM25)
    Brain-->>Harness: Return Verified Chunks & Rules
    Harness->>Harness: Run Context Builder (Token Budget & Prompt Assembly)
    Harness->>Harness: Check Permissions & Safety Guardrails
    Harness->>LLM: Dispatch Bound Prompt via OpenRouter
    LLM-->>Harness: Raw Generation
    Harness->>Harness: Validate Output Schema & Guardrail Compliance
    Harness->>Harness: Record Token / Latency Metrics (Langfuse)
    Harness-->>Agent: Deliver Validated Outline
    Agent-->>User: Present Outline for Review
```

The Harness components include:
- **Context Builder:** Deterministically interpolates verified Brain data into prompt templates, eliminating prompt injection and hallucinated context.
- **Tool Gateway:** Restricts LLM tool executions to whitelisted, sandboxed, and permissioned internal calls. Agents cannot execute raw shell commands, SQL, or arbitrary network calls.
- **Permissions:** Granular role-based policies (e.g., Blog Agent can query service knowledge, but cannot modify Brand Constitution).
- **Guardrails:** Pydantic schema validation, regex boundary checks, tone compliance checkers, and brand safety filters.
- **Execution Budgets & Observability:** Hard limits on token counts, execution time, and retry loops; integration with Langfuse for distributed tracing.
- **Versioning & Rollback:** Every modification to the Constitution, prompt templates, or knowledge index is immutable, auditable, and rollback-capable.

### 2.3 Marketing Agents

Agents are thin LangGraph workflows:
- **Blog Writing Agent (Initial Agent):**
  - Stage 1: Topic ideation & angle formulation against Evolutyz domain expertise.
  - Stage 2: Knowledge retrieval & outline generation.
  - Stage 3: Section drafting with explicit exemplar grounding.
  - Stage 4: SEO metadata & keyword density optimization.
  - Stage 5: Editorial review dispatch.
- **Future Agents:**
  - LinkedIn Post Writing Agent.
  - Email Marketing Campaign Agent.
  - SEO Optimization Agent.

---

## 3. Technology Choices & Justification

| Layer | Technology | Justification |
| :--- | :--- | :--- |
| **Frontend Framework** | **Next.js 15 (App Router)** | High-performance server/client rendering, type safety, modular routing, and clean API separation. |
| **Frontend Language** | **TypeScript** | Strict compile-time typing for UI state, agent workflows, and backend API contracts. |
| **Frontend Styling** | **Tailwind CSS** | Utility-first styling with design system consistency and rapid component composition. |
| **Backend Framework** | **FastAPI** | High-performance asynchronous Python framework, automatic OpenAPI documentation, and native Pydantic validation. |
| **Database & Vectors** | **PostgreSQL + pgvector** | Unifies transactional application data with high-dimensional vector embeddings in a single ACID-compliant database, eliminating operational complexity of separate vector databases. |
| **Task Queue & Broker** | **Redis + Celery** | Proven distributed task queue for asynchronous long-running agent workflows, RAG ingestion, and scheduled marketing operations. |
| **Agent Orchestration** | **LangGraph** | Explicit state machines with checkpointing, cycle support, and human-in-the-loop pause/resume semantics. |
| **LLM Gateway** | **OpenRouter** | Vendor-agnostic model routing (Claude 3.5 Sonnet, GPT-4o, Gemini 1.5 Pro) with fallback resilience and cost governance. |
| **Observability** | **Langfuse** | Open-source LLM application tracing, evaluation scoring, token tracking, and latency profiling. |
| **Containerization** | **Docker Compose** | Reproducible, isolated multi-service orchestration with persistent volumes and health checks across environments. |

---

## 4. Communication & Security Architecture

1. **Client-to-Backend:** RESTful JSON APIs versioned under `/api/v1`, validated by Pydantic schemas, with CORS whitelisting.
2. **Backend-to-Database:** SQLAlchemy 2.0 with asynchronous connection pooling (`asyncpg`) for API handlers and synchronous connections (`psycopg2`) for Celery workers. **Role separation:** the backend, worker and Beat connect as the restricted `evolutyz_app` role (no superuser, no ownership, `SELECT`/`INSERT` only on the append-only audit tables, so a compromised service cannot rewrite its own audit trail or disable the triggers). Migrations run in a separate one-shot `migrate` job as `evolutyz_migrator`, which assumes the `NOLOGIN` object owner `evolutyz_owner`; a one-shot `db_provision` job (superuser) prepares the roles first. Credentials live outside the repository (`~/.config/evolutyz/db.env`) and reach only the services that need them. See [database-roles.md](database-roles.md).
3. **Backend-to-Broker:** Celery using Redis for reliable message delivery and state tracking.
4. **Zero-Trust Tool Execution:** Agents do not interact directly with external APIs; all calls pass through the Harness Tool Gateway with rate limiting, timeouts, and circuit breakers.


## Blog Writing Agent (MVP scaffolding)

`app/agents/blog_writer.py` is a thin, deterministic pipeline: `brand.get_rules(scope)` → governed evidence
(`EvidenceQuery.external_marketing`, PostgreSQL full-text search, `search_terms` is additive and can never widen
governance) → outline → article (two model calls through `app/llm/client.py`, OpenRouter in production, a fake in
tests) → deterministic validation (blocking banned phrases / prohibited claims, at least one claim grounded in the
retrieved evidence, no script HTML) → saved as a `DRAFT` in `blog_drafts` for human review.

Fail-closed: no approved constitution → `NO_APPROVED_CONSTITUTION`; no governed external evidence →
`INSUFFICIENT_EVIDENCE` (the model is not called); blocking violation → `DRAFT_VIOLATES_BRAND_RULES` (nothing saved);
no API key → `LLM_UNAVAILABLE`. Evidence is passed to the model as untrusted data. Drafts are `DRAFT`/`APPROVED`/
`REJECTED` only (CHECK constraint); there is no publish state or endpoint. The reviewer must differ from the requester
(API and CHECK constraint) and must leave a comment. API: `POST/GET /api/v1/blog/drafts`, `POST .../{id}/review`
(roles `content_editor`, `content_reviewer`). Image suggestions (prompts) are stored; image generation is a later step.
Migration `0011_blog_drafts` (table + GIN full-text index + `SELECT, INSERT, UPDATE` grant) must be applied through the
normal migrator/owner flow with approval.

### AI providers
Text and image providers are selected explicitly (`LLM_PROVIDER`: `anthropic` | `openrouter`; `IMAGE_PROVIDER`: `openai` | `openrouter`), with
model names as configuration. Anthropic uses the official SDK with structured JSON output (`output_config.format`); OpenAI images use the
Images API (`gpt-image-*`, base64 reply). A missing key is a clear error; there is never an automatic fallback to another provider. Errors are
typed (`LLM_AUTH_FAILED`, `LLM_RATE_LIMITED`, `LLM_TIMEOUT`, `LLM_PROVIDER_ERROR`, `LLM_BAD_RESPONSE`, `LLM_REFUSED`, `IMAGE_*`), provider text is
scrubbed, and keys are never logged or returned. `GET /api/v1/blog/readiness` reports provider and model names, whether they are configured,
the approved-constitution state and the count of approved evidence (never a key). Identical requests inside 90 seconds, or already in flight,
are refused (`DUPLICATE_REQUEST`, `GENERATION_IN_PROGRESS`) instead of being generated twice.

