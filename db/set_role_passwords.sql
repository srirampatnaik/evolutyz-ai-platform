-- Sets the login passwords of evolutyz_migrator and evolutyz_app from the process environment (psql 16 \getenv).
-- Run as a superuser AFTER db/provision_roles.sql:
--     psql -v ON_ERROR_STOP=1 -q -f db/set_role_passwords.sql
--
-- Credential hygiene: the values come from environment variables, never from a file in the repo or the command
-- line; statement and error-statement logging is switched off for this session; VERBOSITY is terse so an error never
-- echoes the statement text; nothing is printed.
\set ON_ERROR_STOP on
\set VERBOSITY terse
\set ECHO none
SET log_statement = 'none';
SET log_min_duration_statement = -1;
SET log_min_error_statement = panic;

\getenv migrator_pw EVOLUTYZ_MIGRATOR_PASSWORD
\getenv app_pw EVOLUTYZ_APP_PASSWORD

-- Fail (without printing the value) unless both are present, 64 lowercase hex characters, and different.
SELECT 1 / CASE WHEN :'migrator_pw' ~ '^[0-9a-f]{64}$' AND :'app_pw' ~ '^[0-9a-f]{64}$'
                     AND :'migrator_pw' <> :'app_pw' THEN 1 ELSE 0 END AS passwords_ok \gset

ALTER ROLE evolutyz_migrator PASSWORD :'migrator_pw';
ALTER ROLE evolutyz_app PASSWORD :'app_pw';
