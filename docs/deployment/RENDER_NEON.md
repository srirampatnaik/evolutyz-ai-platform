# Early Access deployment: Render Free + Neon Free

This is the complete, step-by-step guide to run the Evolutyz AI Studio **Early Access marketing review** on free tiers, for months,
without your Mac being switched on. Nothing in this repository creates a cloud resource or deploys by itself: you do every step
below, on purpose.

> **What you get.** One Render web service (one Docker image: the Next.js UI on Render's public port, the FastAPI API on loopback),
> one Neon PostgreSQL project (with pgvector), one Neon Object Storage bucket for generated images. Invite-only accounts,
> usage limits, an Early Access banner, and an evaluation knowledge set that is kept apart from the official Brain.
>
> **What it is not.** Render's own documentation says free instances are *not for production*: the service can be restarted at any
> time and takes about a minute to wake after 15 idle minutes. That is acceptable for an invite-only review, and the application is
> built so a restart never loses data or silently re-spends money (see section 9).

Contents: 1 Accounts and prerequisites · 2 Neon database · 3 Neon Object Storage · 4 Provision, migrate · 5 Render service ·
6 First admin · 7 Evaluation knowledge · 8 Invite the marketing team · 9 How jobs behave · 10 Backups and recovery ·
11 Watching the free-tier limits · 12 Verify the deployment · 13 Roll back · 14 Moving to company infrastructure ·
15 Measured resource use · 16 Fallback architecture · Appendix: environment variables

---

## 1. Accounts and prerequisites

You need (all free, no credit card should be requested; if one is, stop and re-read the plan names):

| Need | Where | Notes |
|---|---|---|
| GitHub repository access | github.com | Render builds from your repository. The code must be **pushed** first. That is your decision (nothing here pushes). |
| Render account | render.com | Sign in with GitHub. Plan **Free** for the web service. |
| Neon account | neon.com | Plan **Free**. |
| Anthropic API key | console.anthropic.com | A **dedicated** key for this deployment, with a **monthly spend limit set in the Anthropic console**. |
| OpenAI API key | platform.openai.com | A **dedicated** project key with a spend limit (images). |
| Your computer | | `git`, `docker` (optional), `psql` 16+, and the backend virtual environment (`backend/.venv`). Only for one-off setup tasks. |

Keep every secret in a password manager. Never paste a key into a chat, a ticket, an e-mail or a file in this repository.

Create a private file for the one-off tools (mode 600, outside the repository):

```bash
mkdir -p ~/.config/evolutyz && chmod 700 ~/.config/evolutyz
cat > ~/.config/evolutyz/hosted.env <<'EOF'
# values are filled in below; this file stays on your computer
EOF
chmod 600 ~/.config/evolutyz/hosted.env
openssl rand -hex 32   # run twice: one value for the migrator password, one for the app password (64 hex characters each)
```

## 2. Neon database (create the project)

1. Open **https://console.neon.tech** and sign up (free; no card). Choose the **Free** plan.
2. Click **New Project**. Project name: `evolutyz-early-access`. **Region: AWS US East 2 (Ohio)** (`aws-us-east-2`): it is one of the regions that has
   Object Storage, and Render has an Ohio region. Under *Services* leave **Postgres database** on and expand it to pick **Postgres 16 or newer**.
   Click **Create project**. (Region cannot be changed later.)
3. Neon creates a root branch (shown as `production` in the console), a database `neondb` and an owner role `neondb_owner`.
4. Click **Connect** at the top of the sidebar. Two strings are needed from this dialog (the dialog has a *Connection pooling* switch):
   * **Direct** (switch off): host like `ep-…us-east-2.aws.neon.tech`. For provisioning, migrations and backups only. **Never goes on Render.**
   * **Pooled** (switch on): host contains `-pooler`. The hosted service uses this one, but with the restricted `evolutyz_app` role instead of the owner.
5. Put them in your private file (section 1):

```bash
export NEON_OWNER_DIRECT_URL='postgresql://neondb_owner:<password>@<direct-host>/neondb?sslmode=require&channel_binding=require'
export EVOLUTYZ_MIGRATOR_PASSWORD='<64 hex>'
export EVOLUTYZ_APP_PASSWORD='<64 hex>'      # a different value from the migrator's
```

Neon facts that shaped this design (Neon documentation, checked 2026-11-29): the Free plan allows **100 compute hours per project per month** and **1 GB** of Postgres
storage, suspends the database after **5 idle minutes** (wakes in a few hundred milliseconds, cannot be kept awake), keeps about **6 hours** of restore
history and no scheduled backups (so you make your own, section 10). Neon gives no PostgreSQL superuser; roles you create with SQL get no special rights.

## 3. Neon Object Storage (generated images)

Generated images must live outside Render (its disk is erased at every restart). Neon Object Storage is S3-compatible and has a **5 GB** free allowance per project.

**Compatibility checked before relying on it** (Neon documentation, pages last updated 2026-11-04 to 11-25; nothing could be tested against a real Neon project from here):

| Need | What Neon documents | What we do |
|---|---|---|
| Addressing | path-style only | forced in the S3 client (`addressing_style: path`), tested |
| Signatures | SigV4 only | `signature_version: s3v4`, tested |
| Checksums | Neon's own JavaScript example sets `requestChecksumCalculation: WHEN_REQUIRED` because newer SDKs add checksum headers | **we set the boto3 equivalent** (`request_checksum_calculation` and `response_checksum_validation` = `when_required`): a PUT then carries no CRC32 header (verified on a prepared request) |
| Operations we use | PutObject, GetObject, HeadObject, DeleteObject are supported | only those four are used; no ACL, policy, presigned or public access |
| Private bucket | default access level `private`, **cannot be changed after creation** | we create it private and never make it public |
| Credentials | a Neon credential with scope `storage:read` and/or `storage:write` maps to an access key id + secret; **tied to the branch it was created on** (and its descendants), not restrictable to one bucket | create one credential with both scopes on the production branch |
| Status | **no page says whether it is beta or GA** | treat the first weeks as a trial; keep the backups in section 10 |
| Endpoint | per branch, e.g. `https://br-…​.storage.c-2.us-east-2.aws.neon.tech`; formula not documented | copy the exact value Neon shows (do not build it by hand) |
| Throttling | may answer `503 SlowDown` | the S3 client retries with back-off (3 attempts) |

Steps:

1. In the project, select the **production** branch and open the **Object storage** tab → **New bucket**. Name `evolutyz-ai-hub` (the live bucket), access level **private**, **Create**.
2. Credentials: click **Connect** → **Storage** tab → client **S3 client**. Copy `AWS_ENDPOINT_URL_S3` (this is `S3_ENDPOINT_URL`), `AWS_REGION` (`us-east-2`), `AWS_ACCESS_KEY_ID` and
   **Reveal credential** for `AWS_SECRET_ACCESS_KEY`. (Alternative: **Settings → Credentials → Create credential**, name it, tick `storage:read` and `storage:write`.)
   The secret is a password: put it only in your private file and later in Render.
3. Add to `~/.config/evolutyz/hosted.env`: `S3_ENDPOINT_URL`, `S3_BUCKET=evolutyz-ai-hub`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_REGION=us-east-2`.
4. Do **not** create child branches of the production branch: their credentials and bucket contents are copy-on-write views of it, and a reset discards bucket changes.

Neon states: downloads count toward the project's 5 GB monthly transfer allowance shared with Postgres; deletes are soft; lifecycle rules and versioning are stored but not enforced.

Self-test of the credentials (from your computer; it writes, reads and deletes one tiny object):

```bash
source ~/.config/evolutyz/hosted.env
cd backend && source .venv/bin/activate
KNOWLEDGE_STORAGE_BACKEND=s3 python - <<'PY'
from app.brain.ingestion.storage import get_storage
s = get_storage(); s.put("selftest/hello.txt", b"hello"); assert s.get("selftest/hello.txt") == b"hello"; assert s.exists("selftest/hello.txt"); s.delete("selftest/hello.txt"); print("object storage OK")
PY
```
If this fails with an error code (for example `AccessDenied` or `InvalidAccessKeyId`), the credential or endpoint is wrong; if it fails with a checksum or header error, stop and tell me: the fallback is any other S3-compatible bucket with no code change.

## 4. Provision the database roles and run the migrations

The application never connects as the owner. Three roles exist: `evolutyz_owner` (owns the tables, cannot log in), `evolutyz_migrator` (runs migrations from your computer only) and
`evolutyz_app` (the hosted service: only the grants in `backend/app/database/privileges.py`). Neon has no superuser, so use the Neon variant of the provisioning script.

**No `psql` installed?** Use the one inside Docker (Docker Desktop must be running). Define this helper once per terminal window:

```bash
cd <repository>
neonpsql() { docker run --rm -i -v "$PWD/db:/db:ro" -e EVOLUTYZ_MIGRATOR_PASSWORD -e EVOLUTYZ_APP_PASSWORD pgvector/pgvector:pg16 psql "$@"; }
source ~/.config/evolutyz/hosted.env

# 0) once: derive the other connection strings from the one Neon shows you (nothing secret is printed)
python3 scripts/hosted/neon_urls.py save

# 1) roles, ownership, default privileges (run as the Neon owner; idempotent; no passwords in the file)
neonpsql "$NEON_OWNER_DIRECT_URL" -v ON_ERROR_STOP=1 -f /db/neon/provision_roles.sql

# 2) set the two login passwords from your environment (the values never appear on the command line)
neonpsql "$NEON_OWNER_DIRECT_URL" -v ON_ERROR_STOP=1 -q -f /db/neon/set_role_passwords.sql

# 3) migrate over the DIRECT connection as the migrator (it assumes the owner role per session)
source ~/.config/evolutyz/hosted.env        # now also contains MIGRATION_DATABASE_URL and MIGRATION_ROLE
cd backend && source .venv/bin/activate
alembic upgrade head                        # runs 0001 ... 0015
python -m app.database.privileges           # must print: privilege check passed
```

Why direct for migrations: the pooler (PgBouncer in transaction mode) does not keep `SET ROLE` or session state between statements. The hosted service uses the pooled host; that combination was tested (section 15).

The tables added for the hosted product (`users`, `auth_tokens`, `user_sessions`, `auth_events`, `auth_rate_events`, `usage_events`, `evaluation_authorizations`, `feedback_notes`; migrations 0013 to 0015) are purely additive.

**Rotating database passwords** (for example after one was shown in a screenshot): reset the owner password in Neon (**Roles & Databases**), update `NEON_OWNER_DIRECT_URL`;
for the other two, put new 64-hex values in `EVOLUTYZ_MIGRATOR_PASSWORD` and `EVOLUTYZ_APP_PASSWORD`, run step 2, then `python3 scripts/hosted/neon_urls.py save`
(it replaces the derived URLs), run the privilege check, and update `DATABASE_URL` on Render.

## 5. Render service

**5.1 Put the code in a private GitHub repository you control** (Render builds from GitHub). Use a **private** repository owned by the company's GitHub
organization if one exists. The current `origin` is a private repository under a personal account (`srirampatnaik/evolutyz-ai-platform`): decide whether
that is acceptable before pushing anything; never make company code public. Pushing is your decision (the commit plan is `docs/deployment/COMMIT_PLAN.md`).

**5.2 Create the Render account and connect GitHub.** Open **https://dashboard.render.com**, sign up (GitHub login is easiest), workspace plan **Hobby/Free**.
In **Account Settings → Account Security → Git Deployment Credentials → Add credential → GitHub**, authorize Render. If your private repo is not listed later,
open **https://github.com/apps/render/installations/new** and grant access to that repository under *Repository access*.

**5.3 Create the service from the Blueprint.**
1. Dashboard → **New + → Blueprint**.
2. Click **Connect** next to your repository; give it a name (`evolutyz-nexus`) and pick the branch to deploy (Blueprint path stays `render.yaml`).
3. Render lists the planned change: **one Web Service, plan Free, region Ohio**. If it shows anything paid (a database, a Key Value store, a non-free plan), **stop**:
   nothing in `render.yaml` should cause that.
4. It prompts for each secret (marked `sync: false`). Type them in; they are stored encrypted by Render and never in the repository:

| Variable | Value |
|---|---|
| `PUBLIC_BASE_URL` | `https://evolutyz-nexus.onrender.com` (your best guess; you fix it after step 6 if Render picked a different name). No trailing slash. |
| `DATABASE_URL` | Neon **pooled** string for **`evolutyz_app`**: `postgresql://evolutyz_app:<EVOLUTYZ_APP_PASSWORD>@<pooled-host>/neondb?sslmode=require` |
| `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_REGION` | from section 3 |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` | the dedicated keys (spend limits already set in each provider console) |

   `SESSION_SECRET` is generated by Render (256-bit). **Never** add `MIGRATION_DATABASE_URL`, the owner URL or any migrator/bootstrap password: the service refuses to start if it finds them.
5. Click **Deploy Blueprint**. The first build takes roughly 10 to 15 minutes (watch **Logs**). Build limits apply to Free workspaces; if builds are blocked Render says so.
6. When the service shows **Live**, open `https://<service>.onrender.com/health`: it must answer `{"status":"ok", ...}`. If the address differs from `PUBLIC_BASE_URL`,
   open the service → **Environment**, fix `PUBLIC_BASE_URL`, **Save, rebuild and deploy** (or *Manual Deploy → Deploy latest commit*).

What the service does at start: it checks that it is connected as the restricted runtime role (and stops if it is a superuser, owner or migrator), recovers
interrupted jobs by lease, and serves. It starts **no** Redis, Celery, Beat or browser process.

Free-plan facts (Render documentation, 2026-11-29): 512 MB RAM, 0.1 CPU, 750 free instance hours per month for the workspace (one always-on service fits; do not
add a second free service), spin-down after 15 minutes without inbound traffic (about one minute to wake), no persistent disk, may be restarted at any time,
outbound SMTP blocked (the app sends no e-mail), SIGTERM then SIGKILL after 30 seconds (Render's default; Free services cannot set `maxShutdownDelaySeconds`). Pre-deploy commands are not available on Free
instances, which is why migrations run from your computer. Region cannot be changed after creation.

**5.4 Client address (one setting to verify).** Per-address rate limits need the visitor's real address; **Render's documentation does not describe its forwarded-address
header**, so it must be observed. Until you set it, every visitor counts as one shared address with **no per-address limit** (the per-account limit of 5 failed sign-ins
per 15 minutes still applies, so nobody can be locked out by strangers). After section 6, signed in as administrator, open
`https://<service>/api/v1/admin/client-info` in the browser, compare `x_forwarded_for` with your own public address (search "what is my IP"), and set `TRUSTED_XFF_INDEX`
to the position **from the right** of your address (usually `1` or `2`). Then `client_ip_used_for_rate_limits` must equal your address.

Verified on `evolutyz-nexus`: `X-Forwarded-For` arrives with 3 entries, the visitor's address third from the right, and forged entries are added to the left of it, so `TRUSTED_XFF_INDEX=3` (set in `render.yaml`). Re-verify, including with forged headers, if the hosting chain changes (custom domain, extra proxy).

## 6. Your owner account

From your computer (this uses the restricted `evolutyz_app` credentials, nothing more):

```bash
bash scripts/hosted/create_owner.sh --check      # creates nothing
bash scripts/hosted/create_owner.sh              # asks for your work e-mail and name
```

(The app refuses an `https` site address without the hosted safeguards, so the helper runs it with them, from an empty directory so no local `.env` applies.)

It prints a one-time link (`…/invite#t=…`). Open it, choose a password (12+ characters), and you are signed in as the **Workspace owner**. The owner account is
created with the access it needs to use the product normally: it manages sharing and settings **and** can write and review content (a person still cannot review
their own draft: that safeguard is in the database). The script refuses to run again once an owner exists. (Without `--invite` it asks for a password with a hidden prompt.)

## 7. Evaluation knowledge (public sample information only)

Policy, in short: the marketing team reviews the Blog Agent using **public Evolutyz website content** and a **proposed** Brand
Constitution. They are kept in a separate scope (`product:eval-early-access`), nothing is copied from or to the official Brain, nothing
is marked approved, and drafts written from them can never be approved for publication. Details are in section 7.1.

```bash
source ~/.config/evolutyz/hosted.env
cd backend && source .venv/bin/activate
export DATABASE_URL='<pooled evolutyz_app string>'
export KNOWLEDGE_STORAGE_BACKEND=s3
export EVALUATION_SCOPE=product:eval-early-access
python ../scripts/hosted/init_evaluation_set.py --check     # verifies the files and hashes only
python ../scripts/hosted/init_evaluation_set.py             # loads 6 public documents and the proposed constitution
```

Then sign in as administrator → **People & access → Evaluation set** and **Authorize** each public document and the proposed constitution,
typing a reason (it is recorded with your name). Authorizing is an explicit human decision; the script never does it. You can revoke at any
time and the change applies immediately.

### 7.1 What "evaluation" means (and does not)

| | Official Brain (unchanged) | Early Access evaluation set |
|---|---|---|
| Scope | `corporate`, `product:<x>` | `product:eval-*` only (the database refuses anything else) |
| Knowledge needed | approved source + approved document + `EXTERNAL_MARKETING_OK` | public website sample documents an administrator authorized |
| Constitution needed | approved | proposed (draft / in review), authorized |
| Status shown | Approved | **Pending / Proposed / Evaluation only** |
| Drafts | can be approved by a different reviewer | **cannot be approved** (API refuses); exports carry a visible "EVALUATION DRAFT" warning |

The hosted build runs with `EVALUATION_ONLY=true`, so it cannot generate from any other scope even if one existed.

## 8. Share the workspace with marketing colleagues (private links, no passwords)

Click **Share** at the top of any page → enter **Name** and **Email address** → **Create private link**. The person gets "Guest collaborator" access: they can create,
refine, review and export content, explore the Company Brain and send feedback; they cannot manage access. The link looks like `https://<service>/access#t=…`. It is
shown **once**: send it to that person privately. They open it, see "Welcome, <name>" and press **Continue**: no form, no password.

* **Who has access** (in the same dialog): see everyone, **Renew** (a new private link when their session ended; older unused ones stop working) or **Revoke** access (and **Restore** it later).
* **Single use, expiring, revocable, scanner-safe.** Links work once and expire after 72 hours. Opening the page (what an e-mail scanner does) never uses the link up; only pressing Continue does.
* **Staying signed in.** Sessions last 14 days of inactivity and at most 30 days.
* **Guest feedback** appears in your account menu → **Owner settings** → *Feedback from reviewers*. There you also find the evaluation knowledge, a read-only view of the **usage limits**, and
  (under *Advanced*) per-person roles, reset links and sign-out controls.
* **Usage limits** (hosted values: 5 articles, 10 rewrites and 10 extra images per person per day, up to 3 images per article; shared monthly budgets of 150 articles, 300 rewrites and 500 image generations) are service settings:
  change the `QUOTA_*` values in `render.yaml` (and in Render → Environment) and redeploy. The hard spending caps live in your Anthropic and OpenAI consoles.

The slim notice at the top of every page reads: *"Early access. Generated content and proposed company knowledge are for evaluation and need review before publication."*

### 8.1 Before you invite anyone: the real-provider smoke test (two small paid calls, run by you, once)

Every earlier test used mock providers. Run this once to prove the real keys, model names and image model work:

```bash
cd backend && source .venv/bin/activate
export LLM_PROVIDER=anthropic IMAGE_PROVIDER=openai ANTHROPIC_API_KEY=... OPENAI_API_KEY=...   # your dedicated keys (typed, never committed)
export ANTHROPIC_MODEL=claude-sonnet-5-5 OPENAI_IMAGE_MODEL=<your image model>
python ../scripts/hosted/real_smoke_test.py                           # checks configuration only; calls nothing
python ../scripts/hosted/real_smoke_test.py --i-approve-paid-calls    # ONE short writing call + ONE low-quality image (a few cents)
python ../scripts/hosted/real_smoke_test.py --i-approve-paid-calls --storage    # also writes/reads the image through your S3 bucket
```

This only proves the keys and models. The **real end-to-end test** below exercises the actual hosted workflow (retrieval, outline, article, hero and section images, storage, draft, exports):

```bash
# 1) in Manage access, create a private link for a dedicated test editor (Content Editor role), e.g. qa@yourcompany.com
python scripts/hosted/real_e2e_test.py --base-url https://<service>.onrender.com --access-link 'https://<service>/access#t=...'                          # checks readiness, spends nothing
python scripts/hosted/real_e2e_test.py --base-url https://<service>.onrender.com --access-link '<a NEW link>' --i-approve-paid-calls                  # asks you to type SPEND
```
Worst case it makes 2 writing calls and 3 image calls, once, with no retries. Do this before sending the first private link to the marketing team.

### 8.1 Temporary public demo (no sign-in)

`PUBLIC_DEMO_MODE=true` lets **anyone who has the URL** use the workspace without an account. No migration is needed.

* **A visitor can:** read the evaluation knowledge, create articles and images, edit, rewrite and export **their own** articles, send feedback.
* **A visitor cannot:** see anyone else's articles, review or approve, or reach owner settings, users, invitations or evaluation authorizations.
* **Identity:** a signed browser cookie (30 days). Clearing cookies or switching browser or device loses access to that visitor's articles; you
  still see them in your library.
* **Owner:** open `/login` directly (visitors are shown no sign-in link) and sign in as before. Accounts and private links keep working.
* **Spending limits:** visitors share a daily budget (`DEMO_GLOBAL_*_PER_DAY`), each network address has its own (`DEMO_IP_*`, an office
  usually counts as one address), and the monthly `QUOTA_GLOBAL_*` budgets still cap everything. Visitor use counts against those monthly budgets.
* **End the demo:** set `PUBLIC_DEMO_MODE=false` and redeploy. Sign-in is required again immediately; nothing is deleted.

## 9. How jobs behave (cold starts, restarts, interruptions)

* Generation jobs are rows in the database with a heartbeat **lease**. If the service restarts, no job is ever blindly re-run:
  a job without a saved article becomes *Failed (interrupted)* and the user is told a paid call may have been billed; a job whose article is
  saved keeps it and its unfinished images become *uncertain*, retried only by an explicit click.
* A **new instance never marks the old instance's healthy jobs as interrupted** (Render briefly runs both during a deploy): recovery
  looks only at lease age.
* On SIGTERM the service stops cleanly within 25 seconds and hands its job leases back, so its successor recovers them at once.
* The sweeper that watches for orphaned work runs **only while something is queued or running**, so an idle service makes no
  database queries and Neon can sleep.
* The first request after 15 idle minutes waits about one minute for Render to wake (then Neon wakes in under a second).
  A job needs the browser tab open only for the first minutes: polling keeps the service awake, and a job normally finishes well before the
  15-minute idle limit.

## 10. Backups and recovery (free tiers do not back up for you)

Neon Free keeps only ~6 hours of history and no scheduled backups. Make your own, at least weekly and before every deploy that changes data:

```bash
source ~/.config/evolutyz/hosted.env
docker run --rm -v "$PWD:/out" pgvector/pgvector:pg16 sh -c 'pg_dump "$0" -Fc -f /out/evolutyz-'$(date +%F)'.dump' "$NEON_OWNER_DIRECT_URL"       # or: pg_dump ... if you have it installed
gpg --symmetric --cipher-algo AES256 evolutyz-$(date +%F).dump && rm evolutyz-$(date +%F).dump     # keep the .gpg off this machine too
# images (S3 API, path-style):
AWS_ACCESS_KEY_ID=$S3_ACCESS_KEY AWS_SECRET_ACCESS_KEY=$S3_SECRET_KEY aws s3 sync "s3://$S3_BUCKET" ./bucket-backup --endpoint-url "$S3_ENDPOINT_URL"
```

Restore into an **empty** Neon database (new project or recreated database):

```bash
psql "$NEON_OWNER_DIRECT_URL" -v ON_ERROR_STOP=1 -f db/neon/provision_roles.sql          # roles first (section 4, steps 1-2)
pg_restore -l evolutyz-YYYY-MM-DD.dump | grep -v -E 'DEFAULT ACL|COMMENT - EXTENSION' > restore.list   # skip what provisioning already did
pg_restore --no-owner --exit-on-error -L restore.list -d "$NEON_OWNER_DIRECT_URL" evolutyz-YYYY-MM-DD.dump   # keeps table privileges, drops the old owner
psql "$NEON_OWNER_DIRECT_URL" -v ON_ERROR_STOP=1 -f db/neon/provision_roles.sql          # again: moves ownership to evolutyz_owner
python -m app.database.privileges                                                        # must print OK
aws s3 sync ./bucket-backup "s3://$S3_BUCKET" --endpoint-url "$S3_ENDPOINT_URL"
```

Within the last ~6 hours you can instead use Neon's **Instant restore** (project → Backup & restore) for the database.

## 11. Watching the free-tier limits

| Limit | Where to look | Rule of thumb |
|---|---|---|
| Neon compute 100 CU-hours / month | Neon Console → Billing / Usage | Idle service = no queries = database asleep. **Do not add an uptime monitor / pinger**: it would keep Render and Neon awake all month. |
| Neon storage 1 GB | Console → Usage | The whole evaluation set is a few MB; only drafts and job history grow (KB per article). |
| Neon transfer 5 GB / month (shared with Object Storage) | Console → Usage | Each image view is one download (~1-2 MB). |
| Neon Object Storage 5 GB | Console → Storage | ~1-2 MB per image; the full 500 image generations a month can add about 0.5-1 GB each month, so check usage monthly. |
| Render 750 instance hours | Render → Billing → Usage | One service that sleeps when idle stays far below it. |
| Render build/pipeline minutes | Render → Billing | `autoDeploy: false`: you decide when to build. |
| Your AI spend | Anthropic and OpenAI consoles | Set the **hard monthly spend limit there**; the in-app limits are a second line of defence. |

Inside the app, `GET /api/v1/blog/usage` (shown to each reviewer on the New content screen) reports the remaining quota.

## 11.1 Genuine blockers before the first invitation (everything else is done)
1. **Your accounts and approval:** push the code to GitHub, create the Render and Neon accounts/projects, and enter the secrets yourself (nothing else can do this for you).
2. **Neon Object Storage steps** (bucket, access key, endpoint) follow Neon's console, which was not available to test; do the self-test in section 3.
3. **Real-provider smoke test** (section 8.1): two small paid calls, only you can approve them.
4. **Client address** (`TRUSTED_XFF_INDEX`, section 5): one value to confirm after the first deploy; until then sign-in is protected per account only.
5. **Marketing-team content choices:** you decide which public documents and which proposed constitution an administrator authorizes for evaluation.

## 12. Verify the deployment (after the first deploy and after every deploy)

**12.1 Automatic, free, read-only checks** (no sign-in, no paid call, no data created):

```bash
python scripts/hosted/post_deploy_check.py https://<service>.onrender.com
```
It checks: `/health` and the cold-start time of that first request; API documentation not public; every API route refuses anonymous callers; management routes not mounted;
security headers; no CORS; a cross-origin sign-in is refused; sign-in failures are generic and **throttled per account**; an unknown access link is refused.

**12.2 By hand, in the browser (10 minutes):**
1. Open the site signed out: you land on **Sign in**; a slim Early Access notice is visible; there is no developer button.
2. Sign in as administrator (section 6), set `TRUSTED_XFF_INDEX` (section 5.4).
3. Profile menu → **Manage access** → create a private link for a test editor (your own second e-mail), open it in a private window, press **Continue**. Open the **same link again**: it must say it was already used.
4. As that editor: **My content** is empty, **Company Brain** shows the proposal with "To confirm" tags, **AI agents** shows Blog Writer.
5. As a different reviewer: open a draft → **Review**: *Approve* is disabled with the "Evaluation draft" notice; *Reject* works.

**12.3 Real end-to-end generation (paid, once, only after you approve the spend)**: `scripts/hosted/real_e2e_test.py` (section 8.1) creates ONE real article with images through the deployed site
and checks every stage, the stored images, and the three exports.

**12.4 Quotas.** After two real articles by the same test editor, a third attempt must be refused with "You have used your 2 article generations for today" and nothing is spent
(`GET /api/v1/blog/usage` shows 0 left).

**12.5 Persistence.** Note the draft id printed by the end-to-end test. In Render: service → **Manual Deploy → Deploy latest commit** (a full restart). When it is Live, create a
**new** private link for the test editor and run `python scripts/hosted/real_e2e_test.py --base-url https://<service> --access-link '<new link>' --verify-draft <draft id>`: the article, images
and exports must still be there (free).

**12.6 Cold start.** Leave the site untouched for 20 minutes (Render spins it down), then open the address and time it: about one minute for the first page; the next page loads normally.
Neon wakes in well under a second. If you open the address from a phone first, you will see Render's own loading page; that is expected on the Free plan.

## 13. Roll back

* **Application:** Render → your service → **Events/Deploys** → pick the previous successful deploy → **Rollback** (Render keeps the last two).
* **Database:** migrations are additive, so the previous image runs fine on the newer schema. Do not run `alembic downgrade` in production unless a
  restore point exists (section 10).
* **Access problem:** an administrator can disable an account or revoke all its sessions from **People & access**; if you lose the only
  administrator, run `python -m app.auth.bootstrap --email <you> --invite --allow-additional` from your computer.
* **Leaked key:** rotate it in the provider console first, then update the Render variable and redeploy.

## 14. Moving to company infrastructure later

Everything is standard and portable; nothing depends on Render or Neon specifically:

| Piece | Today | Company infrastructure |
|---|---|---|
| Runtime | one Docker image (`deploy/render/Dockerfile`) | the same image on any container platform / Kubernetes (set `PORT`) |
| Database | Neon Postgres + pgvector | any Postgres 14+ with pgvector: `pg_dump`/`pg_restore` (section 10), `db/provision_roles.sql` (superuser) or `db/neon/provision_roles.sql` |
| Files | Neon Object Storage | any S3-compatible store: change `S3_ENDPOINT_URL`, keys, `aws s3 sync` the objects |
| Sign-in | invite-only accounts in Postgres | replace the body of `get_current_principal` (`backend/app/core/auth.py`) with the company identity provider (OIDC/SSO); roles and every endpoint stay as they are |
| Secrets | Render environment | the company secret manager injecting the same variable names |
| Pooling | PgBouncer (Neon) | `DB_PREPARED_STATEMENTS=auto|on|off` (section 15) |
| Quotas, evaluation policy, banner | environment variables | keep, or set `EVALUATION_ONLY=false` and use the official approval workflow |

## 15. Measured resource use

Measured on 2026-11-28 with `scripts/hosted/rehearsal.py`: the real hosted image (`deploy/render/Dockerfile`) in Docker with
`--memory 512m --memory-swap 512m --cpus 0.1` (the Render Free limits), against a throw-away PostgreSQL 16 + pgvector behind PgBouncer 1.26
(transaction pooling, TLS with certificate verification, as on Neon's pooled endpoint), an S3-compatible store, and **mock** AI providers
spoken to by the real Anthropic/OpenAI client libraries. Zero paid calls. Repeat it any time: `python scripts/hosted/rehearsal.py`.

| What | Result (512 MB / 0.1 CPU) |
|---|---|
| Cold start until `/health` answers | **73 s** (a restart of the same container: 56 s). Render's own wake-up adds about a minute on top after idling. |
| Idle memory | **115 MiB** (Python API 115, Next.js 77 as seen per process; container total ≈ 115 MiB) |
| Peak memory: creating accounts (Argon2) | 148 MiB |
| Peak memory: one full article + 3 images | **183 MiB** (44 s end to end) |
| Peak memory: manual image generation that takes 45 s at the provider | 184 MiB; the request succeeded in 45.6 s through the Next.js proxy (its 30 s default would have cut it; `proxyTimeout` is 240 s) |
| Peak memory: 8 rounds of image downloads and Markdown / HTML / ZIP exports | 185 MiB (image 0.24 s, ZIP 0.56 s, HTML 0.59 s on average) |
| Peak memory: 4 users at once (240 page and API requests incl. ZIP exports) | **195 MiB**, **0 errors**; median 0.7 s, 95th percentile 2.8 s, worst 8.2 s |
| Database connections | 4 server connections to PostgreSQL after the load (the app pool is 3 + 2 overflow, and PgBouncer shared them) |
| Sign-in / accept an invitation | about 2.5 s each (Argon2id at 0.1 CPU: deliberately slow, serialised so a burst cannot use much memory) |
| SIGTERM during a running job | stopped in **1.1 s**, exit code 0, job lease handed back; after restart the job shows *Failed (interrupted before article)*, the session cookie still worked, earlier articles and images were intact |

Peak is roughly **195 MiB of 512 MiB**, about 38 percent, with the concurrent-user test included, so the combined service **does fit** with
a wide margin. Honest limits of this test: the mock providers return small images (about 30 KB; real ones are 1 to 2 MB, which adds
roughly 10 to 20 MB while an export is built), the CPU limit is Docker's fair-share limit and Render's scheduler may behave differently, the
database was local (Neon adds its sub-second wake-up and network latency), and four simultaneous users is the target review size, not a stress
test. Before inviting the whole team, repeat steps 4 to 7 of section 12 on the real deployment and watch **Render → Metrics → Memory**.

**Prepared statements through the pooler (measured).** Neon's pooled endpoint is PgBouncer in transaction mode. `backend/tests/test_pooler_compat.py` drives the
application's engine through a real PgBouncer 1.26.1 with 2 server connections shared by 5 client connections: with prepared statements **off**: 0
errors in 192 transactions; with prepared statements **on** against a pooler that supports them (`max_prepared_statements=1000`, as Neon documents): 0
errors; **on against a pooler without that support: 21 errors in 96 transactions** (`prepared statement does not exist`). Advisory transaction locks
(used for quota atomicity) and `SELECT … FOR UPDATE` worked through the pooler; 30 concurrent quota reservations granted exactly the 5 allowed. The
default `DB_PREPARED_STATEMENTS=auto` therefore switches them **off** whenever the host name contains `-pooler`; set `on` only if you have
verified your pooler.

## 16. Fallback if the combined service cannot stay inside 512 MB / 0.1 CPU

Decide from section 15, not from the idle figure alone. The combined service **fails the test** if any of these happens under the
512 MB / 0.1 CPU limits: peak memory above ~450 MB (the container is killed at 512 MB), generation or page loads so slow that users give up,
errors under four simultaneous users, or a startup so slow that Render's health check gives up. If so, take these steps **in this order**
(each is cheaper and less invasive than the next; none needs a paid plan):

1. **Drop the Node process (saves roughly 100-150 MB and one hop).** Export the UI as static files and let FastAPI serve them
   (`StaticFiles`). Only two screens use dynamic URL segments (`/blog/[id]`, `/blog/job/[jobId]`); they become query-string pages
   (`/blog/view?id=…`). The API, auth, quotas and storage are untouched. One process, one port, no rewrite proxy.
2. **Use the lightest provider path.** Replace the two vendor SDKs (`anthropic`, `openai`, ~60-90 MB when imported) with the small
   `httpx` clients the code already has for OpenRouter (`LLM_PROVIDER=openrouter`, `IMAGE_PROVIDER=openrouter`).
3. **Lower concurrency.** `BLOG_JOB_CONCURRENCY=1`, `QUOTA_MAX_ACTIVE_JOBS_GLOBAL=1`, `DB_POOL_SIZE=2`, `ARGON2_MEMORY_KIB=19456`
   (OWASP's minimum profile).
4. **Two free services instead of one.** Static UI on a free static host (Cloudflare Pages / Netlify / GitHub Pages) calling the Render API
   cross-origin. This reintroduces CORS and cross-site cookies (`SameSite=None`), so it needs a small, reviewed auth change; do not do it unless 1 to 3
   are not enough. Check each host's current free terms first.
5. **A different free host with more memory** (for example an always-free VM from a cloud provider, or a container host with a bigger free
   allowance). The image and the environment variables are portable (section 14), so this is a redeploy, not a rewrite. Verify the current
   terms and any card requirement before relying on one.

If none of these is acceptable, the only remaining option is a paid instance, which is outside this brief.

---

## Appendix: environment variables (names only)

See `deploy/hosted.env.example` for the full list with comments, and `render.yaml` for what is fixed versus secret. Rules enforced at start-up in
hosted mode (`DEPLOYMENT_MODE=hosted`): `ENVIRONMENT=production`; `DEV_AUTH_ENABLED` must be off; `SESSION_SECRET` ≥ 32 characters;
`PUBLIC_BASE_URL` must be https; quotas on; `EVALUATION_ONLY` and `EARLY_ACCESS_MODE` on; `KNOWLEDGE_STORAGE_BACKEND=s3`; the database
connection is always certificate-verified; `MIGRATION_DATABASE_URL` and migrator/bootstrap passwords must **not** be present. A violation is a
start-up error with a plain message, not a silent fallback.
