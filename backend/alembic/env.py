import sys
from logging.config import fileConfig
import os
import re

from sqlalchemy import engine_from_config, text
from sqlalchemy import pool

from alembic import context

# Append current directory so app imports succeed
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from app.core.config import settings
from app.database.base import Base
import app.models  # noqa: F401  (register ORM models on Base.metadata)

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def _migration_url() -> str:
    """Migrations run as the dedicated migration identity, NEVER as the runtime role.

    There is deliberately no fallback to DATABASE_URL (the runtime URL): the runtime role cannot migrate, and a
    superuser URL must not be reachable by accident. alembic.ini holds only a placeholder."""
    url = settings.MIGRATION_DATABASE_URL
    if not url:
        raise RuntimeError(
            "MIGRATION_DATABASE_URL is not set. Migrations run as evolutyz_migrator (SET ROLE evolutyz_owner) and never "
            "as the runtime role evolutyz_app. In Docker Compose use the `migrate` service; see docs/database-roles.md.")
    return url


# Overwrite sqlalchemy.url with the migration identity ('%' must be escaped for ConfigParser interpolation).
config.set_main_option("sqlalchemy.url", _migration_url().replace("%", "%%"))

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def _assume_migration_role(connection) -> None:
    """Refuse to migrate as a superuser, then SET ROLE to the owner role so every object (and default privilege)
    belongs to evolutyz_owner. The identity is verified, not assumed."""
    session_user, is_superuser = connection.execute(text(
        "SELECT session_user, (SELECT rolsuper FROM pg_roles WHERE rolname = session_user)")).one()
    if is_superuser and os.environ.get("MIGRATION_ALLOW_SUPERUSER") != "1":
        raise RuntimeError(
            f"Refusing to run migrations as the superuser {session_user!r}: use the evolutyz_migrator login "
            "(MIGRATION_DATABASE_URL). A superuser migration needs the explicit override MIGRATION_ALLOW_SUPERUSER=1 "
            "and is only meant for tests of the pre-separation (legacy) state.")
    role = settings.MIGRATION_ROLE
    if role:
        if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
            raise RuntimeError("MIGRATION_ROLE is not a plain lowercase role name")
        connection.execute(text(f'SET ROLE "{role}"'))
        current_user = connection.execute(text("SELECT current_user")).scalar()
        if current_user != role:
            raise RuntimeError(f"expected to migrate as {role!r} but current_user is {current_user!r}")
        # Provisioning must have run first. Without this check a legacy database (objects still owned by the old
        # superuser) would fail with an opaque "permission denied for table alembic_version".
        version_owner = connection.execute(text(
            "SELECT pg_get_userbyid(c.relowner) FROM pg_class c "
            "WHERE c.relname = 'alembic_version' AND c.relnamespace = 'public'::regnamespace")).scalar()
        if version_owner is not None and version_owner != role:
            raise RuntimeError(
                f"alembic_version is owned by {version_owner!r}, not {role!r}: the database has not been provisioned. "
                "Run db/provision_roles.sql (docker compose: the db_provision service) before running migrations.")
    connection.commit()      # SET ROLE is session-level once committed; let Alembic start its own transaction


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.
    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        _assume_migration_role(connection)
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
