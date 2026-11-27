# VNStock MCP Server

MCP server giúp AI agent tìm mã chứng khoán Việt Nam, lấy giá lịch sử OHLCV và tạo link biểu đồ SVG. Dữ liệu lấy từ SSI FastConnect qua `vnstock==6.0.1` và `vnstock-oapi==0.1.2`. Kế hoạch thiết kế: [docs/plans/vnstock-mcp-server.md](docs/plans/vnstock-mcp-server.md).

## MCP tools

Endpoint `POST /mcp` (Streamable HTTP, stateless, trả JSON).

| Tool | Mục đích |
| --- | --- |
| `search_symbols` | Tìm theo mã (khớp chính xác, tiền tố, hoán đổi ký tự như `FTP` → `FPT`) hoặc tên Việt/Anh có dấu hoặc không dấu, chịu lỗi gõ nhẹ. Kết quả có `matched_by` ∈ `exact`, `prefix`, `bm25`, `fuzzy` và `catalog_synced_at`. |
| `get_price_history` | Nến `1D` (tối đa 366 ngày) hoặc `5m` (tối đa 7 ngày), ngày `YYYY-MM-DD` tính cả hai đầu theo giờ Việt Nam. Kèm metadata nguồn, `price_unit`, `data_as_of`. |
| `render_price_chart` | Biểu đồ nến hoặc đường dạng SVG; trả URL tuyệt đối, hạn 7 ngày. |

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
