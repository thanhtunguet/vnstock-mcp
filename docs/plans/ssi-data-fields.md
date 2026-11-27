# Bảng ánh xạ trường SSI (kết quả WP0)

Khảo sát chạy ngày thứ Sáu 2026-11-27 lúc khoảng 23:15 (sau phiên) bằng `vnstock-oapi`, từ máy local. Mọi con số dưới đây quan sát từ phản hồi thật; fixture trong `tests/fixtures/ssi/` giữ đúng tên trường và kiểu nhưng thay giá trị bằng số giả. Dữ liệu thô nằm ở `data/ssi-samples/` (git bỏ qua, không commit).

## Hình dạng chung của phản hồi

- `vnstock_oapi` trả một danh sách *envelope*; mỗi envelope có `http_status` và `body`. **Mỗi trang là một envelope riêng** (`price_limits` ngày 2026-11-27 trả 3 envelope, 1000 + 1000 + 144 dòng), nên adapter chỉ cần gộp mọi envelope, không phải tự lật trang.
- Các thao tác theo khoảng ngày (`summary`, `corporate_actions`, `index_summary`, `index_flows`) được thư viện tách thành nhiều lời gọi: `corporate_actions` theo đoạn 5 ngày, `index_summary` mỗi ngày một lời gọi. Số envelope vì thế bằng số đoạn, không phải số trang.
- Body có hai dạng: `dict` bọc `{code, msg, data: [...], pageSize, pageIndex, pagesCount, itemsCount}` (`summary`, `price_limits`, `corporate_actions`) hoặc `list` trần (`security`, `index_summary`, `index_flows`, `index_list`).
- **Không có dữ liệu** là `http_status=200` với body `{"code": 204, "msg": "No Content"}` (không có khóa `data`). Parser phải coi đây là danh sách rỗng, không phải lỗi. Ngày nghỉ (thứ Bảy 2026-11-28) cho kết quả này với `summary` và `price_limits`.
- Số được trả dưới dạng **chuỗi** (`"43987.5"`) ở `summary`, `security`, `index_*`; dạng số ở `price_limits` (`ceiling`, `floor`, `refPrice`). Ngày có dạng `YYYY/MM/DD`. Trường trống có thể là `""`, `null` hoặc `"0"` tùy thao tác; parser phải chấp nhận cả ba.
- **Giới hạn tốc độ có thật ở `corporateActions`.** Gọi tuần tự (khoảng 1,2 giây mỗi đoạn 5 ngày) chạy ổn; gọi song song 2 luồng trở lên thì SSI trả HTTP 429 ngay cả sau khi `vnstock-oapi` đã chờ và thử lại (`RateLimitError`). Các thao tác khác (`summary`, `price_limits`, `index_*`, `security`) chịu được 4 luồng song song khi đo. Hệ quả: `CorporateActionService` gọi tuần tự và cửa sổ mặc định có mã là −14/+30 ngày.

## `summary` (`data-securitiesSummary`) — một mã, nhiều ngày

| Trường SSI | Ý nghĩa | Đơn vị | Null? |
| --- | --- | --- | --- |
| `symbol`, `tradingDate` | mã, ngày giao dịch | — | không |
| `open`, `high`, `low`, `close` | giá mở, cao, thấp, đóng/khớp cuối | **VND** | có (mã không khớp) |
| `average` | giá bình quân | VND | có |
| `priceChange`, `priceChangePercentage` | thay đổi so với tham chiếu | VND, % | có |
| `totalMatch`, `totalMatchValue` | khối lượng, giá trị khớp lệnh | cổ phiếu, **VND** | có |
| `totalDeal`, `totalDealValue` | khối lượng, giá trị thỏa thuận | cổ phiếu, VND | có |
| `totalBuy`, `totalSell` | số lệnh mua, bán | lệnh | có |
| `totalTradeBuy`, `totalTradeSell` | tổng khối lượng đặt mua, bán | cổ phiếu | có |
| `totalForeignBuy`, `totalForeignSell` | khối lượng khối ngoại mua, bán | cổ phiếu | có |
| `totalForeignBuyValue`, `totalForeignSellValue` | giá trị khối ngoại mua, bán | VND | có |
| `remainForeignRoom`, `totalForeignRoom` | room ngoại còn lại, tổng room | cổ phiếu | có |
| `openInterest`, `settlementPrice` | chỉ cho phái sinh | — | thường `null` |

Dòng của ngày hiện tại đã có lúc khảo sát (2026-11-27, `close = 44600`). Thứ tự dòng trong body **không** theo ngày (23, 26, 20, 25, 27): parser phải tự sắp xếp.

## `price_limits` (`data-masterdata`) — mọi mã, một ngày

| Trường SSI | Ý nghĩa | Đơn vị | Null? |
| --- | --- | --- | --- |
| `board` | `HOSE`, `HNX`, `UPCOM`, `DERIVATIVES` | — | không |
| `symbol`, `tradingDate` | mã, ngày | — | không |
| `refPrice`, `ceiling`, `floor` | tham chiếu, trần, sàn | **VND** (cổ phiếu, ETF, chứng quyền); điểm (phái sinh) | không quan sát thấy |

2144 dòng cho 2026-11-27 (HOSE 919, UPCOM 807, HNX 404, DERIVATIVES 14); `ceiling`/`floor`/`refPrice` đa số là số nguyên, một vài mã là số thực (ví dụ `5750.5`). Mã chỉ số không có trong bảng này. Phải gọi theo ngày (`date=`) và lọc ra mã cần dùng, vì không có tham số lọc theo mã.

## `security` (`data-securitiesByBoard` theo mã)

Trả `list` một phần tử: `symbolNameVi`, `symbolNameEn`, `board`, `lotSize` (chuỗi, `"100"`), `listedShare` (số cổ phiếu niêm yết, chuỗi), `icbCode`, `icbName` (**chỉ một cấp ICB**, ví dụ `9537` / `Phần mềm`), `stockType`, cùng các trường chứng quyền (`cwUnderlyingSymbol`, `cwExercisePrice`, `cwExecutionRatio`, `maturityDate`) và `iIndex`, `iNav`, `openInterest`, `settlementPrice`. Đây là câu trả lời cho câu 4: **có** ngành ICB (một cấp), số cổ phiếu niêm yết và lô giao dịch.

## `corporate_actions` (`data-corporateActions`)

Trường: `symbol`, `eventTitle`, `exrightDate`, `recordDate`, `issueDate`, `exchange`, `ratio`. Tất cả là chuỗi; ngày trống là `""`.

- **Bộ lọc `start`/`end` áp dụng cho ngày không hưởng quyền (`exrightDate`) khi sự kiện có ngày này, ngược lại áp dụng cho `issueDate`.** Bằng chứng: cổ tức FPT có `exrightDate=2026/11/27`, `recordDate=2026/11/30`, `issueDate=2026/12/10` và chỉ xuất hiện ở đoạn 5 ngày chứa 11/27, không xuất hiện ở đoạn chứa 12/10 hay 11/30. Sự kiện không có `exrightDate` (niêm yết bổ sung, báo cáo tài chính) xuất hiện ở đoạn chứa `issueDate`. Khoảng 5 ngày liền một đoạn phải chia nhỏ (thư viện đã làm).
- `issueDate` có nghĩa khác nhau theo loại: ngày thanh toán với cổ tức tiền và cổ phiếu, ngày phát hành với cổ phiếu thưởng, ngày công bố với sự kiện thông tin. Vì vậy `payment_date` chỉ có khi loại là cổ tức/quyền mua/thưởng.
- **Không có trường mã loại.** Loại sự kiện chỉ suy ra được từ `eventTitle` (định dạng `"<MÃ> - <nội dung>"`). Các mẫu quan sát được và loại hệ thống ánh xạ:

| Mẫu trong tiêu đề | Loại |
| --- | --- |
| `Trả cổ tức … bằng tiền` | `cash_dividend` |
| `Trả cổ tức … bằng cổ phiếu`, `Phát hành cổ phiếu trả cổ tức` | `stock_dividend` |
| `Phát hành cổ phiếu thưởng` | `bonus_shares` |
| `Phát hành cổ phiếu cho cổ đông hiện hữu` | `rights_issue` |
| `ĐHĐCĐ`, `Lấy ý kiến cổ đông bằng văn bản` | `shareholder_meeting` |
| `Niêm yết bổ sung`, `Chính thức niêm yết` | `additional_listing` |
| mọi tiêu đề khác (báo cáo tài chính, giao dịch nội bộ, hủy đăng ký giao dịch, giảm niêm yết…) | `other` |

- **Không có trường riêng cho số tiền cổ tức hay tỷ lệ chuẩn.** `ratio` là số thập phân khó hiểu với cổ tức tiền (`0.9775` cho cổ tức 1000 đồng, có vẻ là tỷ lệ giá điều chỉnh) và `"10:1"` ở một số quyền mua; chỉ dùng như chuỗi gốc. Số tiền cổ tức lấy bằng regex `(\d[\d.]*) đồng` trên tiêu đề (cần ghi cẩn thận dấu chấm ngăn nghìn); tiêu đề không khớp thì `cash_per_share_vnd = null`. Giá thực hiện quyền mua (`exercise_price`) và nội dung chi tiết (`description`) **SSI không trả**, nên để `null`.

## `index_list` (`data-indexList`)

Trả 36 phần tử `{index, indexName, board}`. Mã chính xác của các chỉ số chính: `VNINDEX`, `VN30`, `HNXINDEX`, `UPCOMINDEX` (đây là bốn mã mặc định của `get_market_overview`). Lưu ý `VNDIVIDEND ` xuất hiện hai lần, một lần có khoảng trắng cuối: phải `strip()` và loại trùng. `indexName` giống mã, không có tên tiếng Việt.

## `index_summary` / `index_flows`

Hai thao tác trả **cùng bộ trường** cho cùng một chỉ số và ngày.

| Trường SSI | Ý nghĩa | Đơn vị |
| --- | --- | --- |
| `tradingDate` | ngày | — |
| `indexValue`, `indexChange`, `indexChangePercentage` | điểm, thay đổi, % | điểm, điểm, % |
| `totalMatch`, `totalMatchValue` | khớp lệnh | cổ phiếu, **VND** |
| `totalDeal`, `totalDealValue` | thỏa thuận | cổ phiếu, VND |
| `totalTrade`, `totalTradeValue` | tổng (khớp + thỏa thuận) | cổ phiếu, VND |
| `totalAdvanceStock`, `totalDeclineStock`, `totalNoChangeStock`, `totalCeilingStock`, `totalFloorStock` | số mã tăng, giảm, đứng giá, trần, sàn | mã |
| `totalBuyForeign`, `totalSellForeign` | khối lượng khối ngoại mua, bán | cổ phiếu |
| `netPurchasesForeignVolume`, `netPurchasesForeignValue` | khối ngoại mua ròng | cổ phiếu, VND |
| `totalPropBuy`, `totalPropSell`, `totalPropBuyValue`, `totalPropSellValue` | tự doanh mua, bán | cổ phiếu, VND |
| `totalBuyForeignValue`, `totalSellForeignValue` | **luôn là `"0"`** ở mọi chỉ số đã thử | — |

Hệ quả cho `get_market_overview`:

- `foreign_buy_value_vnd` và `foreign_sell_value_vnd` **không có** từ SSI → luôn `null`. Chỉ `foreign_net_value_vnd` (từ `netPurchasesForeignValue`) và các trường khối lượng có thật.
- Độ rộng (tăng/giảm/đứng giá/trần/sàn) chỉ đáng tin cậy với `VNINDEX`. Với `UPCOMINDEX` và `HNXINDEX` cả năm trường đều `0`; với `VN30` chỉ `totalCeilingStock` khác 0 trong khi các trường khác `0`. Khi cả năm trường đều bằng 0 hoặc rổ chỉ số không phải chỉ số toàn sàn, trả `null` thay vì `0` để agent không hiểu nhầm là "không mã nào tăng".
- Tự doanh có số liệu cho `VNINDEX` ở ngày 2026-11-26 nhưng bằng `0` ở ngày 2026-11-27 (chưa cập nhật khi khảo sát). Coi `0` đồng thời cả mua và bán là `null`.
- **`UPCOMINDEX`:** `index_summary` trả khối ngoại `0`, còn `index_flows` trả dòng tiền thật (`netPurchasesForeignValue = 30620556350`). Với `HNXINDEX` và `VN30` hai thao tác cho cùng số. Quy tắc: luôn gọi `index_flows` cho phần khối ngoại và tự doanh và `index_summary` cho phần còn lại. Điều này khớp với ghi chú trong `mapping.toml`.

## Trả lời 7 câu hỏi của kế hoạch

1. **Đơn vị**: giá trong `summary` và `price_limits` là **VND** (so với `vnstock` OHLCV cùng mã: `43987.5` trong `summary` tương ứng `43.9875` ở `get_price_history`, tức hệ số ÷ 1000). Giá trị giao dịch là **VND nguyên** (không phải triệu). Khối lượng là số cổ phiếu.
2. **Trong phiên**: **chưa kiểm chứng** vì khảo sát chạy sau 23:00. Sau phiên, dòng ngày 2026-11-27 đã có. Phải thử lại lúc ~10:00 và ~14:50 (xem WP8). Cho tới lúc đó dùng giả định an toàn: `bar_state` coi dữ liệu trước 15:00 là `in_progress`; nếu `summary` chưa có dòng hôm nay trong phiên thì `get_quote` lấy giá từ nến `1m`.
3. Trần/sàn/tham chiếu: `ceiling`/`floor`/`refPrice` ở `price_limits`. Đóng cửa/khớp cuối: `close`. Khối lượng, giá trị khớp lệnh: `totalMatch`/`totalMatchValue`. Thỏa thuận: `totalDeal`/`totalDealValue`. Khối ngoại: `totalForeignBuy|Sell` (khối lượng), `totalForeignBuy|SellValue` (giá trị). Room còn lại: `remainForeignRoom`.
4. Có ICB một cấp (`icbCode`, `icbName`), `listedShare`, `lotSize`.
5. Xem mục `corporate_actions`: lọc theo ngày không hưởng quyền (hoặc `issueDate` nếu không có); không có trường loại; số tiền chỉ trong tiêu đề.
6. Xem mục `index_*`. Mã chính xác: `VNINDEX`, `VN30`, `HNXINDEX`, `UPCOMINDEX`. `UPCOMINDEX` chỉ có dòng tiền ở `index_flows`: **đúng như `mapping.toml`**.
7. Phân trang: mỗi trang là một envelope, gộp hết. Có giới hạn tốc độ ở `corporateActions` (429 khi song song); xem mục hình dạng chung.

## Điều chỉnh giá (đo ngày 2026-11-27)

Mỗi sự kiện có `ratio` ở `corporateActions` (cổ tức tiền: `(tham chiếu − cổ tức) / tham chiếu`). Nến **`1D` và `1W` của SSI đã nhân lùi theo `ratio` này**, còn **nến trong ngày (`1m`) thì chưa**. Mẫu đối chiếu: giá nhân lùi chia cho `ratio` ra đúng bước giá tròn, giá từ ngày không hưởng quyền trở đi cũng tròn.

| Mã | Sự kiện (ex-date) | `ratio` | Kết quả `1D` | Kết quả khác |
| --- | --- | --- | --- | --- |
| VNM | cổ tức tiền 2.500 đồng (2026-11-11) | 0.9568 | `55.30304 / 0.9568 = 57.8` | không có khoảng giảm ở ex-date |
| FPT | cổ tức tiền 1.000 đồng (2026-11-27) | 0.9775 | `45795.875 / 0.9775 = 46850` | |
| VPX | cổ phiếu thưởng 45% (2026-11-27) | 0.6897 | `16.10449 / 0.6897 = 23.35` … `14.587 / 0.6897 = 21.15` | `1W`: 23.4, 23.5, 22.6 tròn; `1m` ngày 11-25: `22.8` tròn, chưa điều chỉnh |
| HAM | quyền mua 10:3 (2026-11-20) | 0.8272 | `35.5696 / 0.8272 = 43.0` | |
| VBB | quyền mua 100:25 (2026-11-09) | 0.9646 | `12.0093 / 0.9646 = 12.45` | |

Mã dùng: `adjustment_status = "adjusted"` cho `1D`/`1W`/`1M` của `stock` và `etf`, `"unadjusted"` cho nến trong ngày, `"unknown"` cho loại khác (chứng quyền, chỉ số, phái sinh chưa kiểm). `1M` suy ra từ nến ngày nên coi như `adjusted` (chưa đo trực tiếp). Nến tuần chứa chính ngày không hưởng quyền là nến trộn (VPX tuần 11-23: `21.314` không tròn).

## Chưa làm được trong đợt khảo sát

- Hành vi trong phiên (câu 2), thời điểm chốt dữ liệu ngày.
- Điều chỉnh của `1M` đo trực tiếp, của chứng quyền, và cách SSI xử lý sự kiện thiếu `ratio` (ví dụ CMV quyền mua `ratio = ""`).

## Tình trạng nghiệm thu WP8 (thủ công, cập nhật 2026-11-27)

Đã làm: toàn bộ WP0–WP7, 322 test pass (23 skip do thiếu `TEST_DATABASE_URL`), kiểm tra thật qua server dev không DB cho 6 tool mới và `get_price_history`.

Còn mở, mỗi mục cần điều kiện bên ngoài:

| Mục | Cần | Cách chạy |
| --- | --- | --- |
| Kiểm tra trong phiên 10:00 / 12:00 / 14:40 / 16:00, trả lời WP0 câu 2 | Người chạy vào ngày giao dịch (kế tiếp: 2026-11-30); không còn job tự động | `./.venv/bin/python scripts/wp8_acceptance.py FPT` |
| Chạy server với PostgreSQL 18 + `pg_textsearch`, image Docker | Docker/Postgres cục bộ (context Docker hiện trỏ máy từ xa) | README, mục Docker |
| So RSI/MACD với TradingView, so báo giá với bảng giá công ty chứng khoán | Người hoặc công cụ ngoài | So tay với `compute_indicators` / `get_quote` |
| Chạy thử bằng agent thật | Máy khách MCP | Theo ví dụ trong kế hoạch |
| Lịch nghỉ lễ 2027 | HOSE công bố | Thêm vào `market_calendar_data.py` |

Lệch so với kế hoạch: cửa sổ mặc định của `get_corporate_actions` là −14/+30 ngày (kế hoạch: −30/+60) vì SSI trả 429 khi gọi song song nên phải gọi tuần tự (~1,2 giây mỗi đoạn 5 ngày).
