#!/usr/bin/env bash
# Tạo role ứng dụng chỉ có quyền đọc/ghi dữ liệu. Role migration là POSTGRES_USER (tạo extension, bảng).
set -euo pipefail

: "${APP_DB_USER:?cần APP_DB_USER}"
: "${APP_DB_PASSWORD:?cần APP_DB_PASSWORD}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v app_user="$APP_DB_USER" -v app_password="$APP_DB_PASSWORD" -v db_name="$POSTGRES_DB" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE', :'app_user', :'app_password')
\gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'db_name', :'app_user')
\gexec
SQL

touch /tmp/vnstock-db-init-ready
