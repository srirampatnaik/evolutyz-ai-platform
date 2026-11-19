"""Test-harness database identities for the three-role model (evolutyz_owner / evolutyz_migrator / evolutyz_app).

The suite runs with the application ACTUALLY connected as ``evolutyz_app``. The other identities exist only for what
the runtime role must never do:

  * admin    (PostgreSQL superuser): create ``<db>_test``, install the extension, run db/provision_roles.sql,
             set the role passwords. Nothing else.
  * migrator (evolutyz_migrator + SET ROLE evolutyz_owner): Alembic, privileged test cleanup (TRUNCATE) and the
             tests that need to prove DB-level behaviour (the append-only trigger, migration round trips).
  * app      (evolutyz_app): the application under test.

Credentials come from the external credentials file (default ~/.config/evolutyz/db.env, directory 700, file 600,
override with EVOLUTYZ_DB_ENV_FILE), parsed strictly. They are never read from the repository, never printed, and no
error message or ``repr`` in this module contains a value. Host and database come from DATABASE_URL (host and
database name only; the user and password in it are ignored).
"""
from __future__ import annotations

import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Optional

import psycopg2
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, URL, make_url
from sqlalchemy.pool import NullPool

from app.database.privileges import APP_ROLE, MIGRATOR_ROLE, OWNER_ROLE

REPO_ROOT = Path(__file__).resolve().parents[2]
PROVISION_SQL = REPO_ROOT / "db" / "provision_roles.sql"
CRED_NAMES = ("POSTGRES_BOOTSTRAP_PASSWORD", "EVOLUTYZ_MIGRATOR_PASSWORD", "EVOLUTYZ_APP_PASSWORD")
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_DB_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def credentials_path() -> Path:
    return Path(os.environ.get("EVOLUTYZ_DB_ENV_FILE", str(Path.home() / ".config" / "evolutyz" / "db.env"))).expanduser()


def load_credentials() -> Dict[str, str]:
    """Strictly parse the credentials file. Raises RuntimeError WITHOUT ever including a value in the message."""
    path = credentials_path()
    if not path.exists():
        raise RuntimeError(f"credentials file not found: {path} (see docs/database-roles.md)")
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("the credentials file must be a regular file, not a symlink")
    if stat.S_IMODE(path.stat().st_mode) != 0o600:
        raise RuntimeError("the credentials file must have mode 600")
    if stat.S_IMODE(path.parent.stat().st_mode) != 0o700:
        raise RuntimeError("the credentials directory must have mode 700")
    if path.stat().st_uid != os.getuid():
        raise RuntimeError("the credentials file must be owned by the current user")
    creds: Dict[str, str] = {}
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip() or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Z_]+)=([0-9a-f]{64})", line)
        if not match or match.group(1) not in CRED_NAMES:
            raise RuntimeError(f"credentials file line {number} is not NAME=<64 lowercase hex> for an expected name")
        creds[match.group(1)] = match.group(2)
    missing = [n for n in CRED_NAMES if n not in creds]
    if missing:
        raise RuntimeError(f"credentials file is missing: {', '.join(missing)}")
    if len(set(creds.values())) != len(creds):
        raise RuntimeError("the three credentials must be independent (distinct) values")
    return creds


class Identities:
    """Where the tests connect and as whom. ``repr`` never contains a credential."""

    def __init__(self, base_uri: str):
        base = make_url(base_uri)
        host = base.host or "localhost"
        if host not in _LOCAL_HOSTS and os.environ.get("EVOLUTYZ_TEST_ALLOW_REMOTE") != "1":
            raise RuntimeError(f"refusing to run the suite against non-local host {host!r}")
        if not base.database or not _DB_NAME.fullmatch(base.database):
            raise RuntimeError("DATABASE_URL must name a plain lowercase database")
        self.host, self.port, self.base_db = host, base.port or 5432, base.database
        self.test_db = f"{self.base_db}_test"
        self._creds = load_credentials()
        self.admin_user = os.environ.get("POSTGRES_BOOTSTRAP_USER", "postgres")

    def __repr__(self) -> str:
        return f"Identities(host={self.host!r}, port={self.port!r}, test_db={self.test_db!r})"

    # -- SQLAlchemy URLs (render_as_string(hide_password=False) only where a setting needs the real value) -------------
    def _url(self, user: str, key: str, database: str) -> URL:
        return URL.create("postgresql+psycopg2", username=user, password=self._creds[key], host=self.host,
                          port=self.port, database=database)

    def admin_url(self, database: str = "postgres") -> URL:
        return self._url(self.admin_user, "POSTGRES_BOOTSTRAP_PASSWORD", database)

    def migrator_url(self, database: Optional[str] = None) -> URL:
        return self._url(MIGRATOR_ROLE, "EVOLUTYZ_MIGRATOR_PASSWORD", database or self.test_db)

    def app_url(self, database: Optional[str] = None) -> URL:
        return self._url(APP_ROLE, "EVOLUTYZ_APP_PASSWORD", database or self.test_db)

    def password(self, key: str) -> str:
        return self._creds[key]

    # -- raw psycopg2 connections (autocommit; used for privilege probes that must not abort a transaction) -------------
    def connect(self, url: URL, autocommit: bool = True):
        conn = psycopg2.connect(host=url.host, port=url.port, user=url.username, password=url.password,
                                dbname=url.database)
        conn.autocommit = autocommit
        return conn


@contextmanager
def connection(url: URL):
    """An autocommit psycopg2 connection that is CLOSED on exit. (psycopg2's own ``with connection:`` opens a
    transaction even in autocommit mode, so one denied statement would poison the rest of the block.)"""
    conn = identities().connect(url)
    try:
        yield conn
    finally:
        conn.close()


_IDS: Optional[Identities] = None
_SHARED_OWNER_ENGINE: Optional[Engine] = None


def configure(base_uri: str) -> Identities:
    global _IDS
    _IDS = Identities(base_uri)
    return _IDS


def identities() -> Identities:
    if _IDS is None:
        raise RuntimeError("db_roles.configure() has not been called (tests/conftest.py does this)")
    return _IDS


def _scrub(error: psycopg2.Error) -> str:
    return f"{error.pgcode}: {str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__}"


def ensure_database(dbname: str) -> bool:
    """Create ``dbname`` as the admin if it does not exist. Returns True if it was created."""
    if not _DB_NAME.fullmatch(dbname):
        raise RuntimeError("unsafe database name")
    ids = identities()
    conn = ids.connect(ids.admin_url("postgres"))
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,))
        if cur.fetchone():
            return False
        cur.execute(f'CREATE DATABASE "{dbname}"')
        return True
    finally:
        conn.close()


def drop_database(dbname: str) -> None:
    if not _DB_NAME.fullmatch(dbname):
        raise RuntimeError("unsafe database name")
    ids = identities()
    conn = ids.connect(ids.admin_url("postgres"))
    try:
        cur = conn.cursor()
        cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                    (dbname,))
        cur.execute(f'DROP DATABASE IF EXISTS "{dbname}"')
    finally:
        conn.close()


def provision_database(dbname: str) -> None:
    """Run db/provision_roles.sql (the same file the compose ``db_provision`` service runs) and set the role passwords."""
    ids = identities()
    sql = PROVISION_SQL.read_text()
    conn = ids.connect(ids.admin_url(dbname))
    try:
        cur = conn.cursor()
        cur.execute("SET log_statement = 'none'")
        cur.execute("SET log_min_error_statement = panic")
        cur.execute(sql)                                   # no parameters: '%' in the script is not interpreted
        cur.execute(f"ALTER ROLE {MIGRATOR_ROLE} PASSWORD %s", (ids.password("EVOLUTYZ_MIGRATOR_PASSWORD"),))
        cur.execute(f"ALTER ROLE {APP_ROLE} PASSWORD %s", (ids.password("EVOLUTYZ_APP_PASSWORD"),))
    except psycopg2.Error as error:
        raise RuntimeError(f"provisioning {dbname} failed: {_scrub(error)}") from None
    finally:
        conn.close()


def new_owner_engine(database: Optional[str] = None, *, pooled: bool = False) -> Engine:
    """A SQLAlchemy engine that logs in as the migrator and assumes ``evolutyz_owner`` on every connection.

    For privileged setup and for tests that prove database-level behaviour (the append-only trigger, migration round
    trips). The application under test never uses it."""
    ids = identities()
    kwargs = {} if pooled else {"poolclass": NullPool}
    if pooled:
        kwargs.update(pool_size=2, max_overflow=2, pool_pre_ping=True)
    engine = create_engine(ids.migrator_url(database), **kwargs)

    @event.listens_for(engine, "connect")
    def _assume_owner(dbapi_connection, _record):          # noqa: ANN001
        cursor = dbapi_connection.cursor()
        cursor.execute(f'SET ROLE "{OWNER_ROLE}"')
        cursor.close()
        dbapi_connection.commit()                          # SET ROLE must survive the pool's rollback-on-return

    return engine


def shared_owner_engine() -> Engine:
    global _SHARED_OWNER_ENGINE
    if _SHARED_OWNER_ENGINE is None:
        _SHARED_OWNER_ENGINE = new_owner_engine(pooled=True)
    return _SHARED_OWNER_ENGINE
