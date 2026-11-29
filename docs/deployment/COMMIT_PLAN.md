# Proposed logical commits (NOTHING is committed yet; branch `dev`)

Rules from the project: `dev` branch only, never commit `.env` / `.env.example` / `.claude/`, minimal messages, ask before committing or pushing.
Each group builds and tests on its own in this order. Stage with explicit paths, never `git add -A`.

| # | Message | Paths |
|---|---|---|
| 1 | `feat(blog): persisted generation jobs, automatic visuals, exports with images` | `backend/alembic/versions/0012_*`, `backend/app/blog/**`, `backend/app/models/blog_job.py`, `backend/app/schemas/blog_job.py`, `backend/app/api/v1/endpoints/blog_jobs.py`, `backend/app/llm/**`, `backend/tests/test_blog_jobs.py`, `backend/tests/test_blog_images_export.py`, earlier edits to `blog.py`, `blog_writer.py`, `config.py` (AI provider settings) |
| 2 | `feat(ui): AI Studio shell, composer, writing studio, library` | `frontend/src/components/{shell,studio,composer,blog}/**` (earlier versions), `frontend/src/app/{page,blog,library,brain}/**`, `frontend/src/lib/{blogApi,brainApi,draftMeta,headings}.ts`, `frontend/{tailwind.config.ts,src/app/globals.css,src/app/layout.tsx,src/app/template.tsx}` |
| 3 | `chore(demo): demo launcher and architecture notes` | `scripts/demo/**`, `docs/architecture/**`, `docs/knowledge/*.md`, `docs/brand/*.draft.*` |
| 4 | `feat(hosted): lease-based job recovery, lazy sweeper, graceful shutdown` | `backend/app/blog/jobs/runner.py`, `backend/app/blog/image_service.py`, `backend/app/main.py` (lifespan), `backend/tests/test_job_recovery_hosted.py` |
| 5 | `feat(hosted): S3 object storage` | `backend/app/brain/ingestion/{s3_storage,storage}.py`, `backend/tests/test_s3_storage.py`, `backend/tests/test_images_s3_flow.py`, `backend/requirements.txt`, `backend/pyproject.toml` |
| 6 | `feat(auth): invite-only accounts, private access links, sessions, admin` | `backend/alembic/versions/0013_*`, `0015_*`, `backend/app/{auth,models/auth.py,schemas/auth.py}`, `backend/app/core/{auth,config,exceptions}.py`, `backend/app/api/v1/endpoints/{auth,admin}.py`, `backend/app/api/v1/router.py`, `backend/tests/{test_auth_sessions,test_access_links}.py`, `frontend/src/{lib/session.ts,components/auth,app/login,app/invite,app/reset,app/access,app/admin}` |
| 7 | `feat(quota): atomic per-user and global usage limits` | `backend/app/quota/**`, `backend/app/models/usage.py`, `backend/tests/test_quota.py` |
| 8 | `feat(early-access): evaluation scope, proposed knowledge, notice` | `backend/alembic/versions/0014_*`, `backend/app/brain/evaluation.py`, `backend/app/models/evaluation.py`, `backend/app/brain/retrieval/evidence.py`, `backend/app/api/v1/endpoints/evaluation.py`, `backend/tests/test_evaluation_scope.py`, `scripts/hosted/init_evaluation_set.py` |
| 9 | `feat(db): Neon provisioning and pooled connections` | `db/neon/**`, `backend/app/database/{session,privileges}.py`, `backend/tests/{test_neon_provisioning,test_pooler_compat,test_runtime_privileges,conftest}.py` |
| 10 | `feat(ux): Home, AI agents, Company Brain, feedback, quiet Early Access notice` | `frontend/src/app/{page,agents,brain}/**`, `frontend/src/components/{brain,shell,blog}/**`, `frontend/src/lib/starters.ts`, `docs/ux/**` |
| 11 | `feat(deploy): single Render image, supervisor, Blueprint, rehearsal harness, docs` | `deploy/**`, `render.yaml`, `backend/requirements-hosted.txt`, `frontend/next.config.ts`, `scripts/hosted/**`, `docs/deployment/**` |

Every commit message ends with the attribution line the harness requires. Review `git diff --stat` per group before staging; a few files
(`config.py`, `router.py`, `main.py`, `blogApi.ts`, `ui.tsx`) span several groups, so use `git add -p` for those.

## Readiness review (2026-11-29)
* **Never staged:** `.claude/` (local tool settings), `.env`, `.env.example`, any `*.env`, `frontend/tsconfig.tsbuildinfo` (now git-ignored), `__pycache__`, `.next*`, `node_modules`, `.venv`.
* **Secret scan** of all 149 changed or new files: no API key, token, private key or connection string with a real password. The only matches are the fake test key in `backend/tests/test_llm_providers.py`
  and the throw-away passwords used by the local rehearsal / tests (`scripts/hosted/rehearsal.py`, `backend/tests/test_auth_sessions.py`). No environment file is tracked.
* **`.gitignore`** gained `.next-mock/` (earlier), `*.tsbuildinfo` and `.claude/settings.local.json`.
* **Repository location:** `origin` is `github.com/srirampatnaik/evolutyz-ai-platform`, not publicly visible (unauthenticated API returns 404) but owned by a personal account. Decide whether
  to push there or to a private repository in the company's GitHub organization. No public repository must ever hold this code.
* Added since the plan: `scripts/hosted/{real_e2e_test,post_deploy_check}.py` (group 11), the checksum setting in `s3_storage.py` (group 5), `docs/ux/**` (group 10).
