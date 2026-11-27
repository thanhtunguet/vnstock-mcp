# Kế hoạch bổ sung tool hỗ trợ đầu tư cho agent

Đợt này thêm năm MCP tool vào ba tool hiện có (`search_symbols`, `get_price_history`, `render_price_chart`):

| Tool | Câu hỏi agent cần trả lời | Nguồn |
| --- | --- | --- |
| `get_market_session` | Thị trường đang ở phiên nào? Hôm nay có giao dịch không? Mua hôm nay thì khi nào bán được (T+2)? | Tính toán thuần, cộng lịch nghỉ lễ cấu hình sẵn |
| `get_quote` | Giá tham chiếu, trần, sàn, giá hiện tại/đóng cửa, thanh khoản và khối ngoại của phiên gần nhất là bao nhiêu? | SSI `data-securitiesSummary`, `data-masterdata` |
| `get_corporate_actions` | Mã này có cổ tức, quyền mua hay ĐHCĐ nào không? Khoảng giảm giá kia có phải do giao dịch không hưởng quyền không? | SSI `data-corporateActions` |
| `get_market_overview` | VNINDEX, VN30, HNX, UPCoM hôm nay thế nào: điểm, độ rộng, thanh khoản, khối ngoại, tự doanh? | SSI `data-indexSummary` |
| `compute_indicators` | MA, RSI, MACD, Bollinger, ATR hiện tại là bao nhiêu, và tín hiệu đang ra sao? | Tính phía server trên OHLCV mà `PriceService` đang lấy |

Thiết kế nền vẫn theo [vnstock-mcp-server.md](vnstock-mcp-server.md). Tài liệu này chỉ mô tả phần mở rộng.

## 1. Quy tắc chung cho mọi người thực hiện

Đọc phần này trước khi nhận gói việc.

1. **Chạy từ thư mục gốc**, dùng `./.venv/bin/python`. Unit test: `./.venv/bin/python -m pytest -q`, phải xanh trước khi bàn giao.
2. **Chạy GitNexus impact trước khi sửa symbol có sẵn** (`node .gitnexus/run.cjs impact "<symbol>" --direction upstream --repo .`) và ghi kết quả vào mô tả bàn giao. Các symbol có sẵn mà đợt này sẽ chạm tới: `Services`, `build_mcp`, `create_app`, `Settings`, `PriceService.resolve` (chỉ gọi, không sửa). Nếu risk là HIGH/CRITICAL, dừng lại báo trưởng nhóm. `UNKNOWN` cũng chưa phải là an toàn.
3. **`ssi.py` là adapter SSI duy nhất.** Chỉ `ssi.py` được import `vnstock` hoặc `vnstock_oapi`. Mọi hàm trong `ssi.py` là blocking; service gọi chúng qua `asyncio.to_thread` và dùng semaphore `settings.ssi_concurrency`.
4. **Không thêm dependency vào đường chạy của image `app`.** Image xuất bản không có `vnstock`, nên cũng không có `pandas`/`numpy`. Phần tính chỉ báo và lịch thị trường viết bằng Python thuần.
5. **Không thêm bảng DB, không thêm migration trong đợt này.** Dữ liệu mới chỉ cache trong bộ nhớ. `SCHEMA_HEAD` giữ nguyên `"0001"`.
6. **Hàm thuần, phụ thuộc tiêm vào.** Theo mẫu `PriceService(fetcher=..., clock=...)`: service nhận hàm fetch và đồng hồ qua tham số, để unit test không cần SSI, DB hay giờ thật. Logic lịch nhận `now: datetime` làm tham số, không gọi `datetime.now()` bên trong.
7. **Không bịa dữ liệu.** Trường mà SSI không trả thì để `null`, không tự tính bù (ví dụ không tự tính trần/sàn từ giá tham chiếu, vì có ngoại lệ như ngày đầu niêm yết hay ngày giao dịch trở lại).
8. **Mọi output có mốc thời gian**: `source`, `fetched_at`, `data_as_of`, và `data_state` khi dữ liệu thuộc một phiên (xem mục 3.1).
9. **Lỗi dùng mã sẵn có trong `errors.py`** (`UNKNOWN_SYMBOL`, `AMBIGUOUS_SYMBOL`, `INVALID_INPUT`, `INVALID_RANGE`, `RANGE_TOO_LARGE`, `SSI_UNAVAILABLE`...). Chỉ thêm mã mới khi không mã nào phù hợp, và ghi vào README.
10. **Mô tả tool và trường viết bằng tiếng Việt**, theo giọng của `mcp_server.py`. Agent chỉ đọc được mô tả, nên phải ghi rõ đơn vị, giới hạn, giá trị mặc định và khi nào nên dùng tool khác.
11. **Khóa SSI thật chỉ dùng trên máy local.** Không đưa khóa vào Docker context từ xa (`docker context ls` trước khi build/chạy). SSI chỉ cho một phiên trên mỗi API key: đăng nhập ở máy local có thể làm rớt phiên của server đang chạy bằng cùng khóa.
12. **Fixture không chứa dữ liệu SSI nguyên bản.** Giữ đúng tên trường và kiểu dữ liệu, thay giá trị bằng số giả, mỗi file 2–5 dòng. Điều khoản SSI hạn chế phân phối lại dữ liệu.

## 2. Gói việc, phụ thuộc và làn song song

| Gói | Nội dung | Phụ thuộc | Sửa file có sẵn? |
| --- | --- | --- | --- |
| **WP0** | Khảo sát dữ liệu SSI thật, tạo fixture và bảng ánh xạ trường | — (cần khóa SSI) | Không |
| **WP1** | Lịch thị trường + logic của `get_market_session` | — | `config.py` (thêm setting) |
| **WP2** | Mở rộng adapter `ssi.py` + cache TTL dùng chung | WP0 | `ssi.py` (chỉ thêm) |
| **WP3** | `QuoteService` cho `get_quote` | WP1, WP2 | Không |
| **WP4** | `CorporateActionService` cho `get_corporate_actions` | WP2 | Không |
| **WP5** | `MarketOverviewService` cho `get_market_overview` | WP1, WP2 | Không |
| **WP6a** | Thư viện chỉ báo thuần `indicators.py` | — | Không |
| **WP6b** | `IndicatorService` cho `compute_indicators` | WP1, WP6a | Không |
| **WP7** | Đăng ký 5 tool vào MCP, nối `Services`/`create_app`, cập nhật test hợp đồng và tài liệu | WP1, WP3–WP6b | `mcp_server.py`, `app.py`, test, README, CLAUDE.md |
| **WP8** | Nghiệm thu thủ công với SSI thật và MCP client thật (ngoài phạm vi code, không chặn việc hoàn thành WP0–WP7) | WP7 | Không |

Thứ tự thực hiện:

```
Đợt A (song song ngay):   WP0 ──┐      WP1 ──┐      WP6a ──┐
                               ▼            │             │
Đợt B:                        WP2           │             │
                       ┌───────┼───────┐    │             │
Đợt C (song song):    WP3     WP4     WP5 ◄─┘   WP6b ◄─────┘ (+WP1)
                       └───────┴───────┴────────┬──┘
Đợt D:                                          WP7 → WP8
```

**Ranh giới để làm song song không đụng nhau:** WP1, WP3–WP6b mỗi gói chỉ tạo module mới và file test mới. Chỉ WP7 sửa `mcp_server.py` và `app.py`. Mỗi gói bàn giao service, các model Pydantic cho output, và bản nháp mô tả tool trong docstring của module. WP7 dùng các thứ đó để đăng ký tool.

## 3. Chi tiết từng gói

### WP0. Khảo sát dữ liệu SSI thật

**Mục tiêu:** chốt tên trường, đơn vị và hành vi thật của các API SSI trước khi viết parser. Hiện chưa có tài liệu nào trong repo xác nhận những điều này.

**Cách làm** (máy local, từ thư mục gốc, đọc kỹ quy tắc 11):

```bash
./.venv/bin/vnstock-oapi dump ssi --symbol FPT --index VNINDEX --out data/ssi-samples
./.venv/bin/vnstock-oapi call ssi summary FPT start=2026-11-20 end=2026-11-27 -o data/ssi-samples/summary.jsonl
./.venv/bin/vnstock-oapi call ssi price_limits date=2026-11-27 -o data/ssi-samples/masterdata.jsonl
./.venv/bin/vnstock-oapi call ssi security FPT -o data/ssi-samples/security.jsonl
./.venv/bin/vnstock-oapi call ssi corporate_actions FPT start=2026-10-01 end=2026-12-31 -o data/ssi-samples/ca.jsonl
./.venv/bin/vnstock-oapi call ssi corporate_actions start=2026-11-24 end=2026-11-28 -o data/ssi-samples/ca_all.jsonl
./.venv/bin/vnstock-oapi call ssi index_summary VNINDEX start=2026-11-26 end=2026-11-27 -o data/ssi-samples/idx.jsonl
./.venv/bin/vnstock-oapi call ssi index_flows VNINDEX start=2026-11-27 end=2026-11-27 -o data/ssi-samples/idx_flows.jsonl
./.venv/bin/vnstock-oapi call ssi index_list -o data/ssi-samples/index_list.jsonl
```

`data/` đã có trong `.gitignore`; **không commit thư mục `data/ssi-samples`**. Cú pháp tham số của `call` có thể khác một chút; xem `vnstock-oapi call --help` và `vnstock-oapi ops ssi`. Chọn ngày gần nhất có phiên giao dịch.

**Phải trả lời được (ghi kết quả vào bảng ánh xạ):**

1. Đơn vị giá trong `securitiesSummary` và `masterdata` là VND hay nghìn VND? Đơn vị giá trị giao dịch là VND hay triệu VND?
2. Trong giờ giao dịch, `securitiesSummary` đã có dòng của hôm nay chưa? Gọi thử lúc khoảng 10:00 và sau 15:00. Mấy giờ thì dữ liệu ngày được chốt?
3. Trường nào là trần, sàn, tham chiếu, đóng cửa/khớp cuối, khối lượng và giá trị khớp lệnh, thỏa thuận, khối ngoại mua/bán (khối lượng và giá trị), room ngoại còn lại?
4. `data-securitiesByBoard` theo mã có ngành ICB (các cấp), số cổ phiếu niêm yết, lô giao dịch không?
5. `corporateActions`: bộ lọc `from`/`to` áp dụng cho ngày nào (ngày công bố, ngày không hưởng quyền hay ngày đăng ký)? Có những loại sự kiện nào (trường mã loại và tiêu đề)? Trường nào chứa tỷ lệ hoặc số tiền?
6. `indexSummary`: trường nào là điểm, thay đổi, khối lượng/giá trị, số mã tăng/giảm/đứng giá/trần/sàn, khối ngoại, tự doanh? Mã chính xác của các chỉ số chính trong `indexList` là gì (VNINDEX, VN30, HNXIndex, HNXUpcomIndex...)? Theo `mapping.toml`, `UPCOMINDEX` chỉ có dòng tiền khi hỏi theo board `UPCOM`; kiểm tra lại điều này.
7. Phản hồi có phân trang không, và có giới hạn tốc độ nào lộ ra không (HTTP 429, mã lỗi trong body)?

**Bàn giao:**

- `docs/plans/ssi-data-fields.md`: với mỗi thao tác, bảng `trường SSI → ý nghĩa → đơn vị → có thể null không`, kèm câu trả lời cho 7 câu hỏi trên.
- `tests/fixtures/ssi/{summary,masterdata,security,corporate_actions,index_summary,index_list}.json`: phần `body` của envelope, theo quy tắc 12.

### WP1. Lịch thị trường và `get_market_session`

**File mới:** `src/vnstock_mcp/market_calendar.py`, `src/vnstock_mcp/market_calendar_data.py`, `tests/test_market_calendar.py`.

**Dữ liệu (`market_calendar_data.py`):**

- `HOLIDAYS: dict[int, list[tuple[date, str]]]`: các ngày nghỉ giao dịch theo năm, kèm tên (Tết Dương lịch, Tết Nguyên đán, Giỗ Tổ, 30/4–1/5, 2/9). Lấy từ thông báo lịch nghỉ của HOSE/HNX cho năm 2026 và 2027 (nếu đã công bố). Ghi URL nguồn trong comment cạnh mỗi năm. Không tự suy ngày nghỉ từ âm lịch.
- `SESSION_SCHEDULE`: lịch phiên theo sàn. Giá trị mặc định dưới đây **phải được đối chiếu với quy chế hiện hành** (đặc biệt sau khi vận hành hệ thống KRX). Sai lệch nào cũng ghi lại trong bàn giao.

| Sàn | Lịch phiên mặc định (giờ Việt Nam) |
| --- | --- |
| HOSE | 09:00–09:15 `ato` · 09:15–11:30 `continuous` · 11:30–13:00 `lunch_break` · 13:00–14:30 `continuous` · 14:30–14:45 `atc` · 14:45–15:00 `put_through` |
| HNX | 09:00–11:30 `continuous` · 11:30–13:00 `lunch_break` · 13:00–14:30 `continuous` · 14:30–14:45 `atc` · 14:45–15:00 `post_close` |
| UPCOM | 09:00–11:30 `continuous` · 11:30–13:00 `lunch_break` · 13:00–15:00 `continuous` |

Ngoài các khung trên: `pre_open` (trước 09:00 của ngày giao dịch), `closed` (sau 15:00) và `non_trading_day` (cuối tuần, ngày lễ). Phái sinh có lịch riêng và nằm ngoài phạm vi đợt này.

**Setting mới trong `config.py`** (chạy impact cho `Settings` trước khi sửa):

- `market_extra_holidays: list[date] = []`: ngày nghỉ đột xuất, khai báo qua env JSON và có hiệu lực sau khi khởi động lại, không cần build lại image.
- `settlement_cycle_days: int = 2`.
- `shares_sellable_time: str = "13:00"`: giờ trong ngày T+2 mà cổ phiếu mua về có thể bán. Phải xác minh với quy chế hiện hành.

**API của module** (đều là hàm thuần, nhận `now`/`day` từ ngoài):

- `is_trading_day(day) -> bool`; `next_trading_day(day, n=1) -> date`; `previous_trading_day(day, n=1) -> date`; `add_trading_days(day, n) -> date`.
- `phase_at(now, exchange) -> PhaseInfo` gồm `phase`, `started_at`, `ends_at`, `next_phase`, `next_phase_starts_at`. Ở `lunch_break`, `next_phase_starts_at` phải là 13:00 cùng ngày. Ở `closed` và `non_trading_day`, nó là 09:00 của ngày giao dịch kế tiếp (`pre_open` không tính là phiên kế tiếp).
- `last_closed_session(now) -> date`: ngày giao dịch gần nhất đã qua 15:00.
- `bar_state(bar_date, now) -> Literal["final", "in_progress"]`: `in_progress` khi `bar_date` là hôm nay, hôm nay là ngày giao dịch và chưa tới 15:00. Nếu WP0 cho thấy SSI chốt dữ liệu muộn hơn 15:00, dùng mốc đó. Các WP3, WP5, WP6b dùng hàm này để điền `data_state`.
- `settlement(trade_date) -> Settlement` gồm `trade_date`, `shares_arrive_date` (T+2), `shares_sellable_from` (datetime của T+2 lúc `shares_sellable_time`), `cash_from_sale_date` (T+2). Nếu `trade_date` không phải ngày giao dịch, raise `InvalidInput`.
- `calendar_covered_until() -> date`: ngày cuối cùng của năm muộn nhất có trong `HOLIDAYS`. Khi `day` vượt quá mốc này, các hàm vẫn chạy (coi mọi ngày thường là ngày giao dịch), nhưng output tool phải đặt `holiday_calendar_complete=false`.

**Hợp đồng tool `get_market_session`** (WP7 đăng ký):

- Input: `trade_date?` (YYYY-MM-DD, để tính T+2; mặc định là hôm nay nếu hôm nay là ngày giao dịch, ngược lại là ngày giao dịch kế tiếp).
- Output: `now` (ISO, giờ Việt Nam), `is_trading_day`, `exchanges[]` (`exchange`, `phase`, `phase_label_vi`, `phase_ends_at`, `next_phase`, `next_phase_starts_at`), `previous_trading_day`, `next_trading_day`, `last_closed_session`, `today_bar_state`, `settlement{...}`, `holiday_calendar_complete`, `holiday_calendar_covered_until`.
- `readOnlyHint=true`, `openWorldHint=false`. Mô tả tool phải khuyên agent gọi tool này trước khi nói về "hôm nay" hoặc "phiên hiện tại".

**Test bắt buộc:** từng mốc biên của mỗi sàn (08:59:59, 09:00, 09:15, 11:29:59, 11:30, 12:59:59, 13:00, 14:30, 14:45, 15:00); thứ Bảy/Chủ Nhật; ngày lễ; ngày làm bù (nếu có); T+2 qua cuối tuần (mua thứ Năm → thứ Hai); T+2 qua Tết; `now` truyền vào bằng UTC phải quy đổi sang giờ Việt Nam (như `test_slots_are_6am_vietnam_time`); năm nằm ngoài `HOLIDAYS`.

### WP2. Mở rộng adapter SSI và cache dùng chung

**File:** `src/vnstock_mcp/ssi.py` (chỉ thêm, không đổi hàm có sẵn), `src/vnstock_mcp/cache.py` (mới), `tests/test_ssi_parsers.py`, `tests/test_cache.py`.

**Trong `ssi.py`**, mỗi nguồn dữ liệu có một hàm `fetch_*` (blocking, gọi `vnstock_oapi`, bọc lỗi bằng `_wrap`) và một hàm `parse_*` (thuần, test bằng fixture của WP0). Tên trường SSI chỉ được xuất hiện trong `ssi.py`; các tầng phía trên chỉ thấy dataclass đã chuẩn hóa.

| Hàm fetch | Thao tác `vnstock_oapi` | Kết quả (dataclass frozen) |
| --- | --- | --- |
| `fetch_daily_summary(symbol, start, end)` | `source("ssi").summary(symbol, start=, end=)` | `list[DailySummary]` |
| `fetch_price_limits(day)` | `price_limits(date=day)` | `dict[symbol, PriceLimits]` (tham chiếu, trần, sàn) |
| `fetch_security_detail(symbol)` | `security(symbol)` | `SecurityDetail` (ICB, số cổ phiếu niêm yết, lô) |
| `fetch_corporate_actions(symbol \| None, start, end)` | `corporate_actions(symbol, start=, end=, language="vn")` | `list[CorporateAction]` |
| `fetch_index_summary(index, day)` | `index_summary(index, start=day, end=day)` | `IndexDay \| None` |
| `fetch_index_flows(index, day)` | `index_flows(index, start=day, end=day)` | `IndexFlows \| None` |
| `fetch_index_list()` | `index_list()` | `list[IndexInfo]` |

Quy tắc chuẩn hóa:

- **Giá** về `thousand_vnd`, giống `get_price_history`. **Giá trị giao dịch** về VND nguyên, đặt tên `*_value_vnd`. **Khối lượng** là số cổ phiếu, kiểu `int`. Hệ số quy đổi lấy từ câu trả lời câu 1 của WP0 và để trong một hằng số có comment dẫn tới `ssi-data-fields.md`.
- Ngày về `date`, thời điểm về `datetime` múi giờ `VN_TZ`.
- Loại sự kiện doanh nghiệp ánh xạ về enum `cash_dividend | stock_dividend | bonus_shares | rights_issue | shareholder_meeting | additional_listing | other`, và giữ tiêu đề gốc trong `title`. Bảng ánh xạ dựa trên WP0. Loại chưa biết thì về `other` và ghi log mức debug, không raise.
- Thiếu trường bắt buộc (mã, ngày) hoặc body sai kiểu thì raise `ValueError` trong `parse_*`; `fetch_*` đổi lỗi đó thành `SsiUnavailable`. Đây là cùng cách `fetch_board` đang làm.
- Phải kiểm tra phân trang: nếu envelope có nhiều trang, gộp tất cả.

**`cache.py`:** class `AsyncTtlCache[K, V]`, có cùng hành vi với `PriceService._load`: cache theo TTL, giới hạn số mục theo LRU, gộp các request trùng đang chạy, không cache khi lỗi, dùng `asyncio.shield`. Khác `_load` ở chỗ TTL được truyền theo từng lần gọi (`get(key, factory, ttl)`), vì dữ liệu của phiên đã chốt được cache lâu hơn dữ liệu đang chạy. Nhận `clock` qua tham số. **Không sửa `PriceService` trong đợt này**; việc chuyển `PriceService` sang dùng class mới nằm trong backlog.

**Test:** từng `parse_*` với fixture (đơn vị đã quy đổi đúng, trường thiếu ra `None`, body lạ raise lỗi); cache: hết TTL, LRU, hai request trùng chỉ gọi factory một lần, lỗi không bị cache.

### WP3. `get_quote`

**File mới:** `src/vnstock_mcp/quotes.py`, `tests/test_quotes.py`.

`QuoteService(prices: PriceService, settings, fetch_summary=..., fetch_limits=..., fetch_detail=..., fetch_intraday=..., clock=..., now=...)`.

- Gọi `prices.resolve(symbol, exchange)` để có `Security`. Chỉ hỗ trợ `stock`, `etf`, `covered_warrant`; loại khác trả `UNSUPPORTED_INSTRUMENT`.
- Lấy `DailySummary` của khoảng 7 ngày gần nhất và dùng dòng mới nhất. Lấy `PriceLimits` của ngày đó.
- **Trong phiên:** nếu WP0 cho thấy SSI chưa có dòng của hôm nay, lấy giá khớp gần nhất từ nến `1m` của hôm nay qua `prices.get(..., interval="1m")`, đặt `last_price_source="intraday_bar"` và giữ các trường còn lại (tham chiếu, trần, sàn) theo `masterdata` của hôm nay. Nếu SSI có dòng của hôm nay thì `last_price_source="daily_summary"`.
- `SecurityDetail` cache 24 giờ; nếu có số cổ phiếu niêm yết thì tính `market_cap_vnd = listed_shares × giá × 1000`.
- TTL: 30 giây khi `data_state="in_progress"`, 1 giờ khi `final`. Cấu hình qua `quote_cache_ttl_live_seconds` và `quote_cache_ttl_final_seconds`. Hai setting này WP7 thêm vào `config.py`; trong WP3, service nhận chúng qua tham số.

**Output `QuoteOutput`:** `symbol`, `exchange`, `name_vi`, `trading_date`, `data_state`, `last_price_source`, `reference_price`, `ceiling_price`, `floor_price`, `open`, `high`, `low`, `last_price`, `change`, `change_pct`, `matched_volume`, `matched_value_vnd`, `put_through_volume`, `put_through_value_vnd`, `foreign_buy_volume`, `foreign_sell_volume`, `foreign_net_volume`, `foreign_buy_value_vnd`, `foreign_sell_value_vnd`, `foreign_net_value_vnd`, `foreign_room_remaining`, `listed_shares`, `market_cap_vnd`, `icb_industry`, `price_unit="thousand_vnd"`, `source`, `fetched_at`, `data_as_of`. Mọi trường số đều nullable.

- `change` và `change_pct` tính từ `last_price` và `reference_price` nếu SSI không có sẵn. Đây là phép tính, không phải bịa dữ liệu.
- Mô tả tool phải nói rõ: muốn xem lịch sử thì dùng `get_price_history`; giá trần/sàn là của `trading_date`.

**Test:** phiên đã chốt; trong phiên khi SSI chưa có dòng hôm nay (dùng nến 1m); không có dữ liệu trong 7 ngày (trả object với các trường null, `data_state="final"`, không raise); mã quỹ hoặc trái phiếu; lỗi SSI ở một nguồn phụ (`fetch_detail`) không làm hỏng cả quote mà chỉ làm các trường đó thành null.

### WP4. `get_corporate_actions`

**File mới:** `src/vnstock_mcp/corporate_actions.py`, `tests/test_corporate_actions.py`.

- Input: `symbol?`, `exchange?`, `start_date?`, `end_date?`, `event_types?` (list enum của WP2).
- Mặc định từ hôm nay −30 ngày tới hôm nay +60 ngày, để thấy cả sự kiện sắp tới. Có `symbol`: tối đa 120 ngày (24 request, mỗi request 5 ngày). Không có `symbol` (cả thị trường): tối đa 14 ngày. Vượt giới hạn trả `RANGE_TOO_LARGE` kèm `details.max_days`. Nếu WP0 cho thấy bộ lọc áp dụng cho ngày công bố thay vì ngày không hưởng quyền, ghi rõ điều đó trong mô tả tool.
- Có `symbol` thì gọi `prices.resolve` để chuẩn hóa mã và sàn. Không có `symbol` thì lọc theo `exchange` (nếu có) ở phía service.
- Output `items[]` sắp theo `ex_date` tăng dần (null xếp cuối): `symbol`, `exchange`, `event_type`, `title`, `ex_date`, `record_date`, `payment_date` (hoặc ngày thực hiện), `ratio` (chuỗi gốc như "10:1"), `cash_per_share_vnd`, `exercise_price` (quyền mua), `description` (cắt còn 500 ký tự). Kèm `range_start`, `range_end`, `source`, `fetched_at`.
- Mỗi mục có cờ `affects_price_history: bool`, bằng true với cổ tức tiền, cổ tức cổ phiếu, cổ phiếu thưởng, quyền mua. Mô tả tool phải nói: `get_price_history` trả giá chưa xác định đã điều chỉnh hay chưa (`adjustment_status="unknown"`), nên quanh `ex_date` giá có thể giảm cơ học; dùng tool này trước khi kết luận một phiên giảm mạnh.
- Cache theo từng đoạn 5 ngày: đoạn hoàn toàn trong quá khứ cache 6 giờ, đoạn có hôm nay hoặc tương lai cache 30 phút.

**Test:** chia khoảng thành các đoạn 5 ngày và gộp kết quả, loại trùng theo `(symbol, event_type, ex_date, title)`; giới hạn khoảng có và không có symbol; lọc `event_types`; sắp xếp khi có `ex_date` null.

### WP5. `get_market_overview`

**File mới:** `src/vnstock_mcp/market_overview.py`, `tests/test_market_overview.py`.

- Input: `indices?` (mặc định là bốn chỉ số chính theo mã đã xác minh ở WP0; tối đa 6), `trading_date?` (mặc định là phiên gần nhất, kể cả hôm nay đang chạy), `days` (1–10, mặc định 1: lấy `days` phiên giao dịch kết thúc ở `trading_date`, dùng `previous_trading_day` của WP1).
- Mỗi cặp (chỉ số, ngày) gọi `fetch_index_summary` và `fetch_index_flows`. Tổng số request tối đa là 6 × 10 × 2 = 120: phải đi qua semaphore và cache. Ngày `final` cache 24 giờ, ngày `in_progress` cache 60 giây.
- Mã chỉ số không có trong `fetch_index_list()` (cache 24 giờ) trả `INVALID_INPUT` kèm `details.available`.
- Output: `session` (bản rút gọn của WP1: `phase` của HOSE, `is_trading_day`), `indices[]` gồm `code`, `name`, `days[]`. Mỗi phần tử của `days[]` có `trading_date`, `data_state`, `value`, `change`, `change_pct`, `total_volume`, `total_value_vnd`, `advances`, `declines`, `unchanged`, `ceiling_count`, `floor_count`, `foreign_buy_value_vnd`, `foreign_sell_value_vnd`, `foreign_net_value_vnd`, `proprietary_net_value_vnd`. Chỉ số dùng đơn vị điểm, thêm `value_unit="point"`.
- Một chỉ số lỗi thì các chỉ số khác vẫn trả kết quả; chỉ số lỗi có `error: {code, message}` thay vì `days`. Nếu tất cả đều lỗi thì trả `SSI_UNAVAILABLE`.

**Test:** chọn đúng `days` phiên giao dịch (bỏ qua cuối tuần và ngày lễ); một chỉ số lỗi; mã chỉ số không hợp lệ; `data_state` của hôm nay trong phiên và sau 15:00; chỉ số UPCoM lấy dòng tiền theo board.

### WP6a. Thư viện chỉ báo `indicators.py`

**File mới:** `src/vnstock_mcp/indicators.py`, `tests/test_indicators.py`, `tests/fixtures/indicators_reference.csv`.

Python thuần, không dùng pandas hay numpy. Input là `list[float]` (hoặc các list high/low/close), output là `list[float | None]` cùng độ dài, `None` ở giai đoạn khởi động.

| Hàm | Công thức (đây là quy ước, test phải bám theo) |
| --- | --- |
| `sma(values, n)` | Trung bình cộng n giá trị gần nhất |
| `ema(values, n)` | α = 2/(n+1); giá trị đầu tiên là SMA của n giá trị đầu |
| `rsi(close, n=14)` | Làm mượt Wilder (RMA): avg đầu là trung bình n mức tăng/giảm đầu, sau đó `avg = (avg×(n−1) + x)/n`; avg_loss = 0 thì RSI = 100 |
| `macd(close, fast=12, slow=26, signal=9)` | `macd = ema(fast) − ema(slow)`; `signal = ema(macd, 9)` tính trên phần macd khác None; `hist = macd − signal` |
| `bollinger(close, n=20, k=2.0)` | Đường giữa SMA n; độ lệch chuẩn tổng thể (ddof=0); trả thêm `%b` và `bandwidth` |
| `atr(high, low, close, n=14)` | True range; làm mượt Wilder giống RSI |
| `volume_sma(volume, n=20)` | SMA của khối lượng |

**Giá trị tham chiếu:** tạo `indicators_reference.csv` gồm khoảng 120 nến tổng hợp kèm giá trị kỳ vọng cho từng chỉ báo, sinh **một lần** bằng một bản cài độc lập (ví dụ một venv tạm có `pandas-ta`, hoặc xuất từ TradingView), rồi commit kèm comment cách sinh. Test so sánh với sai số `1e-6`. Unit test không được import pandas.

**Test thêm:** dữ liệu ngắn hơn `n` (toàn `None`); chuỗi giá đi ngang (RSI = 50 hoặc 100 theo quy ước, không chia cho 0); `n <= 0` raise `ValueError`.

### WP6b. `compute_indicators`

**File mới:** `src/vnstock_mcp/indicator_service.py`, `tests/test_indicator_service.py`.

- Input: `symbol`, `exchange?`, `interval` (cùng enum với `get_price_history`, mặc định `1D`), `indicators` (list tối đa 8 phần tử, mỗi phần tử là `{name: "sma"|"ema"|"rsi"|"macd"|"bollinger"|"atr"|"volume_sma", period?: int, params?: {...}}`; mặc định `[rsi14, macd, sma20, sma50, bollinger20, volume_sma20]`), `end_date?` (mặc định hôm nay), `lookback` (số điểm gần nhất trả về, 1–60, mặc định 5).
- **Số nến khởi động:** `need = 3 × chu kỳ dài nhất + lookback` (MACD lấy `slow + signal`). Quy ra số ngày lịch theo khung nến (1D: `need × 1.5 + 10`; khung trong ngày ước theo số nến mỗi phiên). Giới hạn bởi `SPEC_BY_CODE[interval].max_days` và gọi `PriceService.get` một lần. Thiếu nến thì chỉ báo bị ảnh hưởng trả `null` kèm `warnings[]` ("cần N nến, có M"), không raise.
- Output: `series_end`, `last_bar_state` (từ `bar_state` của WP1, chỉ áp dụng cho khung `1D`; khung khác ghi `in_progress` nếu nến cuối thuộc hôm nay và phiên chưa đóng), `latest: {close, volume, <chỉ báo>...}`, `points[]` (`lookback` điểm gần nhất, mỗi điểm có `date`/`timestamp` theo quy ước của `get_price_history`), `signals`, `warnings[]`, `metadata` (dùng lại `PriceMetadata`).
- `signals` chỉ mô tả trạng thái, không khuyến nghị mua/bán: `close_vs_sma[period] = {position: above|below, distance_pct}`, `rsi_zone = overbought(≥70)|oversold(≤30)|neutral`, `macd_cross = {type: bullish|bearish, at}` nếu có giao cắt trong `lookback` nến, `bollinger_position = above_upper|below_lower|inside` kèm `percent_b`, `volume_ratio = volume / volume_sma`.
- Nếu `last_bar_state="in_progress"`, thêm vào `warnings` câu: nến cuối chưa đóng nên chỉ báo còn thay đổi.
- Tùy chọn, chỉ làm khi WP4 đã xong (nếu chưa thì để WP7 làm): gọi `CorporateActionService` cho cửa sổ dữ liệu; nếu có sự kiện `affects_price_history` thì thêm cảnh báo kèm `ex_date`.

**Test:** fetcher giả với số nến đủ và thiếu; `lookback` cắt đúng; tham số `period` sai (≤1 hoặc > 200) trả `INVALID_INPUT`; tín hiệu giao cắt MACD trên chuỗi dựng sẵn; cảnh báo nến chưa đóng.

### WP7. Tích hợp MCP và tài liệu

Chỉ một người làm gói này, sau khi WP1 và WP3–WP6b đã merge.

1. Chạy impact cho `Services`, `build_mcp`, `create_app`, `Settings` và ghi lại kết quả.
2. `config.py`: thêm `quote_cache_ttl_live_seconds=30`, `quote_cache_ttl_final_seconds=3600`, cùng các TTL do WP4/WP5 đề xuất.
3. `mcp_server.py`: thêm các service mới vào `Services`; đăng ký 5 tool, dùng `_ok`/`_fail` sẵn có và model output của từng gói. Annotation: `readOnlyHint=True`, `idempotentHint=True`; `openWorldHint=False` cho `get_market_session`, `True` cho các tool còn lại. Cập nhật `instructions` của server: thứ tự gợi ý là `get_market_session` → `search_symbols` → các tool dữ liệu; giá cổ phiếu tính theo nghìn VND, giá trị tính theo VND.
4. `app.py`: khởi tạo service mới trong `lifespan`, dùng chung `PriceService`.
5. `tests/test_scheduler_and_http.py::test_mcp_tools_list_contract`: cập nhật tập 8 tool, thêm kiểm tra annotation, enum `event_types`, giới hạn `lookback` và `indicators`, và sự có mặt của `outputSchema`.
6. README: bảng tool, mã lỗi mới (nếu có), các setting mới. `.env.example`: các biến mới. CLAUDE.md: thêm module mới vào danh sách mã nguồn.
7. Chạy `node .gitnexus/run.cjs detect-changes --scope all --repo .` trước khi commit. Kết quả `partial` hoặc `truncated` thì chạy lại.

### WP8. Nghiệm thu thủ công

WP8 là danh sách kiểm tra do người chạy, không phải phần việc của code: nhiều mục cần phiên giao dịch thật, Docker/PostgreSQL cục bộ hoặc công cụ ngoài (TradingView, bảng giá công ty chứng khoán, MCP client). WP0–WP7 coi là xong khi test pass; WP8 làm khi có điều kiện.

Chạy server local với SSI thật (xem README, mục chạy development), trỏ một MCP client thật vào `/mcp` và chạy các kịch bản sau. Ghi kết quả (đạt/không đạt, kèm ảnh chụp JSON đã rút gọn) vào mô tả PR.

Phần phụ thuộc giờ giao dịch có script chạy sẵn, không cần PostgreSQL: `./.venv/bin/python scripts/wp8_acceptance.py FPT`. Script in PASS/FAIL/INFO và thoát mã 1 nếu có FAIL. Ghi kết quả vào `docs/plans/ssi-data-fields.md`, mục "Tình trạng nghiệm thu WP8".

Trạng thái (2026-11-27): đã kiểm tra thật ngoài giờ giao dịch qua server dev không DB cho `get_market_session`, `get_quote`, `get_corporate_actions`, `get_market_overview`, `get_price_history`, `compute_indicators`. Chưa chạy: trong phiên, Docker/PostgreSQL, so TradingView, so bảng giá, agent thật.

| Kịch bản | Thời điểm | Kỳ vọng |
| --- | --- | --- |
| `get_market_session` | 10:00, 12:00, 14:40, 16:00 ngày thường; thứ Bảy | `phase` đúng theo từng sàn; `next_phase_starts_at` của giờ nghỉ trưa là 13:00 |
| `get_market_session(trade_date=thứ Năm)` | Bất kỳ | Cổ phiếu về vào thứ Hai tuần sau (nếu không có ngày lễ) |
| `get_quote FPT` | Trong phiên và sau 15:00 | Giá cùng đơn vị với `get_price_history`; trần/sàn khớp bảng giá của công ty chứng khoán; `data_state` đúng |
| `get_quote` một mã UPCoM thanh khoản thấp | Bất kỳ | Không lỗi, trường thiếu ra null |
| `get_corporate_actions` một mã vừa chia cổ tức | Bất kỳ | Có sự kiện với `ex_date` đúng; `get_price_history` quanh ngày đó cho thấy khoảng giảm tương ứng |
| `get_market_overview(days=5)` | Sau 15:00 | 5 phiên liên tiếp, bỏ qua cuối tuần; độ rộng và khối ngoại khớp với nguồn công khai |
| `compute_indicators VNM` | Bất kỳ | RSI/MACD lệch không quá 0,5% so với TradingView cùng khung (khác biệt nhỏ do điều chỉnh giá thì ghi chú lại) |
| Agent thật | Bất kỳ | Hỏi "Hôm nay thị trường thế nào, FPT có đáng chú ý không?" → agent gọi các tool theo thứ tự hợp lý, không nói sai về phiên |

## 4. Rủi ro và câu hỏi mở

- **Quy chế giao dịch thay đổi** (giờ phiên, thời điểm bán ở T+2, lô lẻ) sau khi chuyển hệ thống. Toàn bộ quy chế nằm trong `market_calendar_data.py` và `config.py` để sửa ở một chỗ. WP1 phải ghi nguồn đối chiếu.
- **Lịch nghỉ lễ năm sau** thường được công bố vào cuối năm. Cần một người cập nhật `HOLIDAYS` mỗi năm; `holiday_calendar_complete=false` báo cho agent biết khi lịch chưa có.
- **Điều chỉnh giá:** đã đo ở WP0 (2026-11-27): nến `1D`/`1W`/`1M` của cổ phiếu và ETF đã điều chỉnh theo `ratio`, nến trong ngày thì không. `adjustment_status` trả `adjusted`/`unadjusted`/`unknown` tương ứng (chi tiết: `ssi-data-fields.md`). Chưa đo trực tiếp `1M`, chứng quyền, và sự kiện thiếu `ratio`.
- **Lưu lượng gọi SSI:** `get_market_overview(days=10)` và `get_corporate_actions` khoảng dài có thể tốn hàng chục request. Adapter của `vnstock-oapi` tự giới hạn 10 request/giây; service vẫn phải đi qua semaphore và cache. Nếu WP0 phát hiện SSI trả lỗi tốc độ, giảm giới hạn khoảng ngày.
- **Điều khoản SSI** hạn chế cung cấp dữ liệu cho bên thứ ba, và rủi ro tăng lên khi có thêm tool. Phạm vi triển khai vẫn như README: mạng riêng, chủ tài khoản dùng.

## 5. Backlog sau đợt này

- `check_order(symbol, side, price, quantity)`: kiểm tra trần/sàn, bước giá, lô 100 và lô lẻ.
- `estimate_trade_cost`: phí, thuế bán 0,1%, giá hòa vốn, số ngày vốn bị khóa do T+2.
- `get_foreign_flow` nhiều ngày theo mã; `get_index_members`; `get_sector_performance` theo ICB.
- `screen_stocks`: cần job đồng bộ dữ liệu ngày của toàn thị trường vào DB (bảng và migration mới).
- Chuyển `PriceService._load` sang `AsyncTtlCache`.
- `render_price_chart`: vẽ thêm MA/Bollinger và đánh dấu ngày không hưởng quyền.
- Báo cáo tài chính và định giá (P/E, P/B, ROE): cần nguồn ngoài SSI và phải xem xét giấy phép.
