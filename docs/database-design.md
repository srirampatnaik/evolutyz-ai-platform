# Evolutyz AI Marketing Platform — Database Design

## 1. Overview & Phased Migration Strategy

The Evolutyz AI Marketing Platform uses **PostgreSQL 16** with the **`pgvector`** extension as its unified transactional and vector persistence store.

### Foundational Schema Principle
In accordance with production software engineering principles:
- **Milestone 1 (Initial Setup):** Establishes the core database connectivity, connection pooling, Alembic migration framework, and enables the `vector` extension (`0001_initial_pgvector.py`).
- **Milestone 2 (Brand Constitution):** Adds `brand_constitutions` and `brand_constitution_events` (`0002_brand_constitution`), followed by `0003_event_sequence` (deterministic event ordering) and `0004_approved_iff_active` (tightened lifecycle invariant).
- **Milestone 3 (Knowledge Ingestion):** Adds `knowledge_sources`, `documents`, `document_chunks` and `ingestion_jobs` (`0005_knowledge_ingestion`). No embedding or search columns yet.
- **Milestone 3B (Public Website Ingestion):** Extends `knowledge_sources` and `documents`; adds `crawl_jobs`, `web_pages`, `web_page_revisions`, `claim_conflicts` (`0006_public_web_ingestion`).
- **Milestone 3B hardening (`0007_crawl_liveness_and_warnings`):** crawl-job heartbeat/lease/attempt cap/event log and `ingestion_jobs.warnings`.
- **Knowledge governance (`0008_knowledge_governance`):** usage permission, provenance class, document metadata, supersession, entity registry, scoped claims.
- **Source audit (`0009_knowledge_source_audit`):** append-only `knowledge_source_events` (actor, time, previous/new crawl config, mandatory comment).
- **Runtime grants (`0010_runtime_grants`):** explicit privileges for the restricted runtime role `evolutyz_app` (three-role model: `evolutyz_owner` / `evolutyz_migrator` / `evolutyz_app`). Audit tables stay `SELECT` + `INSERT` only. See [database-roles.md](database-roles.md).
- **Milestones 4–12:** Implement each domain entity through dedicated, reversible Alembic migrations alongside their corresponding business logic and tests. We do not prematurely generate unused tables.

---

## 2. Entity-Relationship Overview

```mermaid
erDiagram
    BRAND_CONSTITUTIONS ||--o{ BRAND_CONSTITUTION_EVENTS : "audited by"
    BRAND_CONSTITUTIONS |o--o| BRAND_CONSTITUTIONS : "based_on / restored_from"
    BRAND_CONSTITUTIONS ||--o{ PROMPT_TEMPLATE : "governs (future)"
    BRAND_CONSTITUTIONS ||--o{ CONTENT_EXEMPLAR : "references (future)"

    KNOWLEDGE_SOURCES ||--o{ DOCUMENTS : "contains (same scope)"
    DOCUMENTS ||--o{ DOCUMENT_CHUNKS : "split into (same scope)"
    DOCUMENTS ||--o{ INGESTION_JOBS : "processed by"
    KNOWLEDGE_SOURCES ||--o{ CRAWL_JOBS : "crawled by"
    KNOWLEDGE_SOURCES ||--o{ WEB_PAGES : "has pages (same scope)"
    WEB_PAGES ||--o{ WEB_PAGE_REVISIONS : "versions"
    WEB_PAGE_REVISIONS }o--|| DOCUMENTS : "each version = one document"

    AGENT_CONFIG ||--o{ TOOL_PERMISSION : allows
    AGENT_CONFIG ||--o{ AGENT_RUN : executes
    AGENT_RUN ||--o{ APPROVAL_EVENT : generates
    AGENT_RUN ||--o{ EVALUATION : evaluated_by
    AGENT_RUN ||--o{ FEEDBACK_MEMORY : creates

    BRAND_CONSTITUTIONS {
        uuid id PK
        varchar scope_key "corporate | product:slug"
        varchar scope_type
        varchar product_key "NULL for corporate"
        int version_number "unique per scope"
        varchar status "DRAFT|IN_REVIEW|APPROVED|REJECTED|ARCHIVED"
        bool is_active "true iff APPROVED"
        jsonb rules
        jsonb source_references
        varchar author_id
        varchar reviewer_id
        uuid based_on_id FK
        uuid restored_from_id FK
    }
    BRAND_CONSTITUTION_EVENTS {
        uuid id PK
        bigint seq "sequence; authoritative order"
        uuid constitution_id FK
        varchar action "CREATED|EDIT|SUBMITTED|APPROVED|REJECTED|SUPERSEDED|RESTORED"
        varchar actor_id
        varchar from_status
        varchar to_status
        text comment
        timestamptz created_at
    }
    KNOWLEDGE_SOURCES {
        uuid id PK
        varchar source_type "8 types"
        varchar scope_key "corporate | product:slug"
        varchar access_classification "PUBLIC|INTERNAL|CONFIDENTIAL|RESTRICTED"
        varchar approval_status "PENDING|APPROVED|REJECTED"
        varchar created_by
    }
    DOCUMENTS {
        uuid id PK
        uuid source_id FK "composite FK with scope_key"
        varchar scope_key
        varchar content_hash "UNIQUE per scope"
        varchar storage_key "original lives outside Postgres"
        varchar status "PENDING|PROCESSING|PROCESSED|FAILED"
    }
    DOCUMENT_CHUNKS {
        uuid id PK
        uuid document_id FK "composite FK with scope_key"
        varchar scope_key
        int chunk_index "UNIQUE per document"
        text content
        jsonb heading_path
        int page_start
        int page_end
    }
    WEB_PAGES {
        uuid id PK
        uuid source_id FK "composite FK with scope_key"
        varchar url "normalised"
        varchar canonical_url
        varchar status "DISCOVERED|INGESTED|UNCHANGED|SKIPPED|BLOCKED|FAILED"
        varchar content_hash "of EXTRACTED content"
        uuid current_document_id FK
    }
    WEB_PAGE_REVISIONS {
        uuid id PK
        uuid page_id FK
        int revision_number
        uuid document_id FK
        bool is_current "one per page"
        varchar raw_storage_key "raw HTML evidence"
    }
    CRAWL_JOBS {
        uuid id PK
        uuid source_id FK
        varchar status
        jsonb options
        jsonb stats
    }
    INGESTION_JOBS {
        uuid id PK
        uuid document_id FK
        varchar status "QUEUED|RUNNING|COMPLETED|FAILED"
        int attempts
        varchar error_code
    }
```

---

## 3. Proposed Future Database Entities

### 3.1 Evolutyz Brain Entities

#### `brand_constitutions` (Milestone 2 — implemented)
One row per **version** of a brand constitution for a single brand scope. Migration: `0002_brand_constitution`.

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `scope_key` | VARCHAR(100) | `corporate` or `product:<slug>` |
| `scope_type` | VARCHAR(20) | `corporate` \| `product` (CHECK) |
| `product_key` | VARCHAR(64) NULL | required iff `scope_type = 'product'` (CHECK) |
| `version_number` | INTEGER | allocated per scope; UNIQUE `(scope_key, version_number)` |
| `status` | VARCHAR(20) | `DRAFT`, `IN_REVIEW`, `APPROVED`, `REJECTED`, `ARCHIVED` (CHECK) |
| `is_active` | BOOLEAN | the live version. CHECK `is_active = (status = 'APPROVED')` — a version is active exactly when it is APPROVED |
| `title`, `change_summary` | VARCHAR / TEXT | |
| `rules` | JSONB | structured `BrandRules` body (validated by Pydantic, see `app/schemas/brand.py`) |
| `source_references` | JSONB | evidence list (`ref_id`, title, uri, excerpt…) cited by rules |
| `author_id`, `reviewer_id` | VARCHAR(100) | opaque user ids from the auth layer (no users table yet) |
| `review_comment` | TEXT | latest approval / rejection comment |
| `submitted_at`, `reviewed_at`, `approved_at`, `effective_at` | TIMESTAMPTZ | lifecycle timestamps |
| `based_on_id`, `restored_from_id` | UUID FK (self, SET NULL) | lineage of a new version |
| `created_at`, `updated_at` | TIMESTAMPTZ | |

Indexes / integrity:
- **Partial unique index** `uq_brand_constitutions_one_active_per_scope` on `(scope_key) WHERE is_active` → at most one active version per scope.
- `ix_brand_constitutions_scope_status (scope_key, status)`.
- **Lifecycle invariant** (`ck_brand_constitutions_active_iff_approved`, migration 0004): `is_active = (status = 'APPROVED')`. Approving a version sets `status='APPROVED', is_active=true` in one UPDATE; superseding sets `status='ARCHIVED', is_active=false` in one UPDATE, so no valid transition is ever blocked. Existing approved/archived rows already satisfy it; the migration validates all rows and **fails loudly** (it never rewrites approved data) if an inconsistent row exists.
- **Immutability trigger** `trg_brand_constitutions_immutable` (BEFORE UPDATE OR DELETE): once a row is `APPROVED` or `ARCHIVED`, no content, scope, version, authorship or review column may change, rows cannot be deleted, and the only allowed status move is `APPROVED → ARCHIVED`.

**Versioning and approval relationship.** Versions of one scope form a line (`version_number` 1, 2, 3 …, allocated under a per-scope advisory lock). Only one is `APPROVED`/active at a time. Approval of version *N* atomically archives the previously active version. New versions are always new rows: `based_on_id` points at the version a draft was copied from, and `restored_from_id` at the version a restoration was copied from. Restoration creates a new DRAFT, which must be approved again. Review decisions require a reviewer who is *not* the author (enforced in the service layer; HTTP 403 `SEPARATION_OF_DUTIES`).

#### `brand_constitution_events` (Milestone 2 — implemented)
Append-only audit trail. Columns: `id`, `seq`, `constitution_id` (FK → `brand_constitutions`, CASCADE), `action`, `actor_id`, `from_status`, `to_status`, `comment`, `created_at`.

- **Actions:** `CREATED`, `RESTORED`, `EDIT`, `SUBMITTED`, `APPROVED`, `REJECTED`, `SUPERSEDED`.
- **`EDIT`** is written in the same transaction as each draft update that actually changes something (a no-op update writes nothing). `comment` lists the *names* of changed fields only (e.g. `Changed: title, rules.banned_phrases`) — never the brand content itself. A failed or rolled-back update leaves no event.
- **Ordering (migration 0003):** `created_at` uses `now()`, which is constant within a transaction, so events written together tie. `seq` (BIGINT, unique, `DEFAULT nextval('brand_constitution_events_seq_seq')`) is the authoritative order; always `ORDER BY seq`. It is strictly increasing in insertion order, including inside one transaction, but not gap-free (rolled-back transactions consume values). Existing rows were backfilled in `(created_at, id)` order so history is preserved.
- Index `(constitution_id, seq)`.

#### `knowledge_sources` (Milestone 3 — implemented)
A registered origin of knowledge (website, blog, or a document container) inside one brand scope.

| Column | Notes |
|---|---|
| `id` (UUID PK), `title` | |
| `source_type` | `COMPANY_WEBSITE`, `PRODUCT_WEBSITE`, `BLOG`, `PDF_DOCUMENT`, `DOCX_DOCUMENT`, `TXT_DOCUMENT`, `MARKDOWN_DOCUMENT`, `INTERNAL_DOCUMENT` (CHECK) |
| `source_url`, `file_reference` | URL for web sources (required for website/blog); `file_reference` is the storage key of the file for sources created implicitly by a single upload. No crawling yet. |
| `scope_key`, `scope_type`, `product_key` | Same scheme and CHECKs as `brand_constitutions` (`corporate` or `product:<slug>`). |
| `access_classification` | `PUBLIC`, `INTERNAL` (default), `CONFIDENTIAL`, `RESTRICTED` (CHECK). `RESTRICTED` content is visible only to knowledge reviewers and the creator. |
| `approval_status`, `reviewed_by`, `reviewed_at`, `review_comment` | `PENDING` (default), `APPROVED`, `REJECTED`. The creator cannot review their own source. |
| `created_by`, `created_at`, `updated_at` | |

`UNIQUE (id, scope_key)` exists as the target of the composite foreign keys below. Indexes: `(scope_key, approval_status)`, `(source_type)`.

#### `documents` (Milestone 3 — implemented)
One row per uploaded file. **The original bytes are never stored in PostgreSQL** — only `storage_backend` + `storage_key` (a server-generated key, never derived from the client filename).

- `source_id` + `scope_key` → **composite FK** `(source_id, scope_key)` → `knowledge_sources(id, scope_key)`: a document can never be in a different brand scope than its source.
- **`UNIQUE (scope_key, content_hash)`** — identical content (SHA-256 of the original bytes) is stored once per scope; the same file may exist in `corporate` and in each product scope.
- `original_filename` (sanitised, display only), `file_kind` (`PDF`, `DOCX`, `TXT`, `MARKDOWN`), `content_type` (detected from content, not client-declared), `size_bytes`.
- `status`: `PENDING` → `PROCESSING` → `PROCESSED` | `FAILED`. `error_code` + `extraction_error` record why a document failed; `page_count`, `char_count`, `chunk_count`, `processed_at`, `metadata` (JSONB: parser, cleaning stats, chunking settings).
- `UNIQUE (id, scope_key)` (target of the chunk FK). Indexes: `(source_id)`, `(scope_key, status)`.

#### `document_chunks` (Milestone 3 — implemented; vectors arrive in Milestone 4)
Cleaned, heading-aware text chunks. **No `embedding` / `search_vector` columns yet** — Milestone 4 adds them in its own migration.

- `document_id` + `scope_key` → composite FK to `documents(id, scope_key)` ON DELETE CASCADE (scope isolation is enforced by the schema).
- `chunk_index` (`UNIQUE (document_id, chunk_index)`), `content`, `heading_path` (JSONB list of ancestor headings), `page_start`/`page_end` (PDF only), `char_count`, `token_estimate`, `content_hash`, `metadata` (JSONB: `document_id`, `source_id`, `file_kind`, `trust: "untrusted_source_data"`), `created_at`.
- Index `(scope_key)` for scope-filtered retrieval later.

#### `ingestion_jobs` (Milestone 3 — implemented)
One processing job per document, tracked through the Celery pipeline.

- `status`: `QUEUED` → `RUNNING` → `COMPLETED` | `FAILED`; `stage` shows progress (`EXTRACTING`, `CLEANING`, `CHUNKING`, `PERSISTING`, `DONE`).
- `attempts` / `max_attempts` (setting `INGESTION_MAX_ATTEMPTS`), `error_code`, `last_error` (bounded), `celery_task_id`, `queued_at`, `started_at`, `finished_at`, `created_by`, timestamps.
- **Partial unique index** `uq_ingestion_jobs_one_active_per_document ON (document_id) WHERE status IN ('QUEUED','RUNNING')` → no parallel double-processing of one document.
- Idempotency: a job is claimed with one atomic `UPDATE ... WHERE status='QUEUED'`; chunks are replaced (delete + insert) in the same transaction that marks the document `PROCESSED` and the job `COMPLETED`, so retries never duplicate chunks.

#### Milestone 3B — public website ingestion (implemented, migration `0006`)

**`knowledge_sources` — added columns** (all nullable/defaulted, existing rows unchanged):
`trust_class` (`OFFICIAL_COMPANY`, `OFFICIAL_PRODUCT`, `APPROVED_SOCIAL`, `THIRD_PARTY`), `domain` (host of `source_url`), `crawl_policy` (`AUTO` | `APPROVED_ACCESS_ONLY`), `crawl_config` (JSONB: seeds, depth, page cap, allowed/excluded paths, delay, sitemap/feed options), `crawl_status` (`NEVER_CRAWLED` … `FAILED`), `crawl_error`, `last_crawled_at`, `last_successful_ingestion_at`. Source types added: `CASE_STUDY`, `SOCIAL_CONTENT`, `THIRD_PARTY_ARTICLE`, `PUBLIC_REFERENCE`. The existing `source_url` is the original/seed URL; `created_at` is the first-registered time; `approval_status` is *source* approval (it authorises crawling the domain).

**`documents` — added columns:** `approval_status` (default `PENDING` — crawled content is **never** auto-approved) with reviewer fields, and `superseded_at` (set when a newer version of the same page becomes current; the old document and its chunks are kept as history).

**`web_pages`** — one row per URL per source. `url` (normalised) + `url_hash` (`UNIQUE (source_id, url_hash)`), composite FK `(source_id, scope_key)` (scope isolation), `canonical_url`, `depth`, `discovered_via` (`SEED`, `SITEMAP`, `FEED`, `LINK`, `CANONICAL`, `MANUAL`), `status` + `http_status` + `error_code`/`error_message` + `fetch_attempts`, `title`, `meta_description`, `author`, `published_at`, `modified_at`, `content_hash` (SHA-256 of the *extracted* Markdown, so HTML noise never looks like a change), `etag`/`last_modified_header` (conditional requests), `first_discovered_at`, `last_fetched_at`, `last_successful_ingestion_at`, `last_changed_at`, `current_document_id`, `metadata` (JSONB: final URL, redirects, images + alt text, language, extraction method).

**`web_page_revisions`** — the version history: `(page_id, revision_number)` unique, `document_id`, `content_hash`, titles/dates, `fetched_at`, the **raw HTML evidence** (`raw_storage_key`, `raw_content_hash`, `raw_size_bytes`), `is_current` (partial unique index: at most one current revision per page), `is_restoration`, `activated_at`, and extracted `claims`.

**`crawl_jobs`** — `source_id`, `status` (`QUEUED`, `RUNNING`, `COMPLETED`, `COMPLETED_WITH_ERRORS`, `FAILED`), resolved `options`, `stats` counters, `attempts`, `error_code`/`last_error`, timestamps. Partial unique index: one active crawl per source.

**Crawl-job liveness (migration `0007`).** `crawl_jobs` gains `heartbeat_at` (last liveness signal from the worker holding the lease), `lease_token` (fencing token; cleared on recovery so a zombie worker's writes affect 0 rows), `max_attempts` (cap on executions, default 3, `CHECK attempts >= 0 AND max_attempts >= 1`) and `events` (append-only JSONB log: `RECOVERED_STALE`, `TAKEN_OVER`, `RETRIED`, `ABANDONED_STALE`, `MAX_ATTEMPTS_EXCEEDED`, `QUEUE_UNAVAILABLE`, each with timestamp, actor, reason). A RUNNING job is *stale* only when `coalesce(heartbeat_at, started_at, queued_at)` is older than `CRAWL_HEARTBEAT_TIMEOUT_SECONDS` (default 300), so a long crawl that keeps beating is never stale; a QUEUED job is stale after `CRAWL_QUEUE_TIMEOUT_SECONDS` (default 1800, a lost message). All recovery decisions are single conditional `UPDATE`s evaluated with the database clock. The existing partial unique index still guarantees at most one active crawl per source.

**`ingestion_jobs.warnings`** (JSONB list, default `[]`): non-fatal diagnostics on a job that still `COMPLETED`, e.g. `CONFLICT_DETECTION_FAILED` (the same warning is mirrored in the document's `metadata.warnings`).

**`claim_conflicts`** — `(scope_key, metric)` unique; `status` `OPEN` | `CLEARED`; `occurrences` (JSONB: every conflicting value with URL, trust class, snippet, dates). It flags differences; it never picks a value.

**Versioning relationship.** A changed page creates a *new* document (the existing pipeline chunks it) and a new revision. The revision only becomes `is_current` when its document finishes processing (the processor calls `on_document_processed` inside its persisting transaction); at that moment older documents of the page get `superseded_at`. A failed re-ingestion therefore leaves the previous version current. A page that reverts to earlier content gets a new `is_restoration` revision pointing at the preserved document.

#### Knowledge governance (implemented, migration `0008`)

Three decisions are deliberately **separate**: `approval_status` (accepted as knowledge), `usage_permission` (may be used as external marketing evidence) and the source's `access_classification` (who may see it).

**`documents` — added columns** (real columns, indexed, so filters are safe and fast):

| Column | Meaning |
|---|---|
| `usage_permission` | `INTERNAL_ONLY`, `EXTERNAL_MARKETING_OK`, `REQUIRES_CLIENT_APPROVAL`, `UNDETERMINED` (default, fail closed) + `usage_permission_set_by/at/note` audit fields |
| `provenance_class` | `PUBLIC_CRAWLED` or `INTERNAL_CURATED` (backfilled from `metadata.origin`) |
| `document_category` | `CLIENT_CASE_STUDY`, `COMPANY_INFORMATION`, `PRODUCT_INFORMATION`, `SERVICE_INFORMATION`, `INDUSTRY_INFORMATION`, `THOUGHT_LEADERSHIP`, `MARKETING_COLLATERAL`, `OTHER` (NULL = uncategorised) |
| `client_entity_id` | registered CLIENT entity; **composite FK `(client_entity_id, scope_key)`** keeps it in the same brand scope |
| `industry`, `document_date`, `version_label`, `source_url` | industry slug; date OF the document; free-text version; original source URL |
| `superseded_by_id`, `supersession_reason` (+ existing `superseded_at`) | the replacement relationship; **composite FK `(superseded_by_id, scope_key)`** → `documents`, `CHECK superseded_by_id <> id`, `CHECK superseded_by_id IS NULL OR superseded_at IS NOT NULL` |

Existing fields reused unchanged: `approval_status` (+ reviewer fields), `title`, `original_filename` (source filename), `superseded_at`, `scope_key`.

**`document_chunks.provenance_class`** is inherited from the document when the chunk is created (provenance never changes). Mutable state (approval, permission, supersession, access) is **not** copied; retrieval joins the document at query time, so a revoked permission takes effect immediately. Chunk `metadata.provenance` additionally carries the citation identity (document id, title, original filename, source id, source URL) for uploads as well as crawled pages.

**`knowledge_entities`** — registry of `COMPANY`, `CLIENT` and `PRODUCT` entities: `scope_key`, `entity_type`, `name`, `slug`, `aliases` (unique per `(scope, type, slug)`; names/aliases may not be shared by two entities in a scope, so attribution is never ambiguous).

**`document_claims`** — one row per extracted claim of **every** processed document (uploads and crawled pages): `metric`, `value`, `snippet`, `chunk_index`, `page`, and the attributed **subject** (`subject_type` ∈ `COMPANY`/`CLIENT`/`PRODUCT`/`INDUSTRY`/`AMBIGUOUS`, `subject_key`, `subject_label`, `attribution` = how it was decided, `ambiguity_reason`). `AMBIGUOUS` claims always carry an `OPEN` review item (`CHECK`) and may later be `RESOLVED` (reviewer assigns a registered subject) or `DISMISSED`; decisions survive re-processing.

**`claim_conflicts`** gains `subject_type`, `subject_key`, `subject_label`; its unique key becomes `(scope_key, subject_type, subject_key, metric)`. A client's "10 countries" and the company's "30 countries" are different subjects and never conflict. Only processed, non-superseded, non-rejected documents count, and `AMBIGUOUS` or `DISMISSED` claims are excluded.

#### Knowledge source audit (implemented, migration `0009`)

**`knowledge_source_events`** — append-only audit trail of security-relevant source changes. Today it records `CRAWL_CONFIG_UPDATED` (changes to `render_js` / `render_allowed_hosts` via `PUT /sources/{id}/crawl-config`); other source-level decisions can be added as new `event_type` values (the `CHECK` list is the allow-list).

| Column | Notes |
|---|---|
| `id`, `seq` | `seq` comes from a database sequence: strictly increasing, the authoritative order (`created_at` can tie within a transaction) |
| `source_id` | FK to `knowledge_sources`, **`ON DELETE RESTRICT`**: a source with audit history cannot be deleted |
| `event_type` | `CHECK` allow-list (`CRAWL_CONFIG_UPDATED`) |
| `actor_id` | the acting reviewer |
| `previous_config`, `new_config` | the full `crawl_config` JSON before and after (`previous_config` is `null` for a source that had none) |
| `comment` | mandatory for `CRAWL_CONFIG_UPDATED` (`CHECK`: non-blank, and `new_config` present) |
| `created_at` | server time |

A `BEFORE UPDATE OR DELETE` trigger (`trg_knowledge_source_events_append_only`) raises on any modification, so history cannot be edited or removed through normal SQL. `TRUNCATE` is intentionally not guarded (the test suite needs it); production database roles must not hold `TRUNCATE` on this table. The migration is additive and reversible; the downgrade **refuses** while events exist.

#### `content_exemplars` (Milestone 5)
Approved, high-performing marketing artifacts used as gold-standard few-shot exemplars.
- `id` (UUID, PK)
- `title` (VARCHAR)
- `content_type` (VARCHAR: `blog_post`, `linkedin_post`, `case_study`)
- `raw_content` (TEXT)
- `performance_metrics` (JSONB: views, shares, conversion rate, editor rating)
- `tags` (ARRAY of VARCHAR)
- `is_active` (BOOLEAN: default `true`)
- `created_at`, `updated_at` (TIMESTAMPTZ)

#### `feedback_memory` (Milestone 9)
Structured feedback loop from editors to improve future generations.
- `id` (UUID, PK)
- `agent_run_id` (UUID, FK $\rightarrow$ `agent_runs.id`)
- `reviewer_id` (VARCHAR)
- `feedback_type` (VARCHAR: `style_critique`, `factual_correction`, `tone_violation`)
- `original_text` (TEXT)
- `edited_text` (TEXT)
- `critique_notes` (TEXT)
- `is_incorporated_in_exemplars` (BOOLEAN: default `false`)
- `created_at` (TIMESTAMPTZ)

---

### 3.2 AI Harness Entities

#### `prompt_templates` (Milestone 5)
Version-controlled prompt templates with strict parameter bindings.
- `id` (UUID, PK)
- `template_name` (VARCHAR: e.g. `blog_outline_generator`)
- `version` (INTEGER)
- `system_template` (TEXT)
- `user_template` (TEXT)
- `required_variables` (JSONB: list of expected parameters)
- `is_active` (BOOLEAN)
- `created_at`, `updated_at` (TIMESTAMPTZ)

#### `tool_permissions` (Milestone 6)
Access control policies restricting agent access to external capabilities.
- `id` (UUID, PK)
- `agent_id` (VARCHAR: e.g. `blog_writing_agent`)
- `tool_name` (VARCHAR: e.g. `web_search`, `kb_retrieval`, `image_gen`)
- `is_permitted` (BOOLEAN)
- `rate_limit_per_minute` (INTEGER)
- `max_payload_bytes` (INTEGER)
- `created_at`, `updated_at` (TIMESTAMPTZ)

#### `agent_configs` (Milestone 6)
Configurations for thin agents operating on the harness.
- `id` (UUID, PK)
- `agent_name` (VARCHAR: `blog_writing_agent`, `linkedin_agent`)
- `llm_model` (VARCHAR: default `anthropic/claude-3.5-sonnet`)
- `temperature` (FLOAT)
- `max_tokens` (INTEGER)
- `timeout_seconds` (INTEGER)
- `is_active` (BOOLEAN)
- `created_at`, `updated_at` (TIMESTAMPTZ)

---

### 3.3 Execution & Governance Entities

#### `agent_runs` (Milestone 7)
Records individual workflow executions and LangGraph state.
- `id` (UUID, PK)
- `agent_name` (VARCHAR)
- `workflow_thread_id` (VARCHAR: LangGraph thread identifier)
- `input_parameters` (JSONB)
- `output_artifact` (JSONB)
- `status` (VARCHAR: `pending`, `in_progress`, `awaiting_review`, `completed`, `failed`)
- `total_tokens_used` (INTEGER)
- `total_cost_usd` (NUMERIC(8,4))
- `execution_duration_ms` (INTEGER)
- `created_at`, `completed_at` (TIMESTAMPTZ)

#### `approval_events` (Milestone 9)
Human-in-the-loop review station events.
- `id` (UUID, PK)
- `agent_run_id` (UUID, FK $\rightarrow$ `agent_runs.id`)
- `stage` (VARCHAR: `outline_approval`, `final_draft_approval`)
- `decision` (VARCHAR: `approved`, `rejected`, `revisions_requested`)
- `reviewer_comments` (TEXT)
- `created_at` (TIMESTAMPTZ)

#### `evaluations` (Milestone 10)
Automated and human evaluation scores.
- `id` (UUID, PK)
- `agent_run_id` (UUID, FK $\rightarrow$ `agent_runs.id`)
- `evaluator_name` (VARCHAR: e.g. `brand_voice_evaluator`, `seo_evaluator`)
- `score` (FLOAT: 0.0 to 1.0)
- `evaluation_metrics` (JSONB: readability, tone match, factual grounding)
- `created_at` (TIMESTAMPTZ)

