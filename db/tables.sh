#!/bin/sh
# Creates or updates the tables and sets the passwords of the two limited logins.
set -e
psql -v ON_ERROR_STOP=1 -q -f /db/schema.sql
psql -v ON_ERROR_STOP=1 -q <<'SQL'
\getenv connector CONNECTOR_PASSWORD
\getenv erp ERP_PASSWORD
alter role connector password :'connector';
alter role erp_reader password :'erp';
SQL
echo "Tables are ready."
