# Evolutyz AI Marketing Platform — Database Design

## 1. Overview & Phased Migration Strategy

The Evolutyz AI Marketing Platform uses **PostgreSQL 16** with the **`pgvector`** extension as its unified transactional and vector persistence store.

### Foundational Schema Principle
In accordance with production software engineering principles:
- **Milestone 1 (Initial Setup):** Establishes the core database connectivity, connection pooling, Alembic migration framework, and enables the `vector` extension (`0001_initial_pgvector.py`).
- **Milestone 2 (Brand Constitution):** Adds `brand_constitutions` and `brand_constitution_events` (`0002_brand_constitution`), followed by `0003_event_sequence` (deterministic event ordering) and `0004_approved_iff_active` (tightened lifecycle invariant).
- **Milestones 3–12:** Implement each domain entity through dedicated, reversible Alembic migrations alongside their corresponding business logic and tests. We do not prematurely generate unused tables.

---

## 2. Entity-Relationship Overview

```mermaid
erDiagram
    BRAND_CONSTITUTIONS ||--o{ BRAND_CONSTITUTION_EVENTS : "audited by"
    BRAND_CONSTITUTIONS |o--o| BRAND_CONSTITUTIONS : "based_on / restored_from"
    BRAND_CONSTITUTIONS ||--o{ PROMPT_TEMPLATE : "governs (future)"
    BRAND_CONSTITUTIONS ||--o{ CONTENT_EXEMPLAR : "references (future)"

    KNOWLEDGE_SOURCE ||--o{ DOCUMENT : contains
    DOCUMENT ||--o{ DOCUMENT_CHUNK : "split into"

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
    DOCUMENT_CHUNK {
        uuid id PK
        uuid document_id FK
        text content
        vector embedding "vector(1536)"
        jsonb metadata
        tsvector search_vector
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

#### `knowledge_sources` (Milestone 3)
Tracks root sources of ingested knowledge (Evolutyz web domains, service docs, whitepapers, case studies).
- `id` (UUID, PK)
- `name` (VARCHAR)
- `source_type` (VARCHAR: `document_upload`, `web_crawl`, `markdown_repo`)
- `source_url` (VARCHAR, Nullable)
- `sync_frequency` (VARCHAR: `manual`, `daily`, `weekly`)
- `status` (VARCHAR: `idle`, `syncing`, `error`)
- `created_at`, `updated_at` (TIMESTAMPTZ)

#### `documents` (Milestone 3)
Normalized document records ingested into the platform.
- `id` (UUID, PK)
- `source_id` (UUID, FK $\rightarrow$ `knowledge_sources.id`)
- `title` (VARCHAR)
- `content_hash` (VARCHAR: SHA-256 for idempotent ingestion)
- `mime_type` (VARCHAR: `application/pdf`, `text/markdown`, `text/html`)
- `metadata` (JSONB: author, publish date, category, tags)
- `created_at`, `updated_at` (TIMESTAMPTZ)

#### `document_chunks` (Milestone 4)
Dense vector embeddings and lexical search tokens for hybrid RAG.
- `id` (UUID, PK)
- `document_id` (UUID, FK $\rightarrow$ `documents.id` ON DELETE CASCADE)
- `chunk_index` (INTEGER)
- `content` (TEXT)
- `embedding` (`vector(1536)`: pgvector column)
- `search_vector` (`tsvector`: PostgreSQL full-text search index for BM25-style lexical matching)
- `token_count` (INTEGER)
- `metadata` (JSONB: section headings, parent context)
- `created_at` (TIMESTAMPTZ)
- *Indexes:* HNSW index on `embedding`, GIN index on `search_vector`.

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

