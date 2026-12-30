#!/usr/bin/env bash
# 由 postgres 官方 entrypoint 首次初始化执行；口令来自环境变量不落盘仓库。
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-SQL
  CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD '${PG_REPL_PASSWORD}';
SQL
echo "host replication replicator 0.0.0.0/0 scram-sha-256" >> "${PGDATA:-/var/lib/postgresql/data}/pg_hba.conf"
