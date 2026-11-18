# Evolutyz AI Marketing Platform

A centralized AI marketing platform built on the **Thin Agents, Fat Brain** architecture.

The platform provides a shared, compounding intelligence core (**Evolutyz Brain**) that houses brand identity, corporate knowledge, and feedback memory, strictly governed by a deterministic **AI Harness** that orchestrates specialized **Marketing Agents** (starting with the Blog Writing Agent).

---

## 🏗 Repository Structure

```
evolutyz-ai-platform/
│
├── frontend/                     # Next.js 15 App Router Frontend
│   ├── src/
│   │   ├── app/                  # Application routes (Brain, Knowledge, Studio, Review, Analytics)
│   │   ├── components/           # Reusable UI components & Layout Shell
│   │   ├── features/             # Feature-specific modules
│   │   ├── lib/                  # Utilities and API client
│   │   └── types/                # TypeScript type definitions
│   └── package.json
│
├── backend/                      # FastAPI Backend & Agent Harness
│   ├── alembic/                  # Database migration versions
│   ├── app/
│   │   ├── api/                  # Versioned API routes (/api/v1/health)
│   │   ├── brain/                # Constitution, Ingestion, Retrieval, Feedback, Exemplars
│   │   ├── harness/              # Context Builder, Tool Gateway, Permissions, Guardrails, Budgets
│   │   ├── agents/               # Thin LangGraph workflows
│   │   ├── core/                 # Config, Logging, Exceptions
│   │   ├── database/             # SQLAlchemy 2.0 sessions & pgvector integration
│   │   ├── jobs/                 # Celery app & background tasks
│   │   ├── models/               # SQLAlchemy ORM models
│   │   ├── schemas/              # Pydantic validation schemas
│   │   └── services/             # Domain business logic
│   ├── tests/                    # Pytest test suite
│   ├── pyproject.toml
│   └── requirements.txt
│
├── docs/                         # Architecture & Roadmap Documentation
│   ├── architecture.md           # System design & component interaction
│   ├── database-design.md        # PostgreSQL + pgvector schema design
│   └── implementation-roadmap.md # 12-milestone phased development roadmap
│
├── docker-compose.yml            # Multi-service container orchestration
├── .env.example                  # Environment configuration template
└── README.md
```

---

## 🚀 Quick Start

### 1. Prerequisites
- Docker & Docker Compose
- Node.js 18+ (tested with Node 24)
- Python 3.11+ (tested with Python 3.12)

### 2. Configure Environment
```bash
cp .env.example .env
```
*(Default host ports: Backend `8005`, Frontend `3005`, PostgreSQL `5435`, Redis `6385` to avoid collisions with any existing local services).*

### 3. Start Infrastructure & Application via Docker Compose
```bash
# Start PostgreSQL (with pgvector) and Redis
docker compose up -d postgres redis

# Or start all services (PostgreSQL, Redis, Backend, Celery Worker, Celery Beat, Frontend)
docker compose up -d
```

### 4. Running Locally in Development Mode

#### Backend
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run migrations
alembic upgrade head

# Start FastAPI server
uvicorn app.main:app --host 0.0.0.0 --port 8005 --reload

# Start Celery worker in another terminal
celery -A app.jobs.celery_app.celery_app worker --loglevel=info
```

#### Frontend
```bash
cd frontend
npm install
npm run dev -- -p 3005
```

Visit [http://localhost:3005](http://localhost:3005) to view the Evolutyz AI Marketing Platform dashboard.

---

## 🧪 Testing

### Backend Automated Tests
```bash
cd backend
source .venv/bin/activate
pytest
```

### Frontend Build & Lint Verification
```bash
cd frontend
npm run lint
npm run build
```

---

## 📚 Documentation
- [System Architecture](docs/architecture.md)
- [Database Design](docs/database-design.md)
- [Implementation Roadmap](docs/implementation-roadmap.md)

