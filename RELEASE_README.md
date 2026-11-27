# VNStock MCP release package

Package này chứa wheel Python và các file cần thiết để chạy VNStock MCP ngoài Docker trên Linux.

## Yêu cầu

- Python 3.10
- PostgreSQL 18 có tiện ích `pg_textsearch` và `pg_trgm`
- Quyền truy cập `vnstock`/`vnstock-oapi`

## Cài đặt

```bash
python3.10 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install vnstock-mcp-*.whl
cp .env.example .env
chmod +x scripts/release-*.sh
```

Điền `SSI_API_KEY`, `SSI_API_SECRET`, `DATABASE_URL`, `MIGRATION_DATABASE_URL`, `CHARTS_DIR` và `PUBLIC_BASE_URL` vào `.env`.

## Chạy từng command

```bash
./scripts/migrate.sh
./scripts/sync-symbols.sh
./scripts/serve.sh
```

Các script gọi wheel đã cài trong `.venv` và chạy tương ứng `migrate`, `sync-symbols`, `serve`.

## Linux systemd

Sau khi giải nén và cài vào `/opt/vnstock-mcp`, đặt file service:

```bash
sudo cp deploy/vnstock-mcp.service /etc/systemd/system/vnstock-mcp.service
sudo systemctl daemon-reload
sudo systemctl enable --now vnstock-mcp
```

Service mặc định gọi migrate trước khi khởi động serve. Chỉ dùng nếu thư mục, user và `.venv` đã đúng với cấu hình trong file service.
