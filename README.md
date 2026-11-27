# VNStock MCP Server

MCP server giúp AI agent tìm mã chứng khoán Việt Nam, lấy giá lịch sử OHLCV và tạo link biểu đồ SVG. Dữ liệu lấy từ SSI FastConnect qua `vnstock==6.0.1` và `vnstock-oapi==0.1.2`. Kế hoạch thiết kế: [docs/plans/vnstock-mcp-server.md](docs/plans/vnstock-mcp-server.md).

## MCP tools

Endpoint `POST /mcp` (Streamable HTTP, stateless, trả JSON).

| Tool                 | Mục đích                                                                                                                                                                                                               |
|----------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `search_symbols`     | Tìm theo mã (khớp chính xác, tiền tố, hoán đổi ký tự như `FTP` → `FPT`) hoặc tên Việt/Anh có dấu hoặc không dấu, chịu lỗi gõ nhẹ. Kết quả có `matched_by` ∈ `exact`, `prefix`, `bm25`, `fuzzy` và `catalog_synced_at`. |
| `get_price_history`  | Nến OHLCV theo `interval` ∈ `1m`, `3m`, `5m`, `15m`, `1H`, `1D`, `1W`, `1M` (mặc định `1D`). Ngày `YYYY-MM-DD` tính cả hai đầu theo giờ Việt Nam; mỗi khung có khoảng ngày tối đa riêng (xem bảng dưới). Kèm metadata nguồn, `price_unit`, `data_as_of`. |
| `render_price_chart` | Biểu đồ nến hoặc đường dạng SVG, cùng bộ `interval` và giới hạn ngày như `get_price_history`; có đường gióng từ giá cao nhất, thấp nhất và giá đóng cửa cuối ra trục giá. Trả URL tuyệt đối, hạn 7 ngày. |

Khoảng ngày tối đa mỗi lần gọi theo khung nến (định nghĩa ở `INTERVAL_SPECS` trong `src/vnstock_mcp/prices.py`, cũng là nguồn của mô tả tool):

| `interval` | `1m` | `3m` | `5m` | `15m` | `1H` | `1D` | `1W` | `1M` |
|------------|------|------|------|-------|------|------|------|------|
| Tối đa (ngày) | 3 | 7 | 14 | 30 | 120 | 730 | 1825 | 3650 |

Giới hạn giữ mỗi lần gọi ở mức ≲ 700 nến để phản hồi gọn. Nến trong ngày có `timestamp`; nến `1D`/`1W`/`1M` có `date` (thứ Hai đầu tuần, mùng 1 đầu tháng). SSI không có `30m`, `4H`; `1W` và `1M` do `vnstock` gộp từ nến ngày.

Lỗi nghiệp vụ trả `is_error=true` kèm `structured_content.error.code`: `UNKNOWN_SYMBOL`, `AMBIGUOUS_SYMBOL` (kèm `details.candidates`), `UNSUPPORTED_INSTRUMENT`, `RANGE_TOO_LARGE`, `INVALID_RANGE`, `INVALID_INPUT`, `NO_PRICE_DATA`, `SSI_UNAVAILABLE`, `CATALOG_UNAVAILABLE`.

Lưu ý khi dùng:

- Danh mục gồm cả trái phiếu, chứng quyền và phái sinh có tên giống tên công ty. Khi tìm cổ phiếu theo tên, truyền `instrument_type="stock"`.
- SSI chỉ phục vụ giá cho `stock`, `etf`, `covered_warrant`, `future`, `index`. Quỹ (`fund`) và trái phiếu (`bond`) trả `UNSUPPORTED_INSTRUMENT`.
- Giá cổ phiếu tính theo nghìn VND, chỉ số và phái sinh tính theo điểm. `adjustment_status` giữ `unknown` vì chưa xác minh cách SSI điều chỉnh giá.

Các endpoint khác: `GET /charts/{chart_id}.svg` (giới hạn 5 request/giây mỗi IP), `GET /healthz`, `GET /readyz` (DB, schema, extension, snapshot hợp lệ và `catalog_synced_at`).

## Triển khai bằng Docker Compose

```bash
cp .env.example .env        # điền SSI_API_KEY, SSI_API_SECRET, hai mật khẩu DB, PUBLIC_BASE_URL
mkdir -p data/postgres data/charts && sudo chown 10001:10001 data/charts
docker compose up -d --build
```

`migrate` chạy Alembic bằng role quản trị, sau đó `app` chạy bằng role ứng dụng chỉ có quyền đọc/ghi. DB không publish cổng ra ngoài. Lúc khởi động app đồng bộ danh mục nếu đã lỡ mốc 06:00 (giờ Việt Nam); sau đó đồng bộ mỗi ngày lúc 06:00. Chạy tay: `docker compose run --rm app sync-symbols`.

Dữ liệu PostgreSQL ở `data/postgres`, biểu đồ ở `data/charts`; hai thư mục tách riêng. Đặt reverse proxy HTTPS phía trước và đặt `PUBLIC_BASE_URL` trùng URL công khai. Nếu có proxy, khai báo `TRUSTED_PROXIES` (JSON, ví dụ `["172.16.0.0/12"]`) để giới hạn tốc độ tính theo IP thật. `MCP_ALLOWED_HOSTS` bật kiểm tra header `Host` cho `/mcp` (để trống là tắt).

### Image và giấy phép Vnstock

`vnstock` có giấy phép riêng nên **image xuất bản trên Docker Hub (`app`) không chứa `vnstock`, `vnstock-oapi`**. Target `runtime` cài chúng từ kho chính thức trên máy triển khai; `docker compose build` đã build target này. Để dùng image đã xuất bản làm nền:

```bash
APP_IMAGE=docker.io/<user>/vnstock-mcp:latest docker compose build
```

Xuất bản image `runtime` đã đóng gói Vnstock cần xác nhận quyền phân phối trước.

### CI

[.github/workflows/docker.yml](.github/workflows/docker.yml): unit test, smoke-test image DB trên `amd64` và `arm64` (amd64 chạy thêm test tích hợp), rồi build `linux/arm64,linux/amd64`. Push `main` cập nhật `latest`; push tag `v*` cập nhật tag tương ứng cho `vnstock-mcp` và `vnstock-mcp-db`; PR chỉ build. Cần secret `DOCKERHUB_USER` và `DOCKERHUB_TOKEN`.

## Phát triển

### Chạy development bằng Python trực tiếp (không dùng Docker cho app)

Chỉ PostgreSQL chạy trong container; app chạy bằng Python trong `./.venv` để sửa code và xem log ngay. Cần Python 3.10 (`mise.toml`).

**1. Cài môi trường** (một lần):

```bash
python3.10 -m venv .venv  # bỏ qua nếu đã có ./.venv
./.venv/bin/python -m pip install \
  --find-links https://vnstocks.com/api/packages/vnstock \
  --find-links https://vnstocks.com/api/packages/vnstock-oapi \
  -e ".[dev]"
```

Nếu không cài editable thì thêm `PYTHONPATH=src` trước các lệnh `python -m vnstock_mcp` bên dưới.

**2. Dựng PostgreSQL** bằng image DB của dự án (có `pg_textsearch`, `pg_trgm`), publish cổng ra `127.0.0.1:55432`:

```bash
docker build -t vnstock-mcp-db:local docker/db
mkdir -p data/charts
docker run -d --name vnstock-pg -p 127.0.0.1:55432:5432 \
  -e POSTGRES_USER=vnstock_admin -e POSTGRES_PASSWORD=admin -e POSTGRES_DB=vnstock \
  -e APP_DB_USER=vnstock_app -e APP_DB_PASSWORD=vnstock_app \
  -v "$PWD/data/postgres-dev:/var/lib/postgresql" vnstock-mcp-db:local
```

Dừng/chạy lại: `docker stop vnstock-pg` / `docker start vnstock-pg`. Xóa sạch: `docker rm -f vnstock-pg && rm -rf data/postgres-dev` (`data/` đã nằm trong `.gitignore`).

**3. Khai báo biến môi trường** trong `.env` ở thư mục gốc (app và `vnstock-oapi` đều đọc file này khi chạy từ thư mục gốc):

```dotenv
SSI_API_KEY=...
SSI_API_SECRET=...
DATABASE_URL=postgresql://vnstock_app:vnstock_app@127.0.0.1:55432/vnstock
MIGRATION_DATABASE_URL=postgresql://vnstock_admin:admin@127.0.0.1:55432/vnstock
CHARTS_DIR=./data/charts
PUBLIC_BASE_URL=http://localhost:8000
HOST=127.0.0.1
LOG_LEVEL=DEBUG
```

`CHARTS_DIR` bắt buộc đặt lại vì mặc định là `/data/charts`. `PUBLIC_BASE_URL` phải khớp địa chỉ bạn mở được, vì link biểu đồ dựng từ giá trị này. Đặt `SYNC_ENABLED=false` nếu không muốn app tự đồng bộ danh mục khi khởi động và lúc 06:00.

**4. Migrate, đồng bộ danh mục, chạy server** (từ thư mục gốc):

```bash
./.venv/bin/python -m vnstock_mcp migrate         # tạo schema, extension, cấp quyền cho role ứng dụng
./.venv/bin/python -m vnstock_mcp sync-symbols    # nạp danh mục từ SSI (cần khóa SSI thật)
./.venv/bin/python -m vnstock_mcp serve           # http://127.0.0.1:8000
```

Kiểm tra: `curl http://127.0.0.1:8000/healthz` và `curl http://127.0.0.1:8000/readyz` (`readyz` chỉ OK sau khi đã migrate và có snapshot danh mục). Trỏ MCP client tới `http://127.0.0.1:8000/mcp`.

Lưu ý:

- `serve` chạy một worker và **không tự reload** khi sửa code; dừng bằng `Ctrl+C` rồi chạy lại. Muốn reload tự động, chạy trực tiếp uvicorn: `./.venv/bin/python -m uvicorn vnstock_mcp.app:create_app --factory --reload --reload-dir src --host 127.0.0.1 --port 8000`.
- Migration `0001` cấp quyền cho role tên `vnstock_app`. Nếu dùng tên role khác, đặt `APP_DB_ROLE` khi chạy `migrate`.
- Đổi `.env` thì khởi động lại tiến trình, vì cấu hình được đọc một lần lúc khởi động.
- Chạy từ thư mục khác thư mục gốc sẽ không nạp được `.env`.

### Test

```bash
./.venv/bin/python -m pytest -q          # unit test, không cần DB hay Vnstock
```

Test tích hợp cần PostgreSQL 18 có `pg_textsearch`. Dựng bằng image DB của dự án rồi trỏ `TEST_DATABASE_URL` vào role quản trị:

```bash
docker build -t vnstock-mcp-db:local docker/db
scripts/smoke-db.sh vnstock-mcp-db:local                 # kiểm tra binary và cú pháp BM25
docker run -d --rm --name pg -p 127.0.0.1:55432:5432 -e POSTGRES_USER=admin -e POSTGRES_PASSWORD=admin \
  -e POSTGRES_DB=postgres -e APP_DB_USER=vnstock_app -e APP_DB_PASSWORD=vnstock_app vnstock-mcp-db:local
TEST_DATABASE_URL=postgresql://admin:admin@127.0.0.1:55432/postgres ./.venv/bin/python -m pytest -q
```

CLI: `python -m vnstock_mcp {serve,migrate,sync-symbols,cleanup-charts}`. Sinh lại requirements có hash: `scripts/compile-requirements.sh` (cần `uv`).

## Hạn chế đã biết

- Một instance, một worker: rate limit và cache giá nằm trong tiến trình. Nhiều worker thì chuyển rate limit lên reverse proxy.
- Chưa có xác thực ở tầng ứng dụng; triển khai trong mạng riêng. Điều khoản SSI hạn chế cung cấp dữ liệu cho bên thứ ba; cần xác minh trước khi chia sẻ link biểu đồ cho người ngoài.
- Phiên đăng nhập SSI lưu ở `/var/lib/vnstock-oapi` trong container (dạng file, không có keyring); tạo lại container sẽ đăng nhập lại.
