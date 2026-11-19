#!/usr/bin/env bash
# Rotate the PostgreSQL SUPERUSER password of an existing cluster (one-time, or whenever it must change).
#
# Why a script: changing POSTGRES_PASSWORD (compose / env) does NOT change the password of an existing cluster; the
# official image only applies it when the data directory is first initialised. The role password must be altered inside
# the running server. Inside the container, local-socket connections are `trust` in pg_hba, so no old password is
# needed; the new one is sent to psql on STDIN (never on a command line, never in the environment of a long-lived
# process, never printed) with statement logging switched off for the session.
#
#   EVOLUTYZ_DB_ENV_FILE=~/.config/evolutyz/db.env scripts/db_rotate_superuser.sh
#
# Environment:
#   EVOLUTYZ_DB_ENV_FILE                  credentials file (default ~/.config/evolutyz/db.env); the new superuser
#                                         password is POSTGRES_BOOTSTRAP_PASSWORD in that file
#   EVOLUTYZ_PG_CONTAINER                 container to rotate in (default evolutyz-postgres)
#   EVOLUTYZ_CONFIRM_LIVE_ROTATION=rotate-live-postgres-password
#                                         REQUIRED when the container is the real dev database (evolutyz-postgres)
#   EVOLUTYZ_ROTATE_ALLOW_ACTIVE=yes      proceed although other clients are connected (they WILL fail to reconnect)
#   EVOLUTYZ_OLD_POSTGRES_PASSWORD        optional: also prove this old password is now rejected
#
# Run it while backend, worker and Beat are STOPPED (they still hold the old password). Prints only PASS/FAIL lines.
set -euo pipefail

LIVE_CONTAINER="evolutyz-postgres"
CONTAINER="${EVOLUTYZ_PG_CONTAINER:-$LIVE_CONTAINER}"
CRED_FILE="${EVOLUTYZ_DB_ENV_FILE:-$HOME/.config/evolutyz/db.env}"
CRED_DIR="$(dirname "$CRED_FILE")"

die() { echo "FAIL: $*" >&2; exit 1; }
file_mode() { stat -f '%Lp' "$1" 2>/dev/null || stat -c '%a' "$1"; }

# --- target container: exact name, never a lookalike, never someone else's ----------------------------------------
[[ "$CONTAINER" =~ ^[a-z0-9][a-z0-9_.-]*$ ]] || die "invalid container name"
case "$CONTAINER" in brandstori*|*brandstori*) die "refusing to touch a brandstori container";; esac
docker ps --format '{{.Names}}' | grep -qx -- "$CONTAINER" || die "container $CONTAINER is not running"
image="$(docker inspect --format '{{.Config.Image}}' "$CONTAINER")"
case "$image" in pgvector/pgvector:*|ankane/pgvector*) ;; *) die "container image is not a pgvector/postgres image";; esac
if [ "$CONTAINER" = "$LIVE_CONTAINER" ] && [ "${EVOLUTYZ_CONFIRM_LIVE_ROTATION:-}" != "rotate-live-postgres-password" ]; then
  die "this is the live development database; set EVOLUTYZ_CONFIRM_LIVE_ROTATION=rotate-live-postgres-password to proceed"
fi

# --- credentials file: same strict checks as compose.sh; value is read into a variable, never printed -------------
[ -f "$CRED_FILE" ] && [ ! -L "$CRED_FILE" ]   || die "credentials file missing or a symlink"
[ "$(file_mode "$CRED_FILE")" = "600" ]        || die "credentials file must have mode 600"
[ "$(file_mode "$CRED_DIR")" = "700" ]         || die "credentials directory must have mode 700"
NEWPW="$(awk -F= '$1=="POSTGRES_BOOTSTRAP_PASSWORD"{print substr($0, index($0,"=")+1)}' "$CRED_FILE")"
[[ "$NEWPW" =~ ^[0-9a-f]{64}$ ]] || die "POSTGRES_BOOTSTRAP_PASSWORD is missing or not 64 lowercase hex characters"

# --- do not pull the rug from under running services ------------------------------------------------------------------
others="$(docker exec -i "$CONTAINER" psql -U postgres -d postgres -X -A -t -c \
  "SELECT count(*) FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND backend_type = 'client backend' AND usename = 'postgres' AND client_addr IS NOT NULL")"
if [ "${others//[[:space:]]/}" != "0" ] && [ "${EVOLUTYZ_ROTATE_ALLOW_ACTIVE:-}" != "yes" ]; then
  die "${others//[[:space:]]/} other superuser session(s) are connected from the network; stop backend, worker and Beat first (or set EVOLUTYZ_ROTATE_ALLOW_ACTIVE=yes)"
fi

# --- rotate: password on STDIN; logging off; output discarded ---------------------------------------------------------
printf "SET log_statement = 'none';\nSET log_min_duration_statement = -1;\nSET log_min_error_statement = panic;\nALTER ROLE postgres PASSWORD '%s';\n" "$NEWPW" \
  | docker exec -i "$CONTAINER" psql -U postgres -d postgres -X -q -v ON_ERROR_STOP=1 -v VERBOSITY=terse >/dev/null \
  || die "ALTER ROLE failed (no password value is shown)"
echo "PASS: superuser password rotated in $CONTAINER"

# --- verify over a NON-loopback connection (loopback is trust, which would prove nothing) ------------------------------
net_login() {   # $1 = password to try; returns 0 if the login succeeds
  PGPASSWORD="$1" docker exec -e PGPASSWORD -i "$CONTAINER" sh -c \
    'psql -h "$(hostname -i | cut -d" " -f1)" -U postgres -d postgres -X -A -t -c "select 1"' >/dev/null 2>&1
}
net_login "$NEWPW" && echo "PASS: new password is accepted over the network (scram)" || die "new password was rejected"
if net_login "wrong-$(date +%s)-password"; then die "a wrong password was ACCEPTED over the network"; else echo "PASS: a wrong password is rejected over the network"; fi
if [ -n "${EVOLUTYZ_OLD_POSTGRES_PASSWORD:-}" ]; then
  if net_login "$EVOLUTYZ_OLD_POSTGRES_PASSWORD"; then die "the OLD password is still accepted"; else echo "PASS: the old password is rejected"; fi
fi
ls_stmt="$(docker exec -i "$CONTAINER" psql -U postgres -d postgres -X -A -t -c 'show log_statement')"
[ "${ls_stmt//[[:space:]]/}" = "none" ] && echo "PASS: log_statement is none" || echo "WARN: log_statement is '${ls_stmt//[[:space:]]/}': check the server log for the ALTER ROLE statement"
echo "Next: update the compose credentials file consumers (already done: it is the same file), then run provisioning."
