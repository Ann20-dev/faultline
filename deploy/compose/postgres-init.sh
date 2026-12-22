#!/bin/sh
# Runs once, on first start of an empty Postgres volume.
# One server, two databases, one user per service (least privilege, even locally):
#   payments    owns db "payments"
#   ledger      owns db "ledger"
#   reconciler  can only READ both (it audits; it must never be able to "fix" data)
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" <<SQL
CREATE ROLE payments   LOGIN PASSWORD '${PAYMENTS_DB_PASSWORD}';
CREATE ROLE ledger     LOGIN PASSWORD '${LEDGER_DB_PASSWORD}';
CREATE ROLE reconciler LOGIN PASSWORD '${RECONCILER_DB_PASSWORD}';
CREATE DATABASE payments OWNER payments;
CREATE DATABASE ledger   OWNER ledger;
REVOKE ALL ON DATABASE payments FROM PUBLIC;
REVOKE ALL ON DATABASE ledger   FROM PUBLIC;
GRANT CONNECT ON DATABASE payments, ledger TO reconciler;
SQL

# Tables don't exist yet (each service creates its own on startup), so grant
# SELECT on every table those owners create in the future.
for db in payments ledger; do
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$db" <<SQL
ALTER DEFAULT PRIVILEGES FOR ROLE ${db} IN SCHEMA public GRANT SELECT ON TABLES TO reconciler;
SQL
done
