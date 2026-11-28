# Kế hoạch xây dựng VNStock MCP Server

MVP giúp AI agent tìm mã chứng khoán, lấy giá lịch sử và tạo link biểu đồ SVG. Dùng Python 3.10, FastAPI, MCP Streamable HTTP, PostgreSQL 18 và SSI FastConnect. Danh mục đồng bộ hằng ngày. Tìm kiếm kết hợp khớp mã, BM25 và fuzzy matching trên dữ liệu đã lưu.

Đã gọi thử SSI với danh mục HOSE, HNX và UPCoM, cùng OHLCV `1D` và `5m` của FPT. Dữ liệu giá thử nghiệm có đơn vị nghìn VND và timestamp theo `Asia/Ho_Chi_Minh`. Dùng `vnstock==6.0.1`, `vnstock-oapi==0.1.2` và chỉ định `ssi` tại mọi lời gọi. [Kho gói Vnstock](https://vnstocks.com/api/packages/vnstock)

## 1. Kiến trúc

| Thành phần | Trách nhiệm |
| --- | --- |
| FastAPI và MCP Python SDK | `/mcp` dùng Streamable HTTP stateless. Khởi động MCP session manager trong lifespan của FastAPI. Phục vụ thêm `/charts/{chart_id}.svg`, `/healthz` và `/readyz`. |
| PostgreSQL 18 | Lưu danh mục, nhật ký đồng bộ và metadata biểu đồ. Tìm kiếm bằng `pg_textsearch` và `pg_trgm`. Dùng pool `psycopg` và Alembic cho migration. |
| Adapter SSI | Lấy danh mục bằng `vnstock_oapi.source("ssi").symbols(board=...)`. Lấy OHLCV qua API Vnstock với nguồn `ssi`. Chuẩn hóa phản hồi và lỗi để MCP tools dùng chung. |
| Tác vụ đồng bộ | Đồng bộ lúc **06:00 hằng ngày, giờ Việt Nam**. Chạy bù khi khởi động nếu đã lỡ lịch. Có CLI `sync-symbols` dùng chung nghiệp vụ với scheduler. |
| Renderer SVG | Nhận OHLCV đã chuẩn hóa, tạo biểu đồ và lưu file vào thư mục gắn từ host. |

Triển khai ban đầu với một instance FastAPI và một worker. Chạy lời gọi SSI đồng bộ và render SVG ngoài event loop, với concurrency giới hạn. `/healthz` kiểm tra tiến trình. `/readyz` kiểm tra kết nối DB, schema, extension và sự tồn tại của snapshot hợp lệ. Công bố thời điểm đồng bộ thành công cuối cùng để agent biết tuổi danh mục khi SSI gián đoạn. [MCP Python SDK](https://py.sdk.modelcontextprotocol.io/migration/)

## 2. PostgreSQL và đồng bộ danh mục

| Bảng | Cột chính |
| --- | --- |
| `securities` | `(exchange, symbol)` làm khóa chính. Lưu `name_vi`, `name_en`, `instrument_type`, `is_active`, `last_seen_at` và các cột tìm kiếm đã chuẩn hóa. |
| `sync_runs` | `started_at`, `finished_at`, `status`, số mã theo sàn và mã lỗi. |
| `charts` | `chart_id`, `cache_key`, `created_at`, `expires_at`, `data_as_of`, `bar_count`, `etag`. Tên file được suy ra từ `chart_id`. |

Mỗi lần đồng bộ lấy advisory lock trên một kết nối dành riêng để scheduler và CLI có thể dùng chung mà tránh chạy trùng. Lấy toàn bộ ba sàn, kiểm tra schema và tính đầy đủ, rồi ghi các thay đổi trong một transaction. Chỉ đánh dấu mã vắng mặt là ngừng hoạt động sau một snapshot hợp lệ. Nếu lỗi giữa chừng hoặc một sàn trả danh sách bất thường, ghi trạng thái thất bại và tiếp tục phục vụ snapshot đã commit trước đó. Cập nhật cột tìm kiếm cùng transaction với danh mục để chỉ mục phản ánh dữ liệu mới ngay sau commit.

Giữ dữ liệu PostgreSQL và file chart ở hai thư mục host riêng. Với image PostgreSQL 18 chính thức, mount thư mục dữ liệu vào `/var/lib/postgresql` để dùng layout theo phiên bản của image. DB chạy trên mạng nội bộ của Compose. Chạy migration bằng role có quyền tạo schema và extension. Role ứng dụng có quyền đọc/ghi dữ liệu cần thiết. [PostgreSQL Docker image](https://hub.docker.com/_/postgres)

## 3. Tìm kiếm BM25 và fuzzy matching

### Chuẩn hóa và lập chỉ mục

- Giữ tên nguyên bản để hiển thị. Dùng chung hàm chuẩn hóa cho lúc đồng bộ và lúc tìm kiếm. Chuẩn hóa Unicode, case-fold, bỏ dấu, ánh xạ `đ` về `d` và gom khoảng trắng. Giữ quy tắc chuẩn hóa mã riêng để bảo toàn ký tự hợp lệ của mã chứng khoán.
- Tạo chỉ mục B-tree trên mã chuẩn hóa cho khớp chính xác và tiền tố. Dùng operator class phù hợp cho truy vấn tiền tố.
- Dùng `pg_textsearch` **v1.6.0** cho BM25. Tạo chỉ mục `USING bm25` trên `search_text_norm` gồm mã và tên Việt/Anh, với `text_config='simple'`. Xếp ứng viên theo `<@>` tăng dần vì extension trả điểm BM25 âm. Chỉ giữ ứng viên có khớp từ khóa. Kiểm tra `EXPLAIN` với tham số qua `psycopg` để đo kế hoạch truy vấn thực tế. [Tài liệu và bản phát hành `pg_textsearch`](https://github.com/timescale/pg_textsearch/tree/v1.6.0)
- Dùng `pg_trgm` với GIN trên các cột tên chuẩn hóa và mã. Dùng `word_similarity` cho người dùng gõ một phần tên và `similarity` cho mã. Dùng toán tử trigram tương ứng để tìm ứng viên trước khi tính điểm. Với truy vấn trông giống mã, từ ba ký tự, kiểm tra thêm các biến thể hoán đổi hai ký tự liền kề bằng B-tree, ví dụ `FTP` → `FPT`. Truy vấn một hoặc hai ký tự bỏ qua fuzzy để giảm kết quả nhiễu. [PostgreSQL `pg_trgm`](https://www.postgresql.org/docs/18/pgtrgm.html)

### Xếp hạng

1. Áp dụng bộ lọc `exchange`, `instrument_type` và trạng thái hoạt động ở mỗi nhánh trước khi giới hạn số ứng viên.
2. Xếp mã trùng chính xác trước, tiếp theo là tiền tố mã. Hợp nhất ứng viên theo `(exchange, symbol)` và giữ các lý do khớp trong `matched_by`.
3. Với phần còn lại, kết hợp thứ hạng BM25 và fuzzy bằng Reciprocal Rank Fusion có trọng số, ưu tiên nhẹ BM25 ở cấu hình ban đầu. Khi bằng điểm, sắp theo `(symbol, exchange)` để kết quả ổn định. Điều chỉnh trọng số và ngưỡng trigram bằng các truy vấn mẫu tiếng Việt.

Ví dụ cần kiểm tra gồm `FPT`, `FP`, `FTP`, `ngan hang ngoai thuong`, tên tiếng Việt có dấu, tên có một lỗi gõ, tiền tố ngắn và trường hợp lọc sàn có ít kết quả. Dùng fixture tổng hợp để kiểm tra cả BM25 và fuzzy đều đưa được mã phù hợp vào nhóm kết quả đầu. PostgreSQL phục vụ toàn bộ truy vấn `search_symbols`.

## 4. Hợp đồng MCP tools

| Tool | Input | Output chính |
| --- | --- | --- |
| `search_symbols` | `query`, `exchange?`, `instrument_type?`, `limit=20` với tối đa 50 | `items[]` gồm mã, sàn, tên Việt/Anh, loại chứng khoán và `matched_by`, cùng `catalog_synced_at`. |
| `get_price_history` | `symbol`, `exchange?`, `start_date`, `end_date`, `interval="1D"` | `bars[]` với OHLCV tăng dần theo thời gian. `interval` ∈ `1m`, `3m`, `5m`, `15m`, `1H`, `1D`, `1W`, `1M`. Dùng `date` cho `1D`/`1W`/`1M`, `timestamp` cho khung trong ngày và kèm metadata nguồn. |
| `render_price_chart` | Bộ lọc của `get_price_history`, `chart_type="candlestick"` hoặc `"line"` và `image_format="svg"` (mặc định) hoặc `"png"` | `url` tuyệt đối, `image_format`, `mime_type` (`image/svg+xml` hoặc `image/png`), `expires_at`, `bar_count`, `data_as_of`. Có thể kèm `resource_link` trong MCP result. |

- Dùng Pydantic cho input và structured output. Khai báo `title`, mô tả trường, enum và `readOnlyHint` cho tool tìm mã và đọc giá. `matched_by` có các giá trị `exact`, `prefix`, `bm25`, `fuzzy`. [MCP Tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)
- Lấy giá theo ngày `YYYY-MM-DD`, tính cả hai đầu theo giờ Việt Nam. Giới hạn một lần gọi theo từng khung (`INTERVAL_SPECS` trong `prices.py`): 3 ngày cho `1m`, 7 cho `3m`, 14 cho `5m`, 30 cho `15m`, 120 cho `1H`, 730 cho `1D`, 1825 cho `1W`, 3650 cho `1M`. Kiểm tra phạm vi và khả năng hỗ trợ theo loại chứng khoán. Trả `bars=[]` nếu khoảng hợp lệ không có giao dịch. Chart trả `NO_PRICE_DATA` nếu tập dữ liệu rỗng.
- Metadata giá gồm `source="ssi"`, `fetched_at`, `data_as_of`, `timezone`, `price_unit` và `adjustment_status`. Giữ `adjustment_status="unknown"` cho tới khi xác minh được cách SSI điều chỉnh giá. Hai tool lịch sử và SVG dùng chung adapter, cache giá ngắn hạn và gộp các truy vấn trùng đang chạy.
- Lỗi nghiệp vụ dùng mã ổn định như `UNKNOWN_SYMBOL`, `AMBIGUOUS_SYMBOL`, `UNSUPPORTED_INSTRUMENT`, `RANGE_TOO_LARGE` và `SSI_UNAVAILABLE`. Với mã trùng giữa các sàn, trả ứng viên để agent chọn.
- Sau MVP, cân nhắc `get_latest_price(symbol, exchange?)`. Kết quả ghi rõ loại giá và mốc dữ liệu, ví dụ giá đóng cửa phiên gần nhất hoặc bar gần nhất trong phiên.

## 5. Endpoint, cache và link SVG

- Tạo SVG từ dữ liệu do adapter trả về. Đưa mã, sàn, khoảng ngày và đơn vị giá lên biểu đồ. Escape mọi nhãn và tạo SVG tự chứa. Dùng hash của bộ lọc đã chuẩn hóa, nội dung dữ liệu và phiên bản renderer làm `cache_key` để tái sử dụng file còn hạn. Mỗi lần tạo mới cấp `chart_id` riêng để link cũ giữ nguyên hạn. Ghi file tạm rồi rename atomically, sau đó lưu metadata để endpoint có thể tra link sau khi tiến trình khởi động lại.
- Phục vụ `GET /charts/{chart_id}.svg` (`Content-Type: image/svg+xml`) và `GET /charts/{chart_id}.png` (`Content-Type: image/png`); định dạng chỉ lưu ở đuôi file (không đổi schema), `cache_key` có định dạng nên SVG và PNG là hai chart khác nhau. PNG vẽ SVG trước rồi chuyển bằng `resvg-py` (thư viện vnstock không vẽ ảnh); image cần font có dấu tiếng Việt (`fonts-dejavu-core`). Cả hai đều có `ETag` và `Cache-Control: private`. Trả `304` cho `If-None-Match` hợp lệ. Đề xuất giữ link 7 ngày từ lúc tạo, trả `expires_at`, giới hạn `max-age` theo thời gian còn lại và dọn file hết hạn hoặc file mồ côi định kỳ.
- Giới hạn endpoint chart **5 request/giây mỗi IP** theo cửa sổ trượt, tính cả request điều kiện. Khi vượt ngưỡng, trả `429` với `Retry-After`. Nếu có reverse proxy, chỉ lấy IP chuyển tiếp từ proxy tin cậy. Với một worker, bộ đếm đặt trong tiến trình. Nếu mở rộng nhiều worker hoặc instance, chuyển giới hạn lên reverse proxy dùng chung.
- Dùng `PUBLIC_BASE_URL` cho URL HTTPS mà agent và người nhận có thể mở. Giai đoạn đầu chưa có authentication ở ứng dụng. Đề xuất triển khai MCP và SVG trong mạng riêng cho chủ tài khoản. Tóm tắt điều khoản SSI trong SDK có giới hạn cung cấp dữ liệu cho bên thứ ba. Cần xác minh phạm vi quyền nếu agent bên ngoài nhận dữ liệu hoặc link gửi cho người ngoài. [Điều khoản SSI](https://developers.ssi.com.vn/term-condition)

## 6. Docker và GitHub Actions

- **App** dùng Python 3.10 trên Debian slim, chạy bằng user riêng và gắn thư mục chart vào `/data/charts`. Tiêm `SSI_API_KEY`, `SSI_API_SECRET` và `DATABASE_URL` ở runtime. Kho Vnstock có wheel Linux cho hai kiến trúc mục tiêu. Pin phiên bản và hash khi cài. [Kho gói `vnstock`](https://vnstocks.com/api/packages/vnstock) · [Kho gói `vnstock-oapi`](https://vnstocks.com/api/packages/vnstock-oapi)
- **DB** dùng image riêng dựa trên PostgreSQL 18 Debian, pin version và checksum của `pg_textsearch` theo kiến trúc. Bản v1.6.0 phát hành binary Linux `arm64` và `amd64` cho PostgreSQL 18. Cấu hình `shared_preload_libraries` trước khi khởi động DB. Migration bật `pg_textsearch` và `pg_trgm` rồi tạo index. Kiểm tra binary thực tế trên image đã chọn ở cả hai kiến trúc. [Assets `pg_textsearch` v1.6.0](https://github.com/timescale/pg_textsearch/releases/tag/v1.6.0)
- **Build và push** dùng Buildx cho `linux/arm64,linux/amd64`, đăng nhập bằng `DOCKERHUB_USER` và `DOCKERHUB_TOKEN`. Push `main` cập nhật `latest`. Push tag Git, ví dụ `v0.1.0`, cập nhật tag tương ứng cho hai image app và DB. PR build và kiểm tra mà không push.
- **Phân phối dependency Vnstock**. Target `app` là image CI xuất bản. Target `runtime` dùng image `app` để máy triển khai tự cài các dependency Vnstock từ kho chính thức, theo điều khoản gói mở rộng của `vnstock-oapi`. Xuất bản image runtime đã đóng gói dependency cần xác nhận quyền phân phối trước. [Giấy phép `vnstock-oapi`](https://github.com/vnstock-hq/vnstock-open-api/blob/main/LICENSE)

## 7. Thứ tự triển khai và nghiệm thu

1. **DB và đồng bộ**. Khởi động PostgreSQL 18 với hai extension, chạy migration và import ba sàn. Kiểm tra lần chạy lặp lại, lỗi một sàn, đồng bộ đồng thời và việc dữ liệu còn nguyên sau khi tạo lại container.
2. **Tìm kiếm**. Kiểm tra khớp mã chính xác, tìm tên có dấu hoặc không dấu, lỗi gõ, lọc theo sàn và tên không tìm thấy. Xác minh danh mục mới cập nhật xuất hiện trong cả BM25 lẫn fuzzy sau commit. Dùng `EXPLAIN` để kiểm tra kế hoạch với bộ dữ liệu đại diện.
3. **MCP và giá lịch sử**. Gọi `tools/list` và `tools/call` từ MCP client thật. Kiểm tra ngày biên, ngày nghỉ, khung intraday, đơn vị giá và cách chuyển lỗi nguồn thành lỗi tool.
4. **SVG và HTTP**. Kiểm tra link từ mạng của người nhận, nội dung SVG, tái sử dụng file, `304`, ngưỡng `429`, hết hạn và dọn cache sau restart.
5. **Đóng gói đa kiến trúc**. Smoke-test app và DB trên `arm64` và `amd64` bằng dữ liệu tổng hợp. Xác minh manifest Docker Hub, tag mặc định, tag Git và hướng dẫn build runtime cá nhân.
