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
   - Chunked storage in PostgreSQL with `pgvector` dense vector indexing combined with full-text search for hybrid lexical-semantic retrieval.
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
2. **Backend-to-Database:** SQLAlchemy 2.0 with asynchronous connection pooling (`asyncpg`) for API handlers and synchronous connections (`psycopg2`) for Alembic migrations and Celery workers.
3. **Backend-to-Broker:** Celery using Redis for reliable message delivery and state tracking.
4. **Zero-Trust Tool Execution:** Agents do not interact directly with external APIs; all calls pass through the Harness Tool Gateway with rate limiting, timeouts, and circuit breakers.

