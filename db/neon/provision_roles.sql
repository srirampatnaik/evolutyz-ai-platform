-- Evolutyz database role provisioning for NEON (and any managed Postgres that has NO true superuser). Idempotent.
-- Run as the project's DEFAULT OWNER role (on Neon: `neon_owner`, a CREATEROLE member of neon_superuser), once per
-- database, BEFORE Alembic. It produces exactly the same role model as db/provision_roles.sql:
--
--   evolutyz_owner     NOLOGIN   owns every application object
--   evolutyz_migrator  LOGIN     runs Alembic from a trusted machine (NEVER from the hosted web service)
--   evolutyz_app       LOGIN     runtime role used by the hosted service; privileges come from migrations + privileges.py
--
-- Differences from the superuser script (everything else is identical, so tests and `python -m app.database.privileges`
-- apply unchanged):
--   * the guard requires CREATEROLE instead of SUPERUSER;
--   * the executing role temporarily becomes a member of evolutyz_owner (it created it, so it holds ADMIN OPTION) because
--     ALTER DEFAULT PRIVILEGES FOR ROLE / ALTER ... OWNER need membership; the membership is removed again at the end;
--   * roles are created with plain SQL, so they do NOT receive neon_superuser (they get only what is granted below);
--   * the vector extension is created by the owner (Neon allows this; it needs no superuser there).
-- This file contains NO passwords (see db/neon/set_role_passwords.sql).

DO $guard$
BEGIN
    IF NOT (SELECT rolcreaterole OR rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        RAISE EXCEPTION 'provision_roles.sql (neon) must be run by a role with CREATEROLE, e.g. neon_owner (current user: %)', current_user;
    END IF;
END
$guard$;

-- On Neon the database owner may create pgvector. The extension and its members stay owned by the platform and are
-- usable by every role through the default PUBLIC privileges.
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
    -- A CREATEROLE role may only change attributes it holds itself, so (unlike the superuser script) the NO* attributes are
    -- NOT re-asserted with ALTER ROLE (that fails with "Only roles with the SUPERUSER attribute may change ..."). A role
    -- created with plain CREATE ROLE has none of them; the check below REFUSES to continue if any ever appears.
    ALTER ROLE evolutyz_owner    NOLOGIN;
    ALTER ROLE evolutyz_migrator LOGIN;
    ALTER ROLE evolutyz_app      LOGIN;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN ('evolutyz_owner', 'evolutyz_migrator', 'evolutyz_app')
               AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)) THEN
        RAISE EXCEPTION 'an evolutyz_* role carries a privileged attribute (superuser / createrole / createdb / replication / bypassrls); drop it and re-run, or fix it as a superuser';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_auth_members am JOIN pg_roles g ON g.oid = am.roleid JOIN pg_roles m ON m.oid = am.member
               WHERE g.rolname = 'neon_superuser' AND m.rolname IN ('evolutyz_owner', 'evolutyz_migrator', 'evolutyz_app')) THEN
        RAISE EXCEPTION 'an evolutyz_* role is a member of neon_superuser (it would bypass row-level security and could manage roles); recreate it with plain SQL';
    END IF;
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
    -- temporary membership for the ownership transfer and ALTER DEFAULT PRIVILEGES below (removed again at the end)
    IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        EXECUTE format('GRANT evolutyz_owner TO %I WITH INHERIT TRUE, SET TRUE', current_user);
    END IF;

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
    IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        EXECUTE format('REVOKE evolutyz_owner FROM %I', current_user);       -- provisioning identity does not keep the owner role
    END IF;
END
$provision$;
