# Kế hoạch tái kiến trúc: nhiều thị trường, nhiều nguồn dữ liệu

Hiện hệ thống chỉ phục vụ một thị trường (chứng khoán Việt Nam) từ một nguồn (SSI). Đợt này tách hai khái niệm đó ra khỏi code và schema. Phạm vi trước mắt:

| Trục | Giá trị đợt này | Mở rộng sau |
| --- | --- | --- |
| Thị trường (`market`) | `vn_equity` (HOSE/HNX/UPCOM), `global_commodity` (bắt đầu với vàng giao ngay XAU/USD) | `vn_gold` (vàng trong nước, FHSC `dealer-products`), `forex`, `crypto` |
| Nguồn (`source`) | `ssi` cho `vn_equity`, `fhsc` cho `global_commodity` | `dnse`, `tcbs`, `fmp`, `binance` (đều có trong `vnstock_oapi`) |

**Quyết định đã chốt (2026-11-29):**

1. Vàng quốc tế là **giá giao ngay XAU/USD** (OTC), không phải hợp đồng tương lai.
2. **FHSC chỉ dùng cho vàng.** Chứng khoán VN vẫn chỉ dùng SSI, không có nguồn dự phòng.
3. Vàng **cần đủ khung `1H`/`1W`/`1M`**. FHSC không có sẵn các khung này, nên server tổng hợp từ khung nhỏ hơn (mục 3.1).
4. Giữ bảng `securities` cũ **15 ngày** sau khi đổi tên rồi mới drop.

Tài liệu gồm hai phần: **data migration** (mục 4–6) và **thay đổi code** (mục 2, 3, 7, 8). Dữ liệu hiện tại nhỏ (vài nghìn dòng `securities`), một transaction là xong. Tuy vậy, migration vẫn theo quy trình dành cho hệ thống lớn (expand → dual-write → backfill → verify → shadow read → cutover → contract). Mục đích là diễn tập: mỗi bước có tiêu chí go/no-go và đường lui không mất dữ liệu.

Thiết kế nền: [vnstock-mcp-server.md](vnstock-mcp-server.md), [agent-investing-tools.md](agent-investing-tools.md). Trường dữ liệu SSI: [ssi-data-fields.md](ssi-data-fields.md).

## 1. Hiện trạng: những chỗ đang gắn cứng "VN + SSI"

| Chỗ gắn cứng | Vị trí | Hệ quả khi thêm vàng/FHSC |
| --- | --- | --- |
| `CHECK (exchange IN ('HOSE','HNX','UPCOM'))`, khóa chính `(exchange, symbol)` | `migrations/versions/0001_initial.py` | Không có chỗ cho thị trường khác. Một mã có nhiều nguồn thì không lưu được ánh xạ theo từng nguồn. |
| `SOURCE = "ssi"`, `EXCHANGES`, `VN_TZ`, `PriceBar`, `PriceSeries` nằm trong adapter SSI | `infra/ssi.py`, được import bởi 9 module và 7 file test | Kiểu dữ liệu trung lập lại thuộc về một nguồn cụ thể. |
| `PriceMetadata.source: Literal["ssi"]`, `Exchange`, `price_unit ∈ {thousand_vnd, point}`, `timezone="Asia/Ho_Chi_Minh"` | `core/price_models.py` | Vàng tính bằng USD/oz, múi giờ khác, không có sàn VN. |
| `SyncService` lấy đủ 3 sàn VN, ngưỡng `sync_min_symbols_per_exchange=50`, một advisory lock chung | `services/sync.py` | Danh mục vàng chỉ có vài mã nên sẽ bị coi là bất thường. Sync vàng và sync VN chặn lẫn nhau. |
| `/readyz` so khớp **chính xác** `version_num == SCHEMA_HEAD` | `app.py`, `infra/db.py` | **Chặn mọi migration không downtime.** Chạy migration mới là bản code cũ báo not-ready ngay. |
| Compose chạy `migrate` tới `head` trước khi khởi động `app` | `docker-compose.yml`, `deploy/vnstock-mcp.service` | Không tách được migration expand và contract theo từng release. |
| Lịch phiên, T+2, trần/sàn chỉ có cho VN | `services/market_calendar*.py`, `quotes.py` | Vàng giao dịch 24/5 và không có T+2. |
| Khóa cache giá và chart dùng `(exchange, symbol)` | `services/prices.py`, `services/charts.py:make_cache_key` | Hai nguồn cho cùng một mã sẽ trùng cache. |

## 2. Mô hình đích

### 2.1. Khái niệm

- **Market**: một tập quy tắc giao dịch gồm múi giờ, đơn vị tiền tệ, lịch phiên, các venue và loại công cụ. Market được khai báo trong code (`MarketSpec`) và có bản sao dữ liệu tham chiếu trong DB để làm khóa ngoại.
- **Venue**: nơi niêm yết trong một market: `HOSE`, `HNX`, `UPCOM` cho `vn_equity`, và `OTC` cho vàng giao ngay. Múi giờ của `global_commodity` là `America/New_York`, vì ngày giao dịch của vàng giao ngay chốt lúc 17:00 New York. S0 xác nhận mốc mà FHSC thực sự dùng. Timestamp trả cho agent luôn kèm offset.
- **Instrument**: định danh chuẩn, không phụ thuộc nguồn, với khóa tự nhiên `(market, venue, symbol)` và khóa thay thế `id`. Tìm kiếm chạy trên instrument.
- **Instrument source**: ánh xạ một instrument sang mã và venue riêng của từng nguồn. Ví dụ `HOSE:FPT` có một dòng cho `ssi` và một dòng cho `fhsc`. Mã vàng có thể khác nhau giữa các nguồn.
- **Capability**: một năng lực mà nguồn cung cấp cho một market: `catalog`, `ohlcv`, `quote`, `corporate_actions`, `index_overview`. Router chọn nguồn theo `(market, capability)`.

### 2.2. Ma trận nguồn × thị trường (đợt này)

| Năng lực | `vn_equity` | `global_commodity` |
| --- | --- | --- |
| `catalog` | **ssi** | **fhsc** (`quotes/commodities`, lọc theo allowlist `COMMODITY_SYMBOLS`, ban đầu chỉ có mã XAU/USD) |
| `ohlcv` | **ssi** | **fhsc** (`ohlc`, asset `commodity`). Có sẵn `5m`, `15m`, `30m`, `1D`; tổng hợp `1H`, `1W`, `1M` (mục 3.1) |
| `quote` | **ssi** | backlog (FHSC `quotes/commodities/{symbol}`) |
| `corporate_actions`, `index_overview` | **ssi** | không áp dụng → `UNSUPPORTED_MARKET` |

Trong đợt này, mỗi cặp `(market, capability)` chỉ có **một** nguồn, nên không có fallback thực tế. Router vẫn hỗ trợ danh sách nhiều nguồn để thêm nguồn sau này mà không phải sửa service. Nguyên tắc khi có fallback: chỉ chuyển sang nguồn kế tiếp khi gặp `SourceUnavailable`. Mã không tồn tại hoặc khoảng ngày rỗng thì không fallback. Output luôn ghi **nguồn thực tế** (`source`), và thêm `fallback_from` nếu có fallback. Không bao giờ trộn nến của hai nguồn trong một chuỗi.

## 3. Kiến trúc code đích

```
src/vnstock_mcp/
  core/
    markets.py         MarketSpec + registry: vn_equity, global_commodity (tz, currency, venues, instrument types, price unit)
    models.py          Kiểu trung lập chuyển từ ssi.py: CatalogRow, PriceBar (volume: int | None), PriceSeries, InstrumentRef...
    errors.py          + SourceUnavailable(source), UnsupportedMarket, UnsupportedInterval
    flags.py           Đọc feature flag từ DB (cache 10 giây); mặc định lấy từ env khi chưa có dòng
  sources/
    base.py            Protocol theo năng lực: CatalogSource, OhlcvSource, QuoteSource, CorporateActionSource, IndexSource
    router.py          SourceRouter: (market, capability) → danh sách nguồn có thứ tự; semaphore riêng cho từng nguồn
    ssi.py             Chuyển từ infra/ssi.py; infra/ssi.py giữ lại làm shim re-export cho tới pha contract
    fhsc.py            Adapter FHSC
  markets/
    calendar.py        Protocol MarketCalendar
    vn_equity.py       Bọc market_calendar.py hiện có
    global_commodity.py Vàng giao ngay: mở 18:00 Chủ nhật → đóng 17:00 thứ Sáu (giờ New York), nghỉ 17:00–18:00 mỗi ngày, nghỉ lễ theo S0
  services/
    resample.py        Tổng hợp nến (hàm thuần, Python thuần, không pandas): 30m → 1H, 1D → 1W/1M
  infra/
    catalog_repo.py    CatalogRepository: LegacyRepo | NewRepo | DualWriteRepo | ShadowReadRepo (chọn theo flag)
  services/            sync/search/prices/charts/... dùng router + repository, không import adapter trực tiếp
```

Quy tắc mới, thay cho quy tắc "`ssi.py` là adapter SSI duy nhất" trong CLAUDE.md:

1. Mỗi nguồn có đúng một module adapter trong `sources/`. Chỉ các module này được import `vnstock`/`vnstock_oapi`, và luôn import lười, vì image `app` không chứa thư viện Vnstock.
2. Adapter chuyển dữ liệu về đơn vị chuẩn của market ngay trong adapter. Ví dụ SSI trả giá cổ phiếu bằng VND, còn hệ thống dùng nghìn VND. Service không biết đơn vị gốc của nguồn.
3. Service chỉ phụ thuộc vào Protocol và `SourceRouter`, nhận chúng qua tham số như mẫu `PriceService(fetcher=...)` hiện nay.
4. **Không gộp refactor với thay đổi hành vi trong cùng một release.** Việc chuyển `ssi.py` sang `sources/` là một release riêng, không đổi hành vi.

### 3.1. Tổng hợp khung nến cho vàng

FHSC chỉ có `5m`, `15m`, `30m`, `1D`. `PriceService` tra một bảng khai báo theo nguồn: khung nào nguồn có sẵn thì lấy thẳng, khung nào không có thì lấy khung gốc rồi tổng hợp.

| Khung yêu cầu | Khung gốc | Cách gộp | Nhãn nến |
| --- | --- | --- | --- |
| `1H` | `30m` | Hai nến 30 phút trong cùng một giờ | Timestamp đầu giờ |
| `1W` | `1D` | Nến ngày có cùng tuần ISO (theo ngày giao dịch ở múi giờ của market) | Thứ Hai, giống quy ước `_period_end` trong `prices.py` |
| `1M` | `1D` | Nến ngày trong cùng tháng dương lịch | Mùng 1 |

- Cách gộp: `open` lấy của nến đầu, `high` lấy max, `low` lấy min, `close` lấy của nến cuối. `volume` lấy tổng, hoặc `null` nếu có nến gốc nào không có volume. Mốc giờ trong ngày của vàng không có nến nào trùng giờ nghỉ 17:00–18:00, nên giờ có một nến 30 phút vẫn là một nến `1H` hợp lệ.
- Lấy dữ liệu gốc phủ trọn kỳ đầu và kỳ cuối, gộp xong thì cắt về khoảng ngày yêu cầu, giống cách `PriceService` đang lọc nến tuần/tháng.
- Kỳ cuối có thể chưa đóng (tuần hoặc tháng hiện tại). Kỳ đó vẫn trả về, và `data_as_of` là thời điểm của nến gốc cuối cùng.
- Metadata ghi `derived_from: "30m" | "1D"` để agent biết nến do server tổng hợp. Với khung lấy thẳng từ nguồn thì `derived_from=null`.
- Giới hạn khoảng ngày giữ nguyên `INTERVAL_SPECS`. Riêng `1H` của vàng cần khoảng 46 nến `30m` mỗi ngày, tức tối đa khoảng 5.500 nến gốc cho 120 ngày. S0 đo số request FHSC cho khoảng này. Nếu quá chậm hoặc chạm rate limit, giới hạn khoảng ngày sẽ đặt theo từng cặp `(market, interval)`.
- Vàng không có `1m`, `3m` (FHSC không có, và không gộp được từ khung lớn hơn). Gọi các khung này trả `UNSUPPORTED_INTERVAL`, kèm danh sách khung hợp lệ.

## 4. Schema đích

```sql
-- Dữ liệu tham chiếu (seed trong migration, ON CONFLICT DO NOTHING)
CREATE TABLE markets (code text PRIMARY KEY, name_vi text NOT NULL, name_en text NOT NULL,
                      timezone text NOT NULL, currency text NOT NULL);
CREATE TABLE venues  (market text NOT NULL REFERENCES markets(code), code text NOT NULL,
                      name text NOT NULL DEFAULT '', PRIMARY KEY (market, code));
CREATE TABLE sources (code text PRIMARY KEY, name text NOT NULL);

-- Thay cho securities
CREATE TABLE instruments (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    market           text        NOT NULL,
    venue            text        NOT NULL,
    symbol           text        NOT NULL,
    name_vi          text        NOT NULL DEFAULT '',
    name_en          text        NOT NULL DEFAULT '',
    instrument_type  text        NOT NULL,
    quote_currency   text        NOT NULL,
    is_active        boolean     NOT NULL DEFAULT true,   -- = còn ít nhất một nguồn active
    first_seen_at    timestamptz NOT NULL DEFAULT now(),
    last_seen_at     timestamptz NOT NULL,
    symbol_norm      text NOT NULL, name_vi_norm text NOT NULL DEFAULT '',
    name_en_norm     text NOT NULL DEFAULT '', search_text_norm text NOT NULL,
    UNIQUE (market, venue, symbol),
    FOREIGN KEY (market, venue) REFERENCES venues (market, code)
);
-- Index giống securities (B-tree text_pattern_ops, bm25, 3 GIN trigram), cộng thêm (market, venue) cho bộ lọc.

CREATE TABLE instrument_sources (
    instrument_id bigint      NOT NULL REFERENCES instruments(id),
    source        text        NOT NULL REFERENCES sources(code),
    source_symbol text        NOT NULL,
    source_venue  text        NOT NULL DEFAULT '',
    source_type   text,                                    -- stockType/asset gốc, để chẩn đoán
    is_active     boolean     NOT NULL DEFAULT true,
    last_seen_at  timestamptz NOT NULL,
    PRIMARY KEY (instrument_id, source),
    UNIQUE (source, source_venue, source_symbol)
);

-- Hạ tầng migration
CREATE TABLE schema_contract (id boolean PRIMARY KEY DEFAULT true CHECK (id),
                              min_app_contract int NOT NULL, max_app_contract int NOT NULL);
CREATE TABLE feature_flags   (key text PRIMARY KEY, value jsonb NOT NULL,
                              updated_at timestamptz NOT NULL DEFAULT now(), updated_by text NOT NULL);
CREATE TABLE app_instances   (instance_id text PRIMARY KEY, app_version text NOT NULL, app_contract int NOT NULL,
                              started_at timestamptz NOT NULL, heartbeat_at timestamptz NOT NULL);
CREATE TABLE backfill_jobs   (name text PRIMARY KEY, cursor jsonb, status text NOT NULL, rows_done bigint NOT NULL DEFAULT 0,
                              started_at timestamptz, updated_at timestamptz, finished_at timestamptz);

-- sync_runs: mở rộng, không thay bảng
ALTER TABLE sync_runs ADD COLUMN source text DEFAULT 'ssi', ADD COLUMN market text DEFAULT 'vn_equity';
```

Bảng `charts` **không đổi**. Chart cũ vẫn mở được bằng `chart_id`. Khóa cache mới có thêm `market` và `source`, nên chart cũ chỉ không được tái sử dụng trong tối đa một chu kỳ TTL (7 ngày).

Ghi chú về `sync_runs`: trên PostgreSQL ≥ 11, `ADD COLUMN ... DEFAULT <hằng số>` chỉ sửa metadata. Bảng không bị ghi lại, và dòng cũ đọc ra giá trị default nên không cần backfill. Bản code cũ chèn dòng mới cũng tự nhận `ssi`/`vn_equity`, là giá trị đúng. Khi bản code mới đã luôn ghi giá trị tường minh, pha contract sẽ bỏ default để nguồn mới không bị gán nhầm thành `ssi`. Nếu giá trị phụ thuộc vào dữ liệu (default hằng số không dùng được), quy trình là: cột nullable → backfill theo lô → `CHECK (col IS NOT NULL) NOT VALID` → `VALIDATE CONSTRAINT` → `SET NOT NULL` (PostgreSQL dùng CHECK đã validate để bỏ qua bước quét bảng) → drop CHECK.

## 5. Nguyên tắc migration không downtime

1. **Expand/contract.** Migration expand chỉ *thêm* (bảng, cột nullable/default hằng, index), để bản code N-1 vẫn chạy được trên schema N. Migration contract chỉ *bỏ*, và chỉ chạy khi không còn code nào dùng thứ bị bỏ. Không bao giờ đổi tên hay đổi kiểu một cột/bảng đang được dùng. Thay vào đó, tạo cái mới, ghi kép, rồi chuyển đọc.
2. **Hợp đồng schema ↔ app thay cho so khớp head.** Mỗi bản app có một hằng `APP_CONTRACT`. Bảng `schema_contract` ghi khoảng `[min, max]` mà schema hiện tại hỗ trợ. `/readyz` đạt khi `min ≤ APP_CONTRACT ≤ max`. Nếu chưa có bảng này thì quay về so khớp `0001`, để release R1 chạy được trên cả schema cũ.
3. **Migration được giới hạn trong `env.py`:**
   - Đặt `SET lock_timeout = '3s'`, `SET statement_timeout = '60s'` (từng migration có thể nới). Gặp `LockNotAvailable` thì thử lại tối đa 5 lần với backoff. Hai việc này tránh để một `ALTER` xếp hàng sau một truy vấn dài rồi chặn mọi truy vấn khác.
   - Dùng `pg_advisory_lock` quanh toàn bộ lần chạy, để hai container `migrate` không chạy song song.
   - Dùng `transaction_per_migration=True`.
   - Index trên bảng *đã có dữ liệu* tạo bằng `CREATE INDEX CONCURRENTLY` trong `autocommit_block()`. Sau đó kiểm tra `pg_index.indisvalid`, vì lần build hỏng để lại index invalid phải drop rồi tạo lại. Ràng buộc mới trên bảng đã có dữ liệu thêm bằng `NOT VALID`, rồi `VALIDATE CONSTRAINT` ở migration sau.
4. **Data migration không nằm trong Alembic** (trừ seed dữ liệu tham chiếu). Backfill là một job riêng: chạy theo lô bằng keyset pagination, mỗi lô một transaction ngắn, có điều tiết (`--sleep-ms`), idempotent, và có checkpoint trong `backfill_jobs` để chạy tiếp được.
5. **Mỗi release chốt revision đích.** Thêm `vnstock_mcp migrate --to <rev>` và biến `SCHEMA_TARGET` theo release, thay cho `upgrade head`. Revision contract chỉ được đưa vào target của một release *sau* khi pha soak đạt. Bản thân migration contract cũng tự kiểm tra điều kiện tiên quyết (mục 6, pha 9) và dừng nếu chưa đạt.
6. **Chuyển hành vi bằng feature flag lưu trong DB**, không phải deploy. Lùi lại chỉ cần đổi một flag. Các flag của đợt này:

   | Flag | Giá trị | Ý nghĩa |
   | --- | --- | --- |
   | `catalog_write_mode` | `legacy` → `dual` → `new` | Sync ghi vào `securities`, cả hai bảng, hay chỉ bảng mới |
   | `catalog_read_mode` | `legacy` → `shadow` → `new` | Search/resolve đọc từ đâu. `shadow` chạy cả hai, trả kết quả legacy, ghi log chênh lệch |
   | `catalog_read_new_percent` | 0–100 | Tăng dần tỉ lệ request đọc bảng mới khi ở pha cutover |
   | `market.<code>.enabled` | bool | Bật từng thị trường. Code từ chối bật market khác `vn_equity` khi `catalog_read_mode ≠ new` |

7. **Sao lưu và diễn tập.** Trước mỗi migration và trước mỗi lần đổi `catalog_write_mode`: chạy `pg_dump -Fc`, giữ 30 ngày. Trước khi làm trên production: khôi phục bản dump mới nhất vào DB tạm, chạy toàn bộ chuỗi pha, đo thời gian và theo dõi `pg_locks`/`pg_stat_activity` để tìm chờ khóa. (Ở quy mô lớn sẽ là PITR + WAL archiving và diễn tập trên bản sao snapshot. Nguyên tắc giống nhau.)
8. **App phải chạy ≥ 2 bản trong cửa sổ migration** nếu muốn thật sự không downtime. Với một bản, mỗi lần khởi động lại vẫn mất vài giây. Compose cần 2 replica sau một reverse proxy và rolling restart. Sync đã có advisory lock nên chỉ một bản chạy. Dọn chart là idempotent. Bộ đếm rate limit trong tiến trình sẽ tách theo replica (chấp nhận trong lúc diễn tập, hoặc chuyển lên proxy như README đã ghi).

## 6. Lộ trình data migration theo pha

| Pha | Release / migration | Hành động | Go/no-go để sang pha sau | Đường lui |
| --- | --- | --- | --- | --- |
| **0. Chuẩn bị** | **R1**, không đổi schema | Readiness theo contract (có fallback `0001`). Giới hạn trong `env.py`. `migrate --to`. Đọc flag (bỏ qua khi chưa có bảng). Heartbeat `app_instances` (bỏ qua khi chưa có bảng). Log/metric: thời lượng sync, độ trễ search, tỉ lệ lỗi tool. Diễn tập backup/restore. | R1 chạy ổn định ≥ 1 ngày. Có số liệu baseline. Restore thử thành công. | Deploy lại bản trước. Schema không đổi. |
| **1. Expand** | **M0002** + **R2** (contract 2, flag mặc định `legacy`) | Tạo `markets`/`venues`/`sources` (seed `vn_equity` + 3 sàn, `global_commodity` + `OTC`, `ssi`, `fhsc`; seed vàng trước là vô hại vì market còn tắt bằng flag), `instruments`, `instrument_sources`, các bảng hạ tầng, `schema_contract = [1, 2]`. Thêm 2 cột vào `sync_runs`. Cấp quyền cho `APP_DB_ROLE`. R2 có đủ code repository cho mọi chế độ nhưng vẫn chạy như cũ. | Migration test xanh. R1 và R2 đều ready trên 0002 (kiểm tra N-1). | `downgrade` về 0001: chỉ drop bảng mới, chưa có gì đọc chúng. |
| **2. Dual-write** | Flag `catalog_write_mode=dual` | `SyncService` ghi `securities` và `instruments` + `instrument_sources` **trong cùng một transaction**. Lỗi ở nhánh mới làm hỏng cả lần sync. Snapshot cũ vẫn được phục vụ (đúng thiết kế hiện tại), có cảnh báo. | ≥ 2 lần sync thành công ở chế độ dual. Thời lượng sync tăng < 2 lần. | Đặt flag về `legacy`. Bảng mới bị bỏ lơ, sẽ backfill lại sau. |
| **3. Backfill** | `vnstock_mcp backfill catalog` | Đọc `securities` theo keyset `(exchange, symbol)`, 500 dòng mỗi lô. Upsert vào bảng mới **chỉ khi dòng nguồn mới hơn** (`WHERE instruments.last_seen_at < EXCLUDED.last_seen_at`), để snapshot cũ của backfill không đè dữ liệu dual-write vừa ghi. Mang cả mã không còn hoạt động. **Bật dual-write trước khi backfill** để không hở khoảng nào. | `backfill_jobs.status='done'`. Chạy lần hai chỉ thay đổi 0 dòng (idempotent). | Truncate bảng mới rồi chạy lại. Bảng cũ không bị chạm. |
| **4. Verify** | `vnstock_mcp verify catalog` · **M0003** | So sánh theo từng sàn: số dòng, anti-join hai chiều, checksum `md5(string_agg(... ORDER BY symbol))` trên mọi cột nghiệp vụ, kể cả `is_active` và `search_text_norm`. M0003 validate các ràng buộc còn lại (nếu có) theo kiểu `NOT VALID` → `VALIDATE`. | Chênh lệch = 0 qua ≥ 2 lần sync liên tiếp (tốt nhất qua một cuối tuần). | Sửa lỗi, backfill lại, verify lại. |
| **5. Shadow read** | Flag `catalog_read_mode=shadow` | `search` và `resolve` chạy trên cả hai bảng, trả kết quả legacy, ghi log chênh lệch: thứ tự `(exchange, symbol)`, `matched_by`, độ trễ. Chạy bộ truy vấn vàng (`FPT`, `FP`, `FTP`, `ngan hang ngoai thuong`, tên có dấu, lỗi gõ, lọc sàn) **trên danh mục SSI thật**, theo yêu cầu trong CLAUDE.md về thay đổi xếp hạng. `EXPLAIN` trên `instruments` phải dùng index bm25 và trigram. | 0 chênh lệch kết quả. p95 độ trễ không tăng quá 20%. | Đặt flag về `legacy`. |
| **6. Cutover đọc** | `catalog_read_new_percent` 10 → 50 → 100, sau đó `catalog_read_mode=new` | Tăng dần, mỗi nấc ≥ 1 ngày. `/readyz` đếm instrument active qua repository. Dual-write vẫn bật nên bảng cũ vẫn mới. | Soak 7 ngày, gồm ít nhất một lần sync lỗi giả lập (thu hồi khóa SSI tạm thời) mà vẫn phục vụ đúng snapshot cũ. | Đặt flag về `legacy`. Bảng cũ vẫn mới nhờ dual-write. |
| **7. Thêm thị trường và nguồn** | **R3**, không có migration (dữ liệu tham chiếu đã seed ở M0002) · flag `market.global_commodity.enabled` | Job sync `(fhsc, global_commodity)` chỉ ghi bảng mới (bảng cũ có `CHECK` sàn VN nên không chứa được). Bật tool cho vàng. **Chỉ làm sau pha 6**, vì hai lý do: lùi về legacy sẽ mất vàng, và BM25 tính IDF trên toàn bộ corpus nên thêm tên hàng hóa có thể làm lệch xếp hạng VN. So sánh shadow phải xong trước khi corpus thay đổi. | Chạy lại bộ truy vấn vàng sau khi thêm vàng. Kết quả VN không đổi, hoặc thay đổi được chấp nhận và ghi lại. | Tắt flag market. Dòng vàng nằm yên trong bảng mới. |
| **8. Ngừng ghi bảng cũ** | Flag `catalog_write_mode=new` · dump trước khi đổi | Sync chỉ ghi bảng mới. Chuẩn bị sẵn `backfill catalog --reverse` (bảng mới → `securities`, chỉ `vn_equity`) **trước** khi đổi flag. | Soak 14 ngày. Không có truy vấn nào vào `securities` (kiểm tra `pg_stat_user_tables.seq_scan/idx_scan` không tăng). | Chạy `--reverse`, rồi đặt `write=dual`, `read=legacy`. |
| **9. Contract** | **R4** (contract 3, gỡ code legacy) + **M0004** rồi **M0005** | M0004 tự kiểm tra điều kiện: flag `read=new` và `write=new` đã ≥ 14 ngày, và trong 24 giờ không có heartbeat nào có `app_contract < 2`. Không đạt thì `raise` và dừng. Sau đó: `REVOKE ALL ON securities FROM app_role` (scream test: code sót lại sẽ lỗi rõ ràng nhưng dữ liệu còn nguyên), đổi tên thành `securities_deprecated_<ngày>`, bỏ default của `sync_runs.source/market`, đặt `schema_contract = [2, 3]`. M0005, sau **15 ngày** lưu giữ và một bản dump riêng của bảng: `DROP TABLE`. M0005 tự kiểm tra: tên bảng mang ngày đổi tên cách đây ≥ 15 ngày và `pg_stat_user_tables` không ghi nhận lượt đọc nào kể từ đó. Gỡ shim `infra/ssi.py` và các flag đã cố định. | — | M0004: `GRANT` lại và đổi tên lại (tức thời). Sau M0005: chỉ còn khôi phục từ bản dump. **Đây là điểm không quay lại.** |

Lưu ý thứ tự triển khai trong Compose: `migrate` (tới `SCHEMA_TARGET` của release) chạy trước `app`. Với migration expand, thứ tự này an toàn vì code cũ chịu được schema mới. Migration contract không bao giờ nằm chung release với thay đổi code cần nó.

## 7. Gói việc code

| Gói | Nội dung | Phụ thuộc | Pha DB |
| --- | --- | --- | --- |
| **S0** | Khảo sát FHSC bằng khóa thật: danh mục `commodity` và mã của vàng giao ngay XAU/USD, đơn vị (USD/oz?), múi giờ và mốc chốt nến `1D`, nến `30m` có căn theo :00/:30 không (điều kiện để gộp `1H`), độ sâu lịch sử từng khung, volume có nghĩa không, số request và thời gian cho 120 ngày `30m`, rate limit, dạng lỗi, ngày nghỉ lễ thể hiện trong dữ liệu, cách `vnstock_oapi` nạp `FHSC_API_KEY`, khóa hết hạn sau 30 ngày. Kết quả: `docs/plans/fhsc-data-fields.md` + fixture giá trị giả. | Khóa FHSC | — |
| **M1** | Hạ tầng migration: readiness theo contract, giới hạn trong `env.py`, advisory lock, `migrate --to`, `core/flags.py`, heartbeat, khung CLI `flags`/`backfill`/`verify`. → **R1** | — | 0 |
| **M2** | Migration 0002 + quyền + test chuỗi migration | M1 | 1 |
| **D1** | Mô hình miền: `core/markets.py`, `core/models.py` (chuyển kiểu trung lập ra khỏi `ssi.py`, `ssi.py` re-export), `InstrumentRef`, lỗi mới. Thuần refactor. | — | — |
| **D2** | Lớp nguồn: `sources/base.py`, `sources/router.py`, chuyển `infra/ssi.py` → `sources/ssi.py` (để shim), semaphore theo nguồn. Thuần refactor, release riêng. | D1 | — |
| **D3** | Adapter `sources/fhsc.py` (catalog, ohlcv), chuyển lỗi thành `SourceUnavailable(source="fhsc")` | D2, S0 | — |
| **D4** | `markets/`: Protocol lịch. VN bọc code hiện có. `global_commodity`: phiên 24/5 của vàng giao ngay (mục 3), lịch nghỉ lễ theo kết quả S0. | D1, S0 | — |
| **D5** | `services/resample.py`: gộp `30m` → `1H`, `1D` → `1W`/`1M` (mục 3.1). Hàm thuần, test bằng nến tổng hợp: tuần vắt qua hai năm, tháng 2 năm nhuận, giờ chỉ có một nến, kỳ cuối chưa đóng, volume `null`. | D1 | — |
| **C1** | `CatalogRepository` với 4 cách hiện thực. `SyncService`, `SearchService`, `PriceService.resolve`, `readiness` dùng repository. Khóa tìm kiếm chuyển từ `(exchange, symbol)` sang `(market, venue, symbol)`. | M2, D1 | 2, 5, 6 |
| **C2** | Backfill (xuôi và `--reverse`) + verify | M2 | 3, 4, 8 |
| **C3** | Sync theo job `(source, market)`: ngưỡng tối thiểu và tỉ lệ giảm theo từng job, advisory lock theo job, `counts` theo venue, `_previous_counts` lọc theo job. Nguồn không chính chỉ ghi `instrument_sources`. | C1, D2 | 2, 7 |
| **E1** | Service đa thị trường. `PriceService`: router, khóa cache có `market`/`source`, bảng khung theo nguồn (lấy thẳng hay gộp bằng D5), `derived_from` trong metadata. `charts`: nhãn tiền tệ/đơn vị/múi giờ, `make_cache_key` có `market`/`source`, xử lý `volume=None`. `indicators`: biên kỳ theo lịch của market. `quotes`/`corporate_actions`/`market_overview`: chặn thị trường khác `vn_equity`. | D2, D4, D5 | 7 |
| **F1** | Hợp đồng MCP (mục 8), README, CLAUDE.md (quy tắc adapter, ghi chú nguồn), `.env.example`, `docker-compose.yml` (`FHSC_API_KEY` tùy chọn, `SCHEMA_TARGET`, 2 replica) | E1, C3 | 7 |
| **X1** | Gỡ code legacy, migration 0004/0005 | Soak pha 8 | 9 |

```
Làn migration:  M1 → M2 → C1 → C2 ──────────── (pha 2–6) ─────────┐
Làn miền/nguồn: D1 → D2 ─┬→ D3 (cần S0) ─┐                        ├→ C3 → E1 → F1 → (pha 7) → … → X1
                    │    └→ D4 (cần S0) ─┤                        │
                    └──────→ D5 ─────────┘                        │
Khảo sát:       S0 ───────────────────────────────────────────────┘
```

Làn miền/nguồn (D1–D5) làm song song với làn migration, vì không chạm schema. Vàng chỉ được bật sau khi pha 6 đạt.

## 8. Thay đổi hợp đồng MCP (tương thích ngược)

Mọi tham số mới đều tùy chọn và mặc định giữ nguyên hành vi hiện tại. Agent đang dùng không phải đổi gì.

| Tool | Thay đổi |
| --- | --- |
| `search_symbols` | Thêm `market?`. Mỗi item thêm `market`, `venue`, `quote_currency`. `exchange` giữ nguyên cho VN và bằng `null` với thị trường khác. |
| `get_price_history`, `render_price_chart`, `compute_indicators` | Thêm `market?`, `source?` (mặc định `auto` theo router). Metadata thêm `market`, `venue`, `currency`, `source` (nguồn thực tế), `fallback_from?`. `price_unit` thêm `usd_per_troy_ounce`. `timezone` theo market. `volume` có thể `null`. Thêm `derived_from` (`null`, `"30m"` hoặc `"1D"`) khi nến do server tổng hợp (mục 3.1). Vàng có đủ `5m` đến `1M`. Khung không có (`1m`, `3m` cho vàng) trả `UNSUPPORTED_INTERVAL` kèm danh sách khung hợp lệ. |
| `get_market_session` | Thêm `market` (mặc định `vn_equity`). Vàng trả trạng thái mở/đóng và giờ mở kế tiếp, không có T+2. |
| `get_quote`, `get_corporate_actions`, `get_market_overview` | Chỉ hỗ trợ `vn_equity`. Thị trường khác trả `UNSUPPORTED_MARKET`. |
| Lỗi | Thêm `SOURCE_UNAVAILABLE` (`details.source`), `UNSUPPORTED_MARKET`, `UNSUPPORTED_INTERVAL`. Lỗi từ SSI vẫn phát `SSI_UNAVAILABLE` thêm một chu kỳ release, sau đó chuyển hẳn sang mã mới và ghi rõ trong README. |
| Mã trùng giữa thị trường | `AMBIGUOUS_SYMBOL` có `market` trong danh sách ứng viên. |

`PriceMetadata`/`_metadata` chỉ được **thêm** trường, không đổi tên hay thu hẹp kiểu (xem rủi ro ở mục 10).

## 9. Kiểm thử

- **Chuỗi migration**: DB trống → 0001 + fixture → từng revision → kiểm tra dữ liệu. `downgrade` mọi revision expand. Thêm vào `test_integration_db.py`.
- **Tương thích N-1**: job CI checkout tag release trước, chạy `tests/test_integration_db.py` của bản đó trên DB đã migrate tới `SCHEMA_TARGET` mới. Đây là cách duy nhất chứng minh nguyên tắc expand không làm hỏng code cũ.
- **Backfill**: chạy hai lần không đổi gì. Ngắt giữa lô rồi `--resume`. Race: dual-write ghi dòng mới hơn trong lúc backfill đang chạy thì dòng mới phải thắng. Mã không còn hoạt động vẫn được chuyển.
- **Verify**: cố tình tạo chênh lệch (thiếu dòng, sai `is_active`, sai `search_text_norm`) và kiểm tra verify bắt được hết.
- **Repository**: cùng một bộ test chạy trên `LegacyRepo` và `NewRepo` phải cho kết quả giống nhau. `ShadowReadRepo` trả kết quả legacy và ghi log chênh lệch.
- **Adapter nguồn**: một bộ contract test theo Protocol, chạy cho `ssi` và `fhsc` bằng fixture. Router chỉ fallback khi gặp `SourceUnavailable`.
- **Tổng hợp nến**: unit test cho `resample.py` (D5). Đối chiếu thủ công: nến `1W`/`1M` tự gộp từ `1D` của FHSC so với một nguồn công khai về giá vàng giao ngay, cho 3 tuần và 2 tháng gần nhất. Chênh lệch chỉ được đến từ mốc chốt ngày.
- **Thủ công**: bộ truy vấn vàng trên danh mục SSI thật ở pha 5 và pha 7. Render PNG có nhãn `USD/oz` và dấu tiếng Việt.
- Tùy chọn: xuất SQL offline (`alembic upgrade --sql`) rồi lint bằng `squawk` trong CI để bắt các lệnh khóa bảng.

## 10. Rủi ro và câu hỏi mở

**Kết quả GitNexus impact (upstream), chạy ngày 2026-11-29:**

| Symbol | Risk | Ghi chú |
| --- | --- | --- |
| `_metadata` (`core/price_models.py`) | **CRITICAL**, 5 luồng thực thi | Dùng chung cho `get_price_history`, `render_price_chart`, `compute_indicators`. Chỉ thêm trường. Chạy lại impact trước WP E1. |
| `Settings` | **HIGH** | Mọi service phụ thuộc vào nó. Setting mới (`fhsc_concurrency`, `source_routes`, `schema_target`, ngưỡng sync theo job) chỉ được thêm, không đổi tên setting cũ. |
| `PriceService` | MEDIUM | `resolve` và khóa cache đều đổi ở C1/E1. |
| `fetch_ohlcv` | UNKNOWN | Index không thấy caller. Text search xác nhận đây là `fetcher` mặc định của `PriceService` (`services/prices.py`) và được dùng trong test. Coi như đang được dùng. |
| `SyncService`, `SearchService`, `readiness`, `make_cache_key` | LOW | `readiness` nằm trên luồng `/readyz`. |

**Rủi ro khác:**

- **Khóa FHSC hỏng thì vàng không có nguồn dự phòng.** Vì FHSC là nguồn duy nhất cho vàng, tool vàng trả `SOURCE_UNAVAILABLE` cho tới khi có khóa mới. Chứng khoán VN không bị ảnh hưởng.
- **`1H` của vàng tốn request.** Một lần gọi 120 ngày cần khoảng 5.500 nến `30m` gốc. Cache giá giữ kết quả đã gộp theo khóa có `interval` đích. Giới hạn khoảng ngày có thể phải giảm sau S0 (mục 3.1).
- **Khóa FHSC hết hạn sau 30 ngày** (`terms.toml`). `/readyz` báo tình trạng từng nguồn. Cảnh báo trước hạn dựa trên `FHSC_KEY_ISSUED_AT`. Thị trường hỏng nguồn thì trả `SOURCE_UNAVAILABLE` và không làm hỏng thị trường khác.
- **Điều khoản FHSC** (§2, §5) cấm phân phối lại khi chưa có đồng ý bằng văn bản, giống hạn chế của SSI. Giữ phạm vi triển khai riêng tư như README. Fixture chỉ dùng giá trị giả.
- **Giấy phép Vnstock**: adapter FHSC cũng dùng `vnstock_oapi`, nên chỉ target `runtime` có thư viện này, image `app` thì không.
- **`pg_textsearch`**: chưa xác minh index bm25 có hỗ trợ `CREATE INDEX CONCURRENTLY` hay không. Đợt này không cần, vì index tạo trên bảng mới còn trống. Phải kiểm tra trước khi thêm index bm25 vào bảng đã có dữ liệu.
- **Một khóa SSI chỉ có một phiên**: backfill và verify không gọi SSI, nhưng chạy sync thử ở máy local sẽ làm rớt phiên của server.

**Còn phải xác nhận ở S0** (các quyết định nghiệp vụ đã chốt ở đầu tài liệu):

1. Mã XAU/USD trong danh mục `commodity` của FHSC, và đơn vị giá có phải USD/oz không.
2. Mốc chốt nến `1D` của FHSC (17:00 New York, 00:00 UTC hay 00:00 giờ Việt Nam). Mốc này quyết định nến tuần/tháng gộp ra có khớp với các nguồn khác không.
3. Nến `30m` có căn theo :00/:30 không. Nếu không căn, không gộp được thành `1H` và phải lấy `15m` làm khung gốc.

## 11. Backlog sau đợt này

- `get_quote` cho vàng qua FHSC `quotes/commodities/{symbol}`.
- Thị trường `vn_gold`: giá vàng trong nước theo đại lý (FHSC `dealer-products`).
- Nguồn dự phòng cho `vn_equity` (FHSC, `dnse` hoặc `tcbs`) khi SSI gián đoạn. Cần đối chiếu đơn vị và cách điều chỉnh giá với SSI trước khi bật.
- Nguồn dự phòng cho vàng, để vàng không phụ thuộc vào một khóa FHSC.
- Chuyển rate limit chart lên reverse proxy khi chạy nhiều replica.
