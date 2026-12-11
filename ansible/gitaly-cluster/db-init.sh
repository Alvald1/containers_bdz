#!/bin/bash
set -euo pipefail
export PGHOST=bdz_postgres PGPORT=5432 PGUSER=postgres PGDATABASE=postgres PGCONNECT_TIMEOUT=5
umask 077
PGPASSFILE=$(mktemp /dev/shm/praefect-pgpass.XXXXXX)
export PGPASSFILE
trap 'rm -f -- "$PGPASSFILE"' EXIT
printf '%s:%s:%s:%s:%s\n' "$PGHOST" "$PGPORT" postgres postgres "$(cat /run/secrets/pg_admin)" \
    "$PGHOST" "$PGPORT" praefect_production praefect "$(cat /run/secrets/praefect_db_password)" > "$PGPASSFILE"
psql -X -q -v ON_ERROR_STOP=1 <<'SQL'
SET log_statement TO none;
SET log_min_duration_statement TO -1;
SET log_min_error_statement TO panic;
SET password_encryption TO 'scram-sha-256';
\set pass `cat /run/secrets/praefect_db_password`
SELECT format('CREATE ROLE praefect LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD %L', :'pass')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='praefect')
\gexec
SELECT 'CREATE DATABASE praefect_production OWNER praefect'
 WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='praefect_production')
\gexec
DO $guard$
BEGIN
 IF NOT EXISTS (SELECT FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba
   WHERE d.datname='praefect_production' AND r.rolname='praefect' AND r.rolcanlogin
    AND NOT (r.rolsuper OR r.rolcreaterole OR r.rolreplication OR r.rolcreatedb)) THEN
     RAISE EXCEPTION 'Unexpected Praefect role or database ownership';
 END IF;
END
$guard$;
REVOKE ALL ON DATABASE praefect_production FROM PUBLIC;
SQL
export PGUSER=praefect PGDATABASE=praefect_production
psql -XAt -v ON_ERROR_STOP=1 -c 'SELECT current_user,current_database()'
