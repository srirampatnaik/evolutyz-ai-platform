# Evolutyz AI Marketing Platform — Database Design

## 1. Overview & Phased Migration Strategy

The Evolutyz AI Marketing Platform uses **PostgreSQL 16** with the **`pgvector`** extension as its unified transactional and vector persistence store.

### Foundational Schema Principle
In accordance with production software engineering principles:
- **Milestone 1 (Initial Setup):** Establishes the core database connectivity, connection pooling, Alembic migration framework, and enables the `vector` extension (`0001_initial_pgvector.py`).
- **Milestones 2–12:** Implement each domain entity through dedicated, reversible Alembic migrations alongside their corresponding business logic and tests. We do not prematurely generate unused tables.

---

## 2. Entity-Relationship Overview

```mermaid
erDiagram
    BRAND_CONSTITUTION ||--o{ PROMPT_TEMPLATE : governs
    BRAND_CONSTITUTION ||--o{ CONTENT_EXEMPLAR : references
    
    KNOWLEDGE_SOURCE ||--o{ DOCUMENT : contains
    DOCUMENT ||--o{ DOCUMENT_CHUNK : "split into"
    
    AGENT_CONFIG ||--o{ TOOL_PERMISSION : allows
    AGENT_CONFIG ||--o{ AGENT_RUN : executes
    
    AGENT_RUN ||--o{ APPROVAL_EVENT : generates
    AGENT_RUN ||--o{ EVALUATION : evaluated_by
    AGENT_RUN ||--o{ FEEDBACK_MEMORY : creates
    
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

#### `brand_constitutions` (Milestone 2)
Stores versioned brand identity rules, tone directives, and forbidden term lists.
- `id` (UUID, PK)
- `version` (VARCHAR, Unique index e.g. "v1.0")
- `status` (VARCHAR: `draft`, `active`, `deprecated`)
- `tone_attributes` (JSONB: e.g. `{ "authoritative": 0.8, "technical": 0.9, "innovative": 0.85 }`)
- `taboo_rules` (JSONB: forbidden words, prohibited claims, non-defensible superlatives)
- `persona_guidelines` (JSONB: target buyer personas, technical depth requirements)
- `created_at`, `updated_at` (TIMESTAMPTZ)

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

