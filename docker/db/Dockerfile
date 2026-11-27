# syntax=docker/dockerfile:1
# PostgreSQL 18 + pg_textsearch (BM25) từ binary phát hành chính thức; pg_trgm có sẵn trong contrib.
FROM postgres:18-bookworm

ARG TARGETARCH
ARG PG_TEXTSEARCH_VERSION=1.6.0
ARG PG_TEXTSEARCH_SHA256_AMD64=1ec88f4a57a343d2a849f5c10000590517609df840b470501598b456991e1c42
ARG PG_TEXTSEARCH_SHA256_ARM64=8bf3f10044b7b06193b98bb710abdabc1a4a7a7b7633a8e884792c39a72d2b60

RUN set -eux; \
    case "${TARGETARCH}" in \
      amd64) sha256="${PG_TEXTSEARCH_SHA256_AMD64}" ;; \
      arm64) sha256="${PG_TEXTSEARCH_SHA256_ARM64}" ;; \
      *) echo "Kiến trúc không hỗ trợ: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl unzip; \
    curl -fsSL -o /tmp/pg_textsearch.zip \
      "https://github.com/timescale/pg_textsearch/releases/download/v${PG_TEXTSEARCH_VERSION}/pg-textsearch-v${PG_TEXTSEARCH_VERSION}-pg18-${TARGETARCH}.zip"; \
    echo "${sha256}  /tmp/pg_textsearch.zip" | sha256sum -c -; \
    mkdir /tmp/pg_textsearch; \
    unzip -q /tmp/pg_textsearch.zip -d /tmp/pg_textsearch; \
    apt-get install -y --no-install-recommends /tmp/pg_textsearch/*.deb; \
    apt-get purge -y --auto-remove curl unzip; \
    rm -rf /var/lib/apt/lists/* /tmp/pg_textsearch /tmp/pg_textsearch.zip

COPY initdb.d/ /docker-entrypoint-initdb.d/

# pg_textsearch phải nằm trong shared_preload_libraries trước khi DB khởi động.
CMD ["postgres", "-c", "shared_preload_libraries=pg_textsearch"]
