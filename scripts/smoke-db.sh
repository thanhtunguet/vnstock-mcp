#!/usr/bin/env bash
# Smoke-test image DB: khởi động, bật extension, tạo chỉ mục BM25 và chạy truy vấn thật.
# Dùng: scripts/smoke-db.sh <image> [platform]   ví dụ: scripts/smoke-db.sh vnstock-mcp-db:local linux/arm64
set -euo pipefail

IMAGE="${1:?cần tên image}"
PLATFORM_ARGS=()
[[ -n "${2:-}" ]] && PLATFORM_ARGS=(--platform "$2")
NAME="vnstock-smoke-$$"

cleanup() { docker stop "$NAME" >/dev/null 2>&1 || true; }
trap cleanup EXIT

docker run -d --rm --name "$NAME" ${PLATFORM_ARGS[@]+"${PLATFORM_ARGS[@]}"} \
  -e POSTGRES_USER=smoke -e POSTGRES_PASSWORD=smoke -e POSTGRES_DB=smoke \
  -e APP_DB_USER=smoke_app -e APP_DB_PASSWORD=smoke_app \
  "$IMAGE" >/dev/null

READY=false
for _ in $(seq 1 90); do
  if docker exec "$NAME" test -f /tmp/vnstock-db-init-ready \
    && docker exec "$NAME" pg_isready -q -h 127.0.0.1 -p 5432 -U smoke -d smoke \
    && docker exec "$NAME" psql -h 127.0.0.1 -v ON_ERROR_STOP=1 -tAc 'SELECT 1' -U smoke -d smoke | grep -qx 1; then
    READY=true
    break
  fi
  sleep 2
done

if [[ "$READY" != true ]]; then
  echo "DB không sẵn sàng sau 180 giây" >&2
  docker logs "$NAME" >&2 || true
  exit 1
fi

docker exec "$NAME" pg_isready -h 127.0.0.1 -p 5432 -U smoke -d smoke

docker exec -i "$NAME" psql -h 127.0.0.1 -v ON_ERROR_STOP=1 -U smoke -d smoke <<'SQL'
SHOW server_version;
SHOW shared_preload_libraries;
SELECT current_setting('server_version_num')::int / 10000 AS major;
CREATE EXTENSION pg_textsearch;
CREATE EXTENSION pg_trgm;
SELECT extname, extversion FROM pg_extension WHERE extname IN ('pg_textsearch', 'pg_trgm') ORDER BY 1;
CREATE TABLE t (id int PRIMARY KEY, body text);
INSERT INTO t VALUES (1, 'ngan hang ngoai thuong viet nam'), (2, 'cong ty co phan fpt'), (3, 'ngan hang a chau');
CREATE INDEX t_bm25 ON t USING bm25 (body) WITH (text_config = 'simple');
CREATE INDEX t_trgm ON t USING gin (body gin_trgm_ops);
SELECT id, body <@> to_bm25query('ngoai thuong', 't_bm25') AS score FROM t ORDER BY score LIMIT 3;
SELECT id FROM t WHERE 'ngan hag' <% body;
DO $$
BEGIN
  IF (SELECT id FROM t ORDER BY body <@> to_bm25query('ngoai thuong', 't_bm25') LIMIT 1) <> 1 THEN
    RAISE EXCEPTION 'BM25 xếp sai kết quả đầu';
  END IF;
END $$;
SQL
echo "OK: smoke-test DB đạt trên ${2:-nền tảng mặc định}"
