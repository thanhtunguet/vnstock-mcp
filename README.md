# VNStock MCP Server

MCP server giúp AI agent tìm mã chứng khoán Việt Nam, xem phiên giao dịch, báo giá, giá lịch sử OHLCV, chỉ báo kỹ thuật, sự kiện doanh nghiệp, tổng quan thị trường và tạo link biểu đồ SVG hoặc PNG. Chứng khoán Việt Nam lấy từ SSI FastConnect; vàng giao ngay XAU/USD (thị trường `global_commodity`, **mặc định tắt**) lấy từ FHSC. Cả hai nguồn đi qua `vnstock==6.0.1` và `vnstock-oapi==0.1.2`. Kế hoạch thiết kế: [docs/plans/vnstock-mcp-server.md](docs/plans/vnstock-mcp-server.md); kế hoạch nhiều thị trường, nhiều nguồn: [docs/plans/multi-market-multi-source.md](docs/plans/multi-market-multi-source.md).

## Sơ đồ cấu trúc source code (`src/vnstock_mcp`)

Sơ đồ dưới đây mô tả kiến trúc theo lớp ở mức module để dễ định vị nhanh vai trò từng file:

```mermaid
flowchart TB
  subgraph E[Entrypoint]
    MAIN[__main__.py]
    CLI[cli.py]
    APP[app.py]
  end

  subgraph API[API and MCP]
    MCP[api/mcp_server.py]
    AUTH[api/auth.py]
    RL[api/ratelimit.py]
    SCHED[api/scheduler.py]
  end

  subgraph DOMAIN[Domain services]
    PRICES[services/prices.py]
    QUOTES[services/quotes.py]
    SEARCH[services/search.py]
    IND[services/indicator_service.py + services/indicators.py]
    OVERVIEW[services/market_overview.py]
    CAL[services/market_calendar.py + services/market_calendar_data.py]
    ACTIONS[services/corporate_actions.py]
    CHARTS[services/charts.py]
    SYNC[services/sync.py]
    RESAMPLE[services/resample.py]
    NORMALIZE[core/normalize.py]
    MODELS[core/price_models.py + core/models.py]
    MARKETS[core/markets.py]
    FLAGS[core/flags.py]
  end

  subgraph SOURCES[Data sources]
    ROUTER[sources/router.py + sources/base.py]
    SSI[infra/ssi.py - SSI, vn_equity]
    FHSC[sources/fhsc.py - FHSC, global_commodity]
  end

  subgraph INFRA[Infrastructure]
    DB[infra/db.py]
    CACHE[infra/cache.py]
    CFG[core/config.py]
    ERR[core/errors.py]
    MIG[migrate.py + migrations/]
  end

  MAIN --> CLI --> APP
  CLI --> DB
  CLI --> MIG
  APP --> MCP
  APP --> RL
  APP --> SYNC
  APP --> SCHED

  MCP --> SEARCH
  MCP --> PRICES
  MCP --> CHARTS
  MCP --> QUOTES
  MCP --> ACTIONS
  MCP --> OVERVIEW
  MCP --> IND
  MCP --> CAL
  MCP --> MODELS

  QUOTES --> PRICES
  QUOTES --> CAL
  IND --> PRICES
  IND --> MARKETS
  CHARTS --> MARKETS
  OVERVIEW --> PRICES
  ACTIONS --> PRICES
  SYNC --> NORMALIZE

  PRICES --> ROUTER
  PRICES --> FLAGS
  PRICES --> RESAMPLE
  SEARCH --> FLAGS
  FLAGS --> DB

  SEARCH --> DB
  CHARTS --> DB
  PRICES --> SSI
  PRICES --> FHSC
  QUOTES --> SSI
  OVERVIEW --> SSI
  ACTIONS --> SSI
  SYNC --> SSI

  PRICES --> CFG
  QUOTES --> CFG
  SEARCH --> CFG
  ACTIONS --> CFG
  OVERVIEW --> CFG
  SYNC --> CFG

  PRICES --> ERR
  QUOTES --> ERR
  SEARCH --> ERR
  ACTIONS --> ERR
  OVERVIEW --> ERR
  SYNC --> ERR
  FHSC --> ERR
  QUOTES --> CACHE
```

Luồng chính khi chạy server: `__main__` -> `cli` -> `app` -> khởi tạo `Services` -> đăng ký MCP tools trong `mcp_server` -> mỗi tool gọi service tương ứng.

Trạng thái đợt nhiều thị trường (xem [kế hoạch](docs/plans/multi-market-multi-source.md)): `PriceService` chọn nguồn theo `(market, capability)` qua `SourceRouter`, kiểm tra cờ `market.<code>.enabled` rồi mới gọi adapter. `infra/ssi.py` vẫn là adapter SSI (chưa chuyển sang `sources/`); `sources/base.py` (Protocol theo năng lực) mới là khung, chưa có service nào dùng. Các bảng `instruments`/`instrument_sources` của migration `0002` đã tạo nhưng **chưa có code đọc hay ghi**: danh mục và tìm kiếm vẫn chạy trên `securities`, và mã vàng `XAU` được khai báo cứng trong `SearchService`/`PriceService`.

## MCP tools

Endpoint `POST /mcp` (Streamable HTTP, stateless, trả JSON).

| Tool                    | Mục đích                                                                                                                                                                                                                                                                                                                                                            |
|-------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `search_symbols`        | Tham số `market` (`vn_equity` mặc định, `global_commodity`). Tìm theo mã (khớp chính xác, tiền tố, hoán đổi ký tự như `FTP` → `FPT`) hoặc tên Việt/Anh có dấu hoặc không dấu, chịu lỗi gõ nhẹ. Kết quả có `matched_by` ∈ `exact`, `prefix`, `bm25`, `fuzzy`, `market`, `venue`, `quote_currency` và `catalog_synced_at`; `exchange` là `null` với thị trường ngoài VN.                                                                                                                                              |
| `get_price_history`     | Nến OHLCV theo `interval` ∈ `1m`, `3m`, `5m`, `15m`, `1H`, `1D`, `1W`, `1M` (mặc định `1D`). Ngày `YYYY-MM-DD` tính cả hai đầu theo giờ Việt Nam; mỗi khung có khoảng ngày tối đa riêng (xem bảng dưới). Thêm `market`, `source` (`auto` theo router). Metadata gồm `market`, `venue`, `currency`, `source`, `price_unit`, `timezone` theo market, `data_as_of`, `derived_from`; `exchange` là `null` và `volume` có thể `null` với vàng.                                                                                                            |
| `render_price_chart`    | Biểu đồ nến hoặc đường, cùng bộ `interval` và giới hạn ngày như `get_price_history`; có đường gióng từ giá cao nhất, thấp nhất và giá đóng cửa cuối ra trục giá. `image_format` chọn `svg` (mặc định) hoặc `png` (1920×1080, vẽ SVG rồi chuyển bằng `resvg-py`). Trả URL tuyệt đối đuôi `.svg`/`.png` cùng `image_format` và `mime_type`, hạn 7 ngày. Server chỉ trả link: agent gửi link khi là SVG, tải ảnh từ link rồi gửi dạng ảnh khi là PNG.                                                                                                                                                            |
| `get_market_session`    | Phiên hiện tại của HOSE/HNX/UPCoM (`ato`, `continuous`, `lunch_break`, `atc`, `closed`, `non_trading_day`...), hôm nay có giao dịch không, ngày giao dịch trước/sau, phiên gần nhất đã chốt, `today_bar_state` và lịch T+2 (`trade_date` → cổ phiếu về và bán được lúc nào). Tính thuần từ lịch cấu hình sẵn, không gọi SSI. Nên gọi đầu tiên khi nói về "hôm nay". |
| `get_quote`             | Giá tham chiếu/trần/sàn, giá hiện tại hoặc đóng cửa, thanh khoản, khối ngoại, room, vốn hóa, ngành ICB của phiên gần nhất. `data_state` = `final`/`in_progress`; `last_price_source` = `daily_summary`/`intraday_bar`. Giá nghìn VND, giá trị VND.                                                                                                                  |
| `get_corporate_actions` | Cổ tức tiền/cổ phiếu, thưởng, quyền mua, ĐHĐCĐ, niêm yết bổ sung theo mã (tối đa 120 ngày) hoặc cả thị trường (tối đa 14 ngày). SSI lọc theo ngày không hưởng quyền. Có `affects_price_history` để giải thích khoảng giảm cơ học của giá.                                                                                                                           |
| `get_market_overview`   | VNINDEX, VN30, HNXINDEX, UPCOMINDEX (tối đa 6 chỉ số, 1–10 phiên): điểm, thanh khoản, độ rộng (chỉ có ở VNINDEX), khối ngoại ròng, tự doanh. Chỉ số lỗi trả `error` riêng.                                                                                                                                                                                          |
| `compute_indicators`    | SMA, EMA, RSI, MACD, Bollinger, ATR, trung bình khối lượng tính phía server (Python thuần) trên nến của `get_price_history`; kèm `signals` mô tả trạng thái (không phải khuyến nghị) và `warnings` (thiếu nến, nến chưa đóng, sự kiện không hưởng quyền trong dữ liệu).                                                                                             |

Khoảng ngày tối đa mỗi lần gọi theo khung nến (định nghĩa ở `INTERVAL_SPECS` trong `src/vnstock_mcp/services/prices.py`, cũng là nguồn của mô tả tool):

| `interval`    | `1m` | `3m` | `5m` | `15m` | `1H` | `1D` | `1W` | `1M` |
|---------------|------|------|------|-------|------|------|------|------|
| Tối đa (ngày) | 3    | 7    | 14   | 30    | 120  | 730  | 1825 | 3650 |

Giới hạn giữ mỗi lần gọi ở mức ≲ 700 nến để phản hồi gọn. Nến trong ngày có `timestamp`; nến `1D`/`1W`/`1M` có `date` (thứ Hai đầu tuần, mùng 1 đầu tháng). SSI không có `30m`, `4H`; `1W` và `1M` do `vnstock` gộp từ nến ngày.

### Vàng giao ngay (`market=global_commodity`)

Chỉ có mã `XAU` (XAU/USD, venue `OTC`, đơn vị `usd_per_troy_ounce`, múi giờ `America/New_York`), nguồn FHSC. Hiện hỗ trợ `get_price_history`, `render_price_chart`, `compute_indicators` và `search_symbols` với khung **`1D`, `1W`, `1M`**: FHSC chỉ nhận `1D` (đã thử `30m` bị HTTP 400), nên `1W`/`1M` do server gộp từ nến ngày (`derived_from="1D"`) và các khung còn lại trả `UNSUPPORTED_INTERVAL`. Vàng không có volume (`volume=null`; biểu đồ ghi "nguồn không cung cấp", `volume_sma` là null). `get_quote`, `get_corporate_actions`, `get_market_overview` chỉ dành cho `vn_equity`; `get_market_session` chưa có tham số `market` và chỉ trả phiên VN. `bar_state` của chỉ báo vàng là xấp xỉ theo ngày lịch New York, chưa có lịch phiên 24/5.

Thị trường này **tắt mặc định**. Cờ trong DB được ưu tiên hơn biến môi trường `FLAG_MARKET_GLOBAL_COMMODITY_ENABLED`; bật bằng `python -m vnstock_mcp flags set market.global_commodity.enabled true` (cần `FHSC_API_KEY`/`FHSC_API_SECRET`, khóa hết hạn sau 30 ngày). Khóa FHSC hỏng chỉ ảnh hưởng vàng. Trường dữ liệu FHSC: [docs/plans/fhsc-data-fields.md](docs/plans/fhsc-data-fields.md). Mốc chốt nến `1D` của FHSC chưa xác nhận bằng dữ liệu thật.

Lỗi nghiệp vụ trả `is_error=true` kèm `structured_content.error.code`: `UNKNOWN_SYMBOL`, `AMBIGUOUS_SYMBOL` (kèm `details.candidates`), `UNSUPPORTED_INSTRUMENT`, `RANGE_TOO_LARGE`, `INVALID_RANGE`, `INVALID_INPUT`, `NO_PRICE_DATA`, `SSI_UNAVAILABLE`, `CATALOG_UNAVAILABLE`, `SOURCE_UNAVAILABLE` (kèm `details.source`), `UNSUPPORTED_MARKET` (thị trường chưa bật hoặc không hỗ trợ), `UNSUPPORTED_INTERVAL` (kèm `details.valid_intervals`). Đợt công cụ đầu tư không thêm mã lỗi mới: `INVALID_INPUT` cũng dùng cho ngày không phải ngày giao dịch, `INVALID_RANGE` cho ngày trong tương lai.

Prompt hướng dẫn AI agent kết hợp các tool để phân tích thị trường, phân tích một mã và theo dõi hỗ trợ/kháng cự: [docs/prompts/vnstock-investing-agent.md](docs/prompts/vnstock-investing-agent.md).

Lưu ý khi dùng:

- Danh mục gồm cả trái phiếu, chứng quyền và phái sinh có tên giống tên công ty. Khi tìm cổ phiếu theo tên, truyền `instrument_type="stock"`.
- SSI chỉ phục vụ giá cho `stock`, `etf`, `covered_warrant`, `future`, `index`. Quỹ (`fund`) và trái phiếu (`bond`) trả `UNSUPPORTED_INSTRUMENT`.
- Giá cổ phiếu tính theo nghìn VND, chỉ số và phái sinh tính theo điểm. `adjustment_status`: nến `1D`/`1W`/`1M` của cổ phiếu và ETF là `adjusted` (SSI nhân lùi theo hệ số quyền, đã kiểm chứng với cổ tức tiền, thưởng và quyền mua), nến trong ngày là `unadjusted`, các loại khác (chứng quyền, chỉ số, phái sinh) là `unknown`.

Các endpoint khác: `GET /charts/{chart_id}.svg` và `GET /charts/{chart_id}.png` (đuôi phải khớp định dạng lúc tạo, sai đuôi trả 404; giới hạn 5 request/giây mỗi IP), `GET /healthz`, `GET /readyz` (DB, schema, extension, snapshot hợp lệ và `catalog_synced_at`). `schema` đạt khi `APP_CONTRACT` nằm trong khoảng của bảng `schema_contract`; chưa có bảng này thì chấp nhận revision `0001`/head.

### Cấu hình công cụ đầu tư

Biến môi trường tùy chọn (xem `.env.example`): `MARKET_EXTRA_HOLIDAYS` (JSON, ngày nghỉ đột xuất, cần khởi động lại), `SETTLEMENT_CYCLE_DAYS` (mặc định 2), `SHARES_SELLABLE_TIME` (mặc định `13:00`), `QUOTE_CACHE_TTL_LIVE_SECONDS`/`QUOTE_CACHE_TTL_FINAL_SECONDS` (30/3600), `CORPORATE_ACTIONS_TTL_PAST_SECONDS`/`CORPORATE_ACTIONS_TTL_LIVE_SECONDS` (21600/1800), `MARKET_OVERVIEW_TTL_FINAL_SECONDS`/`MARKET_OVERVIEW_TTL_LIVE_SECONDS` (86400/60). Cache nằm trong bộ nhớ, không có bảng hay migration mới.

Lịch nghỉ lễ nằm ở `src/vnstock_mcp/services/market_calendar_data.py` và hiện chỉ có **năm 2026**; cần thêm năm 2027 khi HOSE công bố (thường vào tháng 12). Ngoài các năm đã khai báo, `get_market_session` trả `holiday_calendar_complete=false`. Trường dữ liệu và đơn vị thật của SSI: [docs/plans/ssi-data-fields.md](docs/plans/ssi-data-fields.md). SSI trả 429 nếu gọi song song `corporateActions`, nên `get_corporate_actions` có khoảng ngày lớn sẽ chạy tuần tự (khoảng 1,2 giây mỗi đoạn 5 ngày).

## Triển khai bằng Docker Compose

```bash
cp .env.example .env        # điền SSI_API_KEY, SSI_API_SECRET, hai mật khẩu DB, PUBLIC_BASE_URL
mkdir -p data/postgres data/charts && sudo chown 10001:10001 data/charts
docker compose up -d --build
```

`migrate` chạy Alembic bằng role quản trị tới `SCHEMA_TARGET` (mặc định `head`, tương đương `migrate --to <rev>`), sau đó `app` chạy bằng role ứng dụng chỉ có quyền đọc/ghi. DB không publish cổng ra ngoài. Lúc khởi động app đồng bộ danh mục nếu đã lỡ mốc 06:00 (giờ Việt Nam); sau đó đồng bộ mỗi ngày lúc 06:00. Chạy tay: `docker compose run --rm app sync-symbols`.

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
- Migration `0001` và `0002` cấp quyền cho role tên `vnstock_app`. Nếu dùng tên role khác, đặt `APP_DB_ROLE` khi chạy `migrate`.
- Đổi `.env` thì khởi động lại tiến trình, vì cấu hình được đọc một lần lúc khởi động.
- Chạy từ thư mục khác thư mục gốc sẽ không nạp được `.env`.

### Test

```bash
./.venv/bin/python -m pytest -q          # unit test, không cần DB hay Vnstock
```

Test tích hợp (gồm kiểm tra migration có commit và nhả advisory lock) cần PostgreSQL 18 có `pg_textsearch`. Dựng bằng image DB của dự án rồi trỏ `TEST_DATABASE_URL` vào role quản trị:

```bash
docker build -t vnstock-mcp-db:local docker/db
scripts/smoke-db.sh vnstock-mcp-db:local                 # kiểm tra binary và cú pháp BM25
docker run -d --rm --name pg -p 127.0.0.1:55432:5432 -e POSTGRES_USER=admin -e POSTGRES_PASSWORD=admin \
  -e POSTGRES_DB=postgres -e APP_DB_USER=vnstock_app -e APP_DB_PASSWORD=vnstock_app vnstock-mcp-db:local
TEST_DATABASE_URL=postgresql://admin:admin@127.0.0.1:55432/postgres ./.venv/bin/python -m pytest -q
```

Nghiệm thu theo giờ giao dịch với SSI thật (không cần PostgreSQL): `./.venv/bin/python scripts/wp8_acceptance.py FPT`, chạy lúc 10:00, 12:00, 14:40 và 16:00 của một ngày giao dịch; script in PASS/FAIL/INFO và trả lời việc SSI đã có dòng của hôm nay trong phiên hay chưa.

CLI: `python -m vnstock_mcp {serve,migrate,sync-symbols,cleanup-charts,flags,keys}`; `migrate --to <rev>` dừng ở revision chỉ định, `flags list` / `flags set <key> <value>` xem và đặt feature flag trong DB, `keys create|list|revoke` quản lý API key cho `/mcp`. Sinh lại requirements có hash: `scripts/compile-requirements.sh` (cần `uv`).

## Hạn chế đã biết

- Chưa chạy được 2 replica không downtime như kế hoạch: mới có hợp đồng schema ↔ app, giới hạn lock và `migrate --to`; còn thiếu heartbeat `app_instances`, backfill/verify và chuyển đọc sang `instruments`.
- Một instance, một worker: rate limit và cache giá nằm trong tiến trình. Nhiều worker thì chuyển rate limit lên reverse proxy.
- Xác thực `/mcp` bằng API key trong bảng `api_keys` (migration `0003`): khi có ít nhất một key còn hiệu lực thì bắt buộc `Authorization: Bearer …` hoặc `X-API-Key`. Tạo/thu hồi: `vnstock-mcp keys create --name …` / `keys list` / `keys revoke <id|prefix>`. Secret chỉ in một lần lúc tạo (DB chỉ lưu SHA-256). Rate limit `/mcp` theo key (mặc định 60/phút); `/charts` vẫn 5/s mỗi IP và không yêu cầu key. Tắt auth: `MCP_AUTH_ENABLED=false`. Điều khoản SSI và FHSC hạn chế cung cấp dữ liệu cho bên thứ ba; cần xác minh trước khi chia sẻ link biểu đồ cho người ngoài.
- Phiên đăng nhập SSI lưu ở `/var/lib/vnstock-oapi` trong container (dạng file, không có keyring); tạo lại container sẽ đăng nhập lại.
