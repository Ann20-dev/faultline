#!/bin/sh
# Runs once, on first start of an empty Postgres volume.
# One server, two databases, two users: each service can only touch its own
# data (least privilege, even locally).
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" <<SQL
CREATE ROLE payments LOGIN PASSWORD '${PAYMENTS_DB_PASSWORD}';
CREATE ROLE ledger   LOGIN PASSWORD '${LEDGER_DB_PASSWORD}';
CREATE DATABASE payments OWNER payments;
CREATE DATABASE ledger   OWNER ledger;
REVOKE ALL ON DATABASE payments FROM PUBLIC;
REVOKE ALL ON DATABASE ledger   FROM PUBLIC;
SQL
