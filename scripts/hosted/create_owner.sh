#!/usr/bin/env bash
# Create the FIRST workspace owner of the hosted site: prints a one-time link in YOUR terminal. Run once, from your computer.
#   bash scripts/hosted/create_owner.sh                 (https://evolutyz-nexus.onrender.com; override with SITE_URL=...)
#   bash scripts/hosted/create_owner.sh --check         (loads the configuration and counts accounts; creates nothing)
# Uses only the restricted evolutyz_app credentials from ~/.config/evolutyz/hosted.env, with the hosted safeguards on (verified TLS).
# It runs from an empty directory with a clean environment, so a local .env file can never redirect it to another database.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
# shellcheck disable=SC1091
source "$HOME/.config/evolutyz/hosted.env"
SITE="${SITE_URL:-https://evolutyz-nexus.onrender.com}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"
run() {
  env -i PATH="$PATH" HOME="$HOME" PYTHONPATH="$ROOT/backend" PYTHONDONTWRITEBYTECODE=1 \
    DEPLOYMENT_MODE=hosted ENVIRONMENT=production EARLY_ACCESS_MODE=true EVALUATION_ONLY=true QUOTAS_ENABLED=true \
    EVALUATION_SCOPE=product:eval-early-access SESSION_COOKIE_SECURE=true SESSION_SECRET="$(openssl rand -hex 32)" \
    KNOWLEDGE_STORAGE_BACKEND=s3 S3_ENDPOINT_URL="${S3_ENDPOINT_URL:?}" S3_BUCKET="${S3_BUCKET:?}" S3_ACCESS_KEY="${S3_ACCESS_KEY:?}" \
    S3_SECRET_KEY="${S3_SECRET_KEY:?}" S3_REGION="${S3_REGION:?}" DATABASE_URL="${HOSTED_DATABASE_URL:?}" PUBLIC_BASE_URL="$SITE" \
    "$ROOT/backend/.venv/bin/python" "$@"
}
if [[ "${1:-}" == "--check" ]]; then
  run -c 'from sqlalchemy import text; from app.database.session import SyncSessionLocal as S; import app.auth.bootstrap
with S() as s: print("configuration ok; accounts:", s.execute(text("select count(*) from users")).scalar(), "| open links:", s.execute(text("select count(*) from auth_tokens")).scalar())' 2>&1 | grep -vE '^[0-9-]+ .*(DEBUG|INFO)' | tail -3
  exit
fi
read -r -p "Your work e-mail: " EMAIL
read -r -p "Your full name: " NAME
run -m app.auth.bootstrap --invite --email "$EMAIL" --name "$NAME"
