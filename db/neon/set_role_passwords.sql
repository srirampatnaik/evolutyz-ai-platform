-- Sets the login passwords of evolutyz_migrator and evolutyz_app from the process environment (psql 16 \getenv).
-- NEON variant: run as the project's owner role (neon_owner) AFTER db/neon/provision_roles.sql:
--     psql -v ON_ERROR_STOP=1 -q -f db/neon/set_role_passwords.sql
--
-- Credential hygiene: the values come from environment variables, never from a file in the repo or the command
-- line; statement logging cannot be switched off on a managed host (superuser-only); VERBOSITY is terse so an error never
-- echoes the statement text; nothing is printed.
\set ON_ERROR_STOP on
\set VERBOSITY terse
\set ECHO none
-- (log_statement and its siblings are superuser-only settings, so they are NOT set here. The password still never appears on
--  the command line or in a file; VERBOSITY terse keeps it out of error output.)

\getenv migrator_pw EVOLUTYZ_MIGRATOR_PASSWORD
\getenv app_pw EVOLUTYZ_APP_PASSWORD

-- Fail (without printing the value) unless both are present, 64 lowercase hex characters, and different.
SELECT 1 / CASE WHEN :'migrator_pw' ~ '^[0-9a-f]{64}$' AND :'app_pw' ~ '^[0-9a-f]{64}$'
                     AND :'migrator_pw' <> :'app_pw' THEN 1 ELSE 0 END AS passwords_ok \gset

ALTER ROLE evolutyz_migrator PASSWORD :'migrator_pw';
ALTER ROLE evolutyz_app PASSWORD :'app_pw';
