-- Evolutyz database role provisioning. Idempotent. Run as a PostgreSQL SUPERUSER, once per database, BEFORE Alembic.
--
--   evolutyz_owner     NOLOGIN   owns every application object (tables, sequences, functions, types)
--   evolutyz_migrator  LOGIN     runs Alembic; may SET ROLE evolutyz_owner but does NOT inherit it
--   evolutyz_app       LOGIN     runtime role (backend, worker, Beat); privileges are granted by migration 0010
--                                and recorded in backend/app/database/privileges.py
--
-- This file contains NO passwords. Passwords are set by db/set_role_passwords.sql (psql) or by the test harness.
-- It is plain SQL (no psql meta-commands) so psql and psycopg2 can both execute it.
--
-- It deliberately does NOT use REASSIGN OWNED: that would also move the members of the superuser-installed
-- ``vector`` extension. Ownership is transferred object by object, skipping extension members, and it does NOT touch
-- table privileges (re-running it must never strip grants that migration 0010 made).

DO $guard$
BEGIN
    IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        RAISE EXCEPTION 'provision_roles.sql must be run by a PostgreSQL superuser (current user: %)', current_user;
    END IF;
END
$guard$;

-- pgvector is not a "trusted" extension: only a superuser may create it. The extension and its members stay
-- owned by the superuser and are usable by every role through the default PUBLIC privileges.
CREATE EXTENSION IF NOT EXISTS vector;

DO $provision$
DECLARE
    db text := current_database();
    r  record;
BEGIN
    -- ---- roles (cluster-wide) ----------------------------------------------------------------------------------
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'evolutyz_owner') THEN
        CREATE ROLE evolutyz_owner NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'evolutyz_migrator') THEN
        CREATE ROLE evolutyz_migrator LOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'evolutyz_app') THEN
        CREATE ROLE evolutyz_app LOGIN;
    END IF;
    ALTER ROLE evolutyz_owner    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    ALTER ROLE evolutyz_migrator LOGIN   NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    ALTER ROLE evolutyz_app      LOGIN   NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    ALTER ROLE evolutyz_app SET search_path = public;

    -- ---- memberships: the migrator can SET ROLE to the owner (no inheritance); the app role has none ------------
    FOR r IN SELECT m.rolname AS member, g.rolname AS grp FROM pg_auth_members am
             JOIN pg_roles g ON g.oid = am.roleid JOIN pg_roles m ON m.oid = am.member
             WHERE (m.rolname IN ('evolutyz_owner', 'evolutyz_migrator', 'evolutyz_app')
                    OR g.rolname IN ('evolutyz_owner', 'evolutyz_migrator', 'evolutyz_app'))
               AND NOT (m.rolname = 'evolutyz_migrator' AND g.rolname = 'evolutyz_owner')
    LOOP
        EXECUTE format('REVOKE %I FROM %I', r.grp, r.member);
    END LOOP;
    IF EXISTS (SELECT 1 FROM pg_auth_members
               WHERE roleid = 'evolutyz_owner'::regrole AND member = 'evolutyz_migrator'::regrole) THEN
        REVOKE evolutyz_owner FROM evolutyz_migrator;      -- re-granted below so the options are always exactly right
    END IF;
    GRANT evolutyz_owner TO evolutyz_migrator WITH INHERIT FALSE, SET TRUE;

    -- ---- database and schema ----------------------------------------------------------------------------------
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', db);
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM evolutyz_app', db);
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO evolutyz_app, evolutyz_migrator', db);
    REVOKE ALL ON SCHEMA public FROM PUBLIC;
    REVOKE ALL ON SCHEMA public FROM evolutyz_app;
    GRANT USAGE ON SCHEMA public TO evolutyz_app;
    GRANT USAGE, CREATE ON SCHEMA public TO evolutyz_owner;

    -- ---- ownership: explicit, object by object, never extension members ---------------------------------------
    FOR r IN SELECT quote_ident(n.nspname) || '.' || quote_ident(c.relname) AS rel
             FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relowner <> 'evolutyz_owner'::regrole
               AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                               AND d.objid = c.oid AND d.deptype = 'e')
             ORDER BY c.relname
    LOOP
        EXECUTE format('ALTER TABLE %s OWNER TO evolutyz_owner', r.rel);
    END LOOP;
    -- sequences owned by a table column moved with their table above; this handles any standalone ones
    FOR r IN SELECT quote_ident(n.nspname) || '.' || quote_ident(c.relname) AS rel
             FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND c.relkind = 'S' AND c.relowner <> 'evolutyz_owner'::regrole
               AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                               AND d.objid = c.oid AND d.deptype = 'e')
             ORDER BY c.relname
    LOOP
        EXECUTE format('ALTER SEQUENCE %s OWNER TO evolutyz_owner', r.rel);
    END LOOP;
    FOR r IN SELECT p.oid::regprocedure::text AS fn
             FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = 'public' AND p.proowner <> 'evolutyz_owner'::regrole
               AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass
                               AND d.objid = p.oid AND d.deptype = 'e')
             ORDER BY 1
    LOOP
        EXECUTE format('ALTER FUNCTION %s OWNER TO evolutyz_owner', r.fn);
    END LOOP;
    FOR r IN SELECT quote_ident(n.nspname) || '.' || quote_ident(t.typname) AS ty
             FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
             WHERE n.nspname = 'public' AND t.typtype IN ('e', 'd') AND t.typowner <> 'evolutyz_owner'::regrole
               AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_type'::regclass
                               AND d.objid = t.oid AND d.deptype = 'e')
             ORDER BY 1
    LOOP
        EXECUTE format('ALTER TYPE %s OWNER TO evolutyz_owner', r.ty);
    END LOOP;

    -- ---- default privileges: RESTRICTIVE model -----------------------------------------------------------------
    -- Objects created later by evolutyz_owner (i.e. by Alembic) give the runtime role SELECT + INSERT on tables and
    -- USAGE on sequences, and nothing else. UPDATE / DELETE are granted explicitly, per table, by the migration that
    -- needs them (and recorded in backend/app/database/privileges.py). Audit tables stay SELECT + INSERT only.
    ALTER DEFAULT PRIVILEGES FOR ROLE evolutyz_owner IN SCHEMA public REVOKE ALL ON TABLES FROM evolutyz_app;
    ALTER DEFAULT PRIVILEGES FOR ROLE evolutyz_owner IN SCHEMA public REVOKE ALL ON SEQUENCES FROM evolutyz_app;
    ALTER DEFAULT PRIVILEGES FOR ROLE evolutyz_owner IN SCHEMA public GRANT SELECT, INSERT ON TABLES TO evolutyz_app;
    ALTER DEFAULT PRIVILEGES FOR ROLE evolutyz_owner IN SCHEMA public GRANT USAGE ON SEQUENCES TO evolutyz_app;

    -- ---- postcondition: every application object is owned by the owner role ------------------------------------
    IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'S') AND c.relowner <> 'evolutyz_owner'::regrole
                 AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                                 AND d.objid = c.oid AND d.deptype = 'e')) THEN
        RAISE EXCEPTION 'provisioning incomplete: some tables or sequences in schema public are not owned by evolutyz_owner';
    END IF;
END
$provision$;
