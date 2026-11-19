# Database roles and credentials

The platform uses **three PostgreSQL roles** so that the running application cannot change its own audit trail or
schema, even if it is compromised. Before this change every service connected as the `postgres` superuser, which can
simply disable the append-only triggers.

| Role | Login | Purpose | Used by |
|---|---|---|---|
| `evolutyz_owner` | no (`NOLOGIN`) | Owns every application table, sequence and function. | Nobody directly; assumed by the migrator. |
| `evolutyz_migrator` | yes | Runs Alembic. May `SET ROLE evolutyz_owner` but does **not** inherit it. | The `migrate` compose job only. |
| `evolutyz_app` | yes | Runtime role with only the privileges in the manifest. No `CREATEROLE`, `CREATEDB`, `REPLICATION`, `BYPASSRLS`, and no membership in any role. | `backend`, `celery_worker`, `celery_beat`. |
| `postgres` (superuser) | yes | Provisioning (roles, extension, ownership) and local test-database administration. | `db_provision`, the test harness. **Never** the backend, worker, Beat or `migrate`. |

## What the runtime role can and cannot do

The authoritative list is `backend/app/database/privileges.py` (the *manifest*).

- **Audit tables** (`knowledge_source_events`, `brand_constitution_events`): `SELECT` and `INSERT` only. No `UPDATE`,
  `DELETE`, `TRUNCATE`, `TRIGGER` or `REFERENCES`; it does not own the table, so it cannot `ALTER`/`DROP` it, change its
  constraints, or disable/replace its append-only trigger. `SET session_replication_role` is superuser-only.
- **Other tables:** `SELECT` + `INSERT`, plus `UPDATE` / `DELETE` exactly where the code needs them (see the manifest).
  `alembic_version`: nothing.
- **Sequences:** `USAGE` only (`nextval`); no `setval`.
- **Schema `public` / database:** `USAGE` on the schema, `CONNECT` on the database; no `CREATE`, no `TEMP`.

### Restrictive default privileges

`ALTER DEFAULT PRIVILEGES FOR ROLE evolutyz_owner IN SCHEMA public` gives a **new** table `SELECT` + `INSERT` for
`evolutyz_app` and a new sequence `USAGE`. Nothing broader is ever granted by default. `UPDATE` / `DELETE` are granted
explicitly, per table, by the migration that needs them **and** recorded in the manifest.

### Adding a table (checklist)

1. Create it in an Alembic migration (it runs as `evolutyz_owner`, so the default privileges apply).
2. If the runtime needs `UPDATE` and/or `DELETE`, `GRANT` them explicitly in the same migration. For an append-only
   table grant nothing more and add a guard trigger.
3. Add the table (and any sequence) to `TABLE_PRIVILEGES` / `SEQUENCE_PRIVILEGES` in `backend/app/database/privileges.py`.
4. `pytest tests/test_runtime_privileges.py` fails for an unknown table or any privilege that differs from the manifest;
   the `migrate` job runs the same check (`python -m app.database.privileges`) on every deploy and fails the start-up.

## Credentials

Credentials live **outside the repository** in `~/.config/evolutyz/db.env` (directory mode `700`, file mode `600`):

```
POSTGRES_BOOTSTRAP_PASSWORD=<64 lowercase hex>
EVOLUTYZ_MIGRATOR_PASSWORD=<64 lowercase hex>
EVOLUTYZ_APP_PASSWORD=<64 lowercase hex>
```

The three values must be independent. Generate them without printing them:

```bash
umask 077
mkdir -p ~/.config/evolutyz && chmod 700 ~/.config/evolutyz
{
  printf 'POSTGRES_BOOTSTRAP_PASSWORD=%s\n' "$(openssl rand -hex 32)"
  printf 'EVOLUTYZ_MIGRATOR_PASSWORD=%s\n'   "$(openssl rand -hex 32)"
  printf 'EVOLUTYZ_APP_PASSWORD=%s\n'        "$(openssl rand -hex 32)"
} > ~/.config/evolutyz/db.env
chmod 600 ~/.config/evolutyz/db.env
```

- **Docker Compose:** always use `scripts/compose.sh` instead of `docker compose`. It validates the file (permissions,
  strict `NAME=<64 hex>` format) and passes it to Compose with `--env-file`. The file is never sourced by a shell.
  Compose uses *required* interpolation (`${VAR:?...}`) with **no defaults**, so a missing value stops the stack
  instead of falling back to a weak password. `scripts/compose.sh config` (which would print every credential) is refused;
  use `config -q` or `config --no-interpolate`.
- **Who receives what:** the superuser password reaches only `postgres` and `db_provision`; the migrator password only
  `db_provision` (to set it) and `migrate`; the app password only `db_provision` and the three runtime services.
  `tests/test_credential_hygiene.py` enforces this.
- **Your repository `.env`** holds only non-secret settings (ports, API keys for other services, ...). It does not need
  any database credential. The old `POSTGRES_USER` / `POSTGRES_PASSWORD` entries are no longer read.
- **`backend/.env`** must not contain `DATABASE_URL` or any database credential. `backend/.dockerignore` keeps `.env*` out
  of the image build context (previously `COPY . .` baked `backend/.env` into the image).
- **Tests** read the same file (override the path with `EVOLUTYZ_DB_ENV_FILE`). Host and database come from `DATABASE_URL`
  (user and password in it are ignored). Nothing is printed.
- **The old superuser password is exposed.** It was committed to `docker-compose.yml` in the past. Git history is not
  rewritten; the password must be rotated (below) and treated as compromised.

### Start-up order

```
postgres (healthy) → db_provision (superuser, idempotent) → migrate (migrator → owner, then privilege check)
                   → backend, celery_worker, celery_beat (evolutyz_app)
```

`db_provision` runs `db/provision_roles.sql` (roles, extension, schema/database grants, object-by-object ownership
transfer, restrictive default privileges) and `db/set_role_passwords.sql` (passwords from the environment, statement
logging off). Neither touches table privileges, so re-running them never strips grants made by migration `0010`.
`migrate` runs `alembic upgrade head`, then `python -m app.database.privileges`. The backend no longer runs migrations.

`alembic/env.py` requires `MIGRATION_DATABASE_URL` (there is no fallback to `DATABASE_URL`), logs in as the migrator,
refuses a superuser (override only for tests: `MIGRATION_ALLOW_SUPERUSER=1`), runs `SET ROLE evolutyz_owner` and verifies
it, and fails clearly if the database has not been provisioned. Migration `0010_runtime_grants` fails clearly (it does
not skip) if a role is missing or an application object is not owned by `evolutyz_owner`.

### Running Alembic by hand

```bash
export MIGRATION_DATABASE_URL="postgresql://evolutyz_migrator:<password>@127.0.0.1:5435/evolutyz_brain"
export MIGRATION_ROLE=evolutyz_owner
cd backend && alembic upgrade head
```

(Read the password from `~/.config/evolutyz/db.env` yourself; do not paste it into shell history or a tracked file.)

## Rotating the PostgreSQL superuser password

Changing `POSTGRES_PASSWORD` in compose does **not** rotate an existing cluster: the image applies it only when the data
directory is first initialised. `scripts/db_rotate_superuser.sh` alters the role inside the running server. It uses the
container's local-socket `trust` (no old password needed), sends the new password on **stdin** (never on a command line),
disables statement logging for the session, prints only PASS/FAIL lines, refuses lookalike or `brandstori*` containers,
refuses to run while other superuser sessions are connected, and verifies over a non-loopback (scram) connection that the
new password works and a wrong one (and, optionally, the old one) is rejected.

Cut-over sequence for the live development stack (needs explicit approval; **not** performed by the implementation):

1. Back up: `pg_dump` of `evolutyz_brain` to a `0600` file outside the repository, plus an owners/ACL snapshot.
2. Create `~/.config/evolutyz/db.env` (above).
3. Stop only `backend`, `celery_worker`, `celery_beat` by service name (`scripts/compose.sh stop backend celery_worker celery_beat`).
4. `EVOLUTYZ_PG_CONTAINER=evolutyz-postgres EVOLUTYZ_CONFIRM_LIVE_ROTATION=rotate-live-postgres-password scripts/db_rotate_superuser.sh`
5. `scripts/compose.sh up -d` (runs `db_provision`, `migrate`, then rebuilds and starts the services as `evolutyz_app`;
   Postgres is recreated so the port binds to `127.0.0.1`).
6. Verify: `pg_stat_activity` shows `evolutyz_app` for backend/worker/Beat; `alembic current` is `0010_runtime_grants`;
   `python -m app.database.privileges` passes; the sources and counts are unchanged.
7. Remove the old backend images (they contain `backend/.env`) by image ID.

### Recovery and rollback

- **"permission denied for table X" (SQLSTATE 42501)** in a service log means the runtime role is missing a privilege.
  Fix it with one targeted `GRANT` in a new migration plus a manifest entry. Never grant more than the code needs and
  never add anything but `SELECT`/`INSERT` on an audit table.
- **Never return the application to a superuser login**, even temporarily. `evolutyz_owner` is `NOLOGIN`; the migrator
  reaches it only via `SET ROLE` and is used only by the `migrate` job.
- `alembic downgrade 0009_knowledge_source_audit` reverts only the grants of `0010`; roles and ownership stay. The `0009`
  downgrade still refuses while audit events exist.
- The pre-change owners/ACLs can be restored from the snapshot taken in step 1 by a superuser if it is ever required,
  as a deliberate decision, not as a temporary workaround.

## Known limits

- Inside the Postgres container, local-socket and loopback connections are `trust` (`pg_hba.conf`). Anyone with
  `docker exec` access to that container can become any role. The roles protect against a compromised application
  container and against network access; they do not protect against access to the Docker host.
- The `vector` extension is not "trusted": only a superuser can create it, so every database (including the test
  database) is provisioned by a superuser first, and a downgrade below `0001` (which drops it) cannot run as the owner.
- A role can change its own password; this is standard PostgreSQL behaviour and is not restricted here.
- `backend/app/core/config.py` still has a development fallback built from `POSTGRES_*` settings when `DATABASE_URL` is
  unset. Compose always sets `DATABASE_URL`; the fallback no longer matches any real credential after rotation.
