#!/usr/bin/env bash
# Run `docker compose` for this project with the database credentials supplied through Docker Compose's --env-file.
#
#   scripts/compose.sh up -d
#   scripts/compose.sh ps
#
# Credentials live OUTSIDE the repository (default ~/.config/evolutyz/db.env, directory 700, file 600). The file is
# never sourced or evaluated by the shell: it is only validated here (strict KEY=64-hex format) and handed to Compose
# with --env-file. Values are never printed.
#
# Environment:
#   EVOLUTYZ_DB_ENV_FILE        path of the credentials file (default: $HOME/.config/evolutyz/db.env)
#   EVOLUTYZ_SKIP_ROOT_ENV=1    do not also pass the repository's .env (non-secret settings) to Compose
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CRED_FILE="${EVOLUTYZ_DB_ENV_FILE:-$HOME/.config/evolutyz/db.env}"
CRED_DIR="$(dirname "$CRED_FILE")"

die() { echo "compose.sh: $*" >&2; exit 1; }
file_mode()  { stat -f '%Lp' "$1" 2>/dev/null || stat -c '%a' "$1"; }
file_owner() { stat -f '%u'  "$1" 2>/dev/null || stat -c '%u' "$1"; }

[ -e "$CRED_FILE" ]               || die "credentials file not found: $CRED_FILE (see docs/database-roles.md)"
[ ! -L "$CRED_FILE" ]             || die "the credentials file must not be a symbolic link"
[ -f "$CRED_FILE" ]               || die "the credentials path is not a regular file"
[ "$(file_mode "$CRED_FILE")" = "600" ] || die "the credentials file must have mode 600"
[ "$(file_mode "$CRED_DIR")"  = "700" ] || die "the credentials directory must have mode 700"
[ "$(file_owner "$CRED_FILE")" = "$(id -u)" ] || die "the credentials file must be owned by the current user"

# Strict content check (does not print values): blank lines, comments, or one of the three expected names = 64 hex.
if grep -qvE '^$|^#|^(POSTGRES_BOOTSTRAP_PASSWORD|EVOLUTYZ_MIGRATOR_PASSWORD|EVOLUTYZ_APP_PASSWORD)=[0-9a-f]{64}$' "$CRED_FILE"; then
  die "the credentials file contains a line that is not NAME=<64 lowercase hex> for an expected name"
fi
for name in POSTGRES_BOOTSTRAP_PASSWORD EVOLUTYZ_MIGRATOR_PASSWORD EVOLUTYZ_APP_PASSWORD; do
  grep -qE "^${name}=[0-9a-f]{64}$" "$CRED_FILE" || die "the credentials file is missing $name"
done

# `docker compose config` prints the fully interpolated project, i.e. every credential. Only allow forms that do not.
if [ "$#" -gt 0 ]; then
  seen_config=0; safe=0
  for arg in "$@"; do
    case "$arg" in
      config) seen_config=1 ;;
      -q|--quiet|--no-interpolate|--services|--volumes|--profiles|--images|--hash=*) safe=1 ;;
    esac
  done
  if [ "$seen_config" = 1 ] && [ "$safe" = 0 ]; then
    die "'config' would print credentials; use 'config -q' (validate) or 'config --no-interpolate'"
  fi
fi

args=(--project-directory "$ROOT")
if [ "${EVOLUTYZ_SKIP_ROOT_ENV:-0}" != "1" ] && [ -f "$ROOT/.env" ]; then
  args+=(--env-file "$ROOT/.env")
fi
args+=(--env-file "$CRED_FILE")      # later --env-file wins; the credentials file is passed to Compose, not sourced

exec docker compose "${args[@]}" "$@"
