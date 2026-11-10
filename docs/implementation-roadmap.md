# Evolutyz AI Marketing Platform — Implementation Roadmap

This roadmap defines the engineering progression from the foundational infrastructure through production-grade agent workflows, guided strictly by the principle: **Thin Agents, Fat Brain**.

---

## Roadmap Overview

```mermaid
flowchart LR
    M1["1. Foundation"] --> M2["2. Brand Constitution"]
    M2 --> M3["3. Ingestion Pipeline"]
    M3 --> M4["4. Hybrid RAG Search"]
    M4 --> M5["5. Context Builder"]
    M5 --> M6["6. Tool Gateway & Guardrails"]
    M6 --> M7["7. Blog Writing Agent"]
    M7 --> M8["8. Image Generation"]
    M8 --> M9["9. Human Approval & Feedback"]
    M9 --> M10["10. Evals & Langfuse"]
    M10 --> M11["11. Marketing Studio UI"]
    M11 --> M12["12. Future Agents"]
```

---

## Detailed Milestones

### Milestone 1: Project Foundation (Completed)
- **Objective:** Establish the monorepo architecture, Dockerized PostgreSQL + pgvector, Redis, FastAPI backend with Alembic migrations, Next.js frontend with App Router, and Celery background workers.
- **Deliverables:**
  - Standardized monorepo with `frontend/`, `backend/`, and `docs/`.
  - Docker Compose services with persistent volumes and health checks.
  - Initial Alembic migration enabling the PostgreSQL `vector` extension.
  - End-to-end Celery sample task execution.
  - Health checks verifying backend, database, pgvector, and Redis.

### Milestone 2: Brand Constitution
- **Objective:** Model and persist Evolutyz's core brand identity, tone definitions, and constitutional constraints.
- **Key Tasks:**
  - Create `brand_constitutions` table and Pydantic schemas.
  - Define quantitative tone metrics (technical depth, authority, pragmatic innovation).
  - Define taboo lists (forbidden words, exaggerated superlatives, unsupported claims).
  - Build admin API to create, version, and inspect Brand Constitutions.

### Milestone 3: Knowledge Ingestion
- **Objective:** Ingest Evolutyz documents, capability briefs, case studies, and corporate blogs.
- **Key Tasks:**
  - Build ingestion pipeline in `app/brain/ingestion/`.
  - Implement document parsers (PDF, Markdown, HTML, Plaintext).
  - Structure chunking strategies preserving semantic boundaries.
  - Store normalized records in `knowledge_sources` and `documents`.

### Milestone 4: RAG and Hybrid Search
- **Objective:** Implement dense semantic vector search coupled with sparse lexical search.
- **Key Tasks:**
  - Configure embedding provider (OpenAI `text-embedding-3-small` or OpenRouter).
  - Generate and persist embeddings in `document_chunks.embedding` with HNSW indexing.
  - Build PostgreSQL full-text search index (`tsvector`) for BM25-style lexical matching.
  - Implement reciprocal rank fusion (RRF) in `app/brain/retrieval/` for hybrid ranking.

### Milestone 5: Context Builder
- **Objective:** Build deterministic prompt assembly engine in the AI Harness.
- **Key Tasks:**
  - Implement `ContextBuilder` service in `app/harness/context_builder/`.
  - Formulate template binding logic: Brand Constitution + Hybrid Search Chunks + Golden Exemplars.
  - Implement strict token counting and truncation buffers.
  - Prevent prompt injection by segregating user input from constitutional directives.

### Milestone 6: Tool Gateway and Guardrails
- **Objective:** Implement zero-trust tool execution and boundary safety.
- **Key Tasks:**
  - Create `ToolGateway` in `app/harness/tool_gateway/` to proxy and sandbox all external calls.
  - Enforce `tool_permissions` matrix per agent role.
  - Build input/output guardrails in `app/harness/guardrails/` (schema validation, tone compliance checks, PII stripping).
  - Integrate execution timeout budgets and rate limits.

### Milestone 7: Blog Writing Agent with LangGraph
- **Objective:** Develop the initial marketing agent using LangGraph state machines.
- **Key Tasks:**
  - Model agent state: Topic $\rightarrow$ Research $\rightarrow$ Outline $\rightarrow$ Section Drafting $\rightarrow$ SEO Review.
  - Implement LangGraph workflow nodes using the Context Builder and Tool Gateway.
  - Configure PostgreSQL checkpointer for graph persistence and resumption.
  - Produce complete, grounded long-form blog drafts aligned with Evolutyz tone.

### Milestone 8: Image Generation
- **Objective:** Generate brand-aligned contextual blog headers and inline diagrams.
- **Key Tasks:**
  - Integrate image generation models via Tool Gateway (e.g., Flux, DALL-E 3).
  - Formulate image prompt templates adhering to Evolutyz visual style guidelines.
  - Configure cloud storage (AWS S3 or Cloudflare R2) for persistent asset hosting.

### Milestone 9: Human Approval Workflow & Feedback Memory
- **Objective:** Build the editorial review gate and compounding feedback loop.
- **Key Tasks:**
  - Create `approval_events` and `feedback_memory` tables.
  - Implement LangGraph human-in-the-loop interruption points for editorial review.
  - Ingest human edits and critiques back into Brain Feedback Memory to calibrate future generations.

### Milestone 10: Evals & Observability
- **Objective:** Continuous quality benchmarking and production observability.
- **Key Tasks:**
  - Connect optional Langfuse integration for distributed LLM tracing and latency monitoring.
  - Build automated evaluation checks: Brand Tone Match, Groundedness (faithfulness), and SEO score.
  - Track per-run token costs, execution budgets, and failure rates.

### Milestone 11: Marketing Studio UI
- **Objective:** Complete full-featured Next.js user interface for marketing teams.
- **Key Tasks:**
  - Connect Next.js Marketing Studio to live LangGraph agent execution streams.
  - Build interactive review station with diff viewer for human editorial revisions.
  - Add real-time status notifications for long-running generation jobs.

### Milestone 12: Future Marketing Agents
- **Objective:** Expand the agent portfolio on top of the shared Brain infrastructure.
- **Key Tasks:**
  - **LinkedIn Post Writing Agent:** Repurpose approved blogs and company news into viral, professional thought leadership.
  - **Email Marketing Agent:** Generate targeted nurture sequences for technical buyers and decision-makers.
  - **SEO Optimization Agent:** Continuously analyze published posts and recommend keyword updates.

