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
├── db/                           # Role provisioning SQL (run by the db_provision service)
├── scripts/                      # compose.sh (credential-safe compose wrapper), db_rotate_superuser.sh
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
*(Default host ports: Backend `8005`, Frontend `3005`, PostgreSQL `5435`, Redis `6385` to avoid collisions with any existing local services; PostgreSQL is published on `127.0.0.1` only).*

**Database credentials are not stored in `.env` or in the repository.** Create `~/.config/evolutyz/db.env` (directory `700`, file `600`) with three independent 64-character hex values, `POSTGRES_BOOTSTRAP_PASSWORD`, `EVOLUTYZ_MIGRATOR_PASSWORD` and `EVOLUTYZ_APP_PASSWORD`. The exact commands are in [docs/database-roles.md](docs/database-roles.md). Always run Compose through `scripts/compose.sh`, which passes that file to Compose with `--env-file`.

### 3. Start Infrastructure & Application via Docker Compose
```bash
# Start PostgreSQL (with pgvector) and Redis
scripts/compose.sh up -d postgres redis

# Or start everything. Order: postgres -> db_provision (roles) -> migrate (Alembic) -> backend, worker, beat, frontend.
# The application connects as the restricted `evolutyz_app` role; migrations run in the one-shot `migrate` job.
scripts/compose.sh up -d
```

### 4. Running Locally in Development Mode

#### Backend
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run migrations (as evolutyz_migrator -> evolutyz_owner; there is no fallback to DATABASE_URL).
# Set MIGRATION_DATABASE_URL yourself from ~/.config/evolutyz/db.env; see docs/database-roles.md.
MIGRATION_ROLE=evolutyz_owner alembic upgrade head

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
The suite runs with the application connected as the restricted `evolutyz_app` role against an isolated `<db>_test`
database. It reads the credentials from `~/.config/evolutyz/db.env` (override with `EVOLUTYZ_DB_ENV_FILE`) and takes the
host and database name from `DATABASE_URL`; the superuser is used only to create and provision the test database.
```bash
cd backend
source .venv/bin/activate
pip install -e ".[dev]"      # pytest, pytest-asyncio, pyyaml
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
- [Database Roles & Credentials](docs/database-roles.md)
- [Implementation Roadmap](docs/implementation-roadmap.md)

