"""Phase A.1: credential hygiene. Static checks over the repository files that configure database access.

The PostgreSQL superuser password was committed to docker-compose.yml in the past. It is treated as exposed (Git history
is not rewritten); these tests keep it, and any replacement, from reappearing and keep each credential confined to the
services that need it. Failure messages never include a credential value.
"""
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

from tests import db_roles

REPO = Path(__file__).resolve().parents[2]
COMPOSE = REPO / "docker-compose.yml"
RUNTIME_SERVICES = ("backend", "celery_worker", "celery_beat")
SUPERUSER_VARS = ("POSTGRES_BOOTSTRAP_PASSWORD", "POSTGRES_PASSWORD", "PGPASSWORD")
PLACEHOLDER = re.compile(r"^(\$\{.*|\{.*\}|<.*>|password|pass|user|xxx+|changeme|\*+)$", re.IGNORECASE)
CREDENTIAL_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://([^:/\s@\"']+):([^@\s\"']+)@")


@pytest.fixture(scope="module")
def compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text())


def env_of(service: dict) -> dict:
    raw = service.get("environment", [])
    if isinstance(raw, dict):
        return {k: "" if v is None else str(v) for k, v in raw.items()}
    return {item.split("=", 1)[0]: item.split("=", 1)[1] if "=" in item else "" for item in raw}


def tracked_files() -> list:
    """Tracked files plus untracked-but-not-ignored ones, so new files are checked before they are ever committed."""
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=REPO,
                         capture_output=True, check=True).stdout
    return [REPO / p for p in out.decode().split("\0") if p]


# ----------------------------------------------------------------------------------------- repository contents
def test_no_credential_bearing_url_with_a_real_password_is_present_in_configuration_or_code():
    offenders = []
    scan = [f for f in tracked_files() if f.suffix in {".yml", ".yaml", ".ini", ".py", ".sh", ".sql", ".md", ".toml", ".cfg"}
            or f.name in {"Dockerfile"}]
    scan += [REPO / "docker-compose.yml", REPO / "backend" / "alembic.ini"]
    for path in sorted(set(scan)):
        rel = path.relative_to(REPO)
        if rel.parts[:2] == ("backend", "tests"):
            continue                                                # tests use obviously fake fixtures
        for number, line in enumerate(path.read_text(errors="ignore").splitlines(), start=1):
            for match in CREDENTIAL_URL.finditer(line):
                if not PLACEHOLDER.match(match.group(2)):
                    offenders.append(f"{rel}:{number}")
    # backend/app/core/config.py keeps a documented dev fallback built from separate settings (no URL literal)
    assert not offenders, f"credential-bearing URL literals found at: {', '.join(offenders)}"


def test_no_environment_file_is_tracked_by_git():
    bad = [str(f.relative_to(REPO)) for f in tracked_files() if re.search(r"(^|/)\.env($|\.)", str(f.relative_to(REPO)))
           and f.name != ".env.example"]
    assert not bad, f"environment files are tracked: {bad}"


def test_actual_credential_values_do_not_appear_in_any_tracked_file():
    try:
        creds = db_roles.load_credentials()
    except RuntimeError:
        pytest.skip("credentials file not available")
    files = tracked_files()
    for name, value in creds.items():
        for path in files:
            if path.is_file() and value.encode() in path.read_bytes():
                pytest.fail(f"the value of {name} appears in tracked file {path.relative_to(REPO)}")


def test_alembic_ini_holds_only_a_placeholder_url():
    text = (REPO / "backend" / "alembic.ini").read_text()
    url = re.search(r"^sqlalchemy\.url\s*=\s*(.+)$", text, re.MULTILINE).group(1).strip()
    assert url == "driver://user:password@localhost/dbname"


def test_backend_dockerignore_excludes_environment_files():
    lines = {l.strip() for l in (REPO / "backend" / ".dockerignore").read_text().splitlines()}
    assert {".env", ".env.*", "*.env"} <= lines


# ----------------------------------------------------------------------------------------- docker-compose.yml
def test_compose_has_no_literal_or_defaulted_credentials(compose):
    text = COMPOSE.read_text()
    for var in ("POSTGRES_BOOTSTRAP_PASSWORD", "EVOLUTYZ_MIGRATOR_PASSWORD", "EVOLUTYZ_APP_PASSWORD"):
        refs = re.findall(r"\$\{" + var + r"([^}]*)\}", text)
        assert refs, f"{var} is not referenced"
        assert all(r.startswith(":?") for r in refs), f"{var} must use required interpolation (:?), never a default"
    assert "${POSTGRES_PASSWORD" not in text, "the old POSTGRES_PASSWORD interpolation (with a default) is gone"
    assert not re.search(r"postgres(ql)?://postgres:", text), "no URL may log in as the superuser"


def test_postgres_port_is_bound_to_loopback_only(compose):
    ports = compose["services"]["postgres"]["ports"]
    assert ports and all(str(p).startswith("127.0.0.1:") for p in ports)


def test_runtime_services_use_only_the_restricted_role_and_get_no_other_credentials(compose):
    for name in RUNTIME_SERVICES:
        env = env_of(compose["services"][name])
        url = env["DATABASE_URL"]
        assert re.match(r"postgresql://evolutyz_app:\$\{EVOLUTYZ_APP_PASSWORD:\?[^}]*\}@postgres:5432/", url), name
        for key, value in env.items():
            assert "MIGRAT" not in key.upper(), f"{name} must not receive migration settings ({key})"
            assert key not in SUPERUSER_VARS and not key.startswith("PG"), f"{name} must not receive {key}"
            assert "EVOLUTYZ_MIGRATOR_PASSWORD" not in value and "POSTGRES_BOOTSTRAP_PASSWORD" not in value, name
        assert "env_file" not in compose["services"][name], f"{name} must not load an env_file"
    assert "alembic" not in str(compose["services"]["backend"]["command"]), "the backend must not run migrations"


def test_each_credential_reaches_only_the_services_that_need_it(compose):
    holders = {"POSTGRES_BOOTSTRAP_PASSWORD": set(), "EVOLUTYZ_MIGRATOR_PASSWORD": set(), "EVOLUTYZ_APP_PASSWORD": set()}
    for name, service in compose["services"].items():
        blob = str(service)
        for var in holders:
            if var in blob:
                holders[var].add(name)
    assert holders["POSTGRES_BOOTSTRAP_PASSWORD"] == {"postgres", "db_provision"}
    assert holders["EVOLUTYZ_MIGRATOR_PASSWORD"] == {"db_provision", "migrate"}
    assert holders["EVOLUTYZ_APP_PASSWORD"] == {"db_provision", *RUNTIME_SERVICES}


def test_startup_order_is_provision_then_migrate_then_the_application(compose):
    services = compose["services"]
    assert services["db_provision"]["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert services["migrate"]["depends_on"]["db_provision"]["condition"] == "service_completed_successfully"
    for name in RUNTIME_SERVICES:
        assert services[name]["depends_on"]["migrate"]["condition"] == "service_completed_successfully", name
    for name in ("db_provision", "migrate"):
        assert services[name]["restart"] == "no"
    env = env_of(services["migrate"])
    assert env["MIGRATION_ROLE"] == "evolutyz_owner"
    assert env["MIGRATION_DATABASE_URL"].startswith("postgresql://evolutyz_migrator:")
    assert "privileges" in str(services["migrate"]["command"]), "the migrate job verifies the privilege manifest"


# ----------------------------------------------------------------------------------------------------- scripts
def test_compose_wrapper_passes_the_credentials_through_env_file_and_never_sources_them():
    script = (REPO / "scripts" / "compose.sh").read_text()
    code = "\n".join(l for l in script.splitlines() if not l.lstrip().startswith("#"))
    assert "--env-file" in code
    assert not re.search(r"(^|[;&|]\s*)(source|\.)\s+\S", code, re.MULTILINE), "must not source the credentials file"
    assert "eval " not in code and "$(<" not in code
    assert stat.S_IMODE((REPO / "scripts" / "compose.sh").stat().st_mode) & 0o111, "must be executable"
    assert "'config' would print credentials" in script, "the credential-printing `config` form is refused"


def test_rotation_script_never_puts_the_password_on_a_command_line_and_guards_the_live_database():
    script = (REPO / "scripts" / "db_rotate_superuser.sh").read_text()
    code = "\n".join(l for l in script.splitlines() if not l.lstrip().startswith("#"))
    assert re.search(r"printf .*ALTER ROLE postgres PASSWORD '%s'.*\|\s*\\?\s*docker exec -i", code, re.DOTALL), "password goes via stdin"
    assert "PGPASSWORD=" in code and "docker exec -e PGPASSWORD" in code, "env var is inherited by name, not passed by value"
    assert "-e PGPASSWORD=" not in code
    assert "EVOLUTYZ_CONFIRM_LIVE_ROTATION" in code and "brandstori" in code
    assert "log_statement = 'none'" in code and "log_min_error_statement = panic" in code


def test_credentials_file_permissions_are_enforced_by_the_harness(tmp_path, monkeypatch):
    d = tmp_path / "creds"
    d.mkdir(mode=0o700)
    f = d / "db.env"
    f.write_text("\n".join(f"{n}={c * 64}" for n, c in zip(db_roles.CRED_NAMES, "abc")) + "\n")
    monkeypatch.setenv("EVOLUTYZ_DB_ENV_FILE", str(f))
    os.chmod(f, 0o644)
    with pytest.raises(RuntimeError, match="mode 600"):
        db_roles.load_credentials()
    os.chmod(f, 0o600)
    os.chmod(d, 0o755)
    with pytest.raises(RuntimeError, match="mode 700"):
        db_roles.load_credentials()
    os.chmod(d, 0o700)
    assert set(db_roles.load_credentials()) == set(db_roles.CRED_NAMES)
    f.write_text(f"POSTGRES_BOOTSTRAP_PASSWORD={'a' * 64}\nEVOLUTYZ_MIGRATOR_PASSWORD={'a' * 64}\nEVOLUTYZ_APP_PASSWORD={'b' * 64}\n")
    with pytest.raises(RuntimeError, match="independent"):
        db_roles.load_credentials()
    f.write_text(f"POSTGRES_BOOTSTRAP_PASSWORD=short\n")
    with pytest.raises(RuntimeError, match="64 lowercase hex"):
        db_roles.load_credentials()
