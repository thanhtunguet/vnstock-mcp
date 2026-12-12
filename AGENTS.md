# VNStock

- **Python** — 3.10.22 trong `./.venv`. `mise.toml` khai báo Python 3.10. Dùng `./.venv/bin/python` và `./.venv/bin/vnstock`.
- **Thư viện** — `vnstock==6.0.1` (thế hệ 6) và `vnstock-oapi==0.1.2`.
- **Nguồn dữ liệu** — SSI FastConnect. Chỉ định nguồn `ssi` khi gọi API dữ liệu.

## Lưu ý của dự án

- Chạy từ thư mục gốc của workspace để `vnstock-oapi` tự nạp `SSI_API_KEY` và `SSI_API_SECRET` từ `.env`. Xem tên biến trong `.env.example`. Git bỏ qua `.env` và `./.venv`.
- Kết nối SSI đã được xác minh bằng API danh sách chứng khoán. Báo cáo tài chính cần nguồn hỗ trợ tuyến tương ứng.
- Hai lệnh `vnstock` và `vnstock-oapi` trong `./.venv/bin` dùng đường dẫn tuyệt đối tới Python của workspace. Kiểm tra dòng shebang nếu di chuyển workspace.

## MCP server

Cài đặt, triển khai và danh sách tool: xem `README.md`. Thiết kế: `docs/plans/vnstock-mcp-server.md`.

- Mã nguồn ở `src/vnstock_mcp/` (`infra/ssi.py` là adapter SSI, `sources/fhsc.py` là adapter FHSC; chỉ hai module này được import `vnstock`/`vnstock_oapi`, import lười; `sources/router.py` chọn nguồn theo `(market, capability)`; `core/markets.py`, `core/flags.py`, `services/resample.py`; `sync.py`, `search.py`, `prices.py`, `charts.py`, `mcp_server.py`, `app.py`; công cụ đầu tư: `market_calendar.py` + `market_calendar_data.py`, `quotes.py`, `corporate_actions.py`, `market_overview.py`, `indicators.py` + `indicator_service.py`, `cache.py`, `price_models.py`; auth MCP: `api/auth.py` + `services/api_keys.py`, CLI `keys`). Migration Alembic nằm trong `src/vnstock_mcp/migrations/` (head `0003` = bảng `api_keys`).
- Unit test: `./.venv/bin/python -m pytest -q`. Test tích hợp tự bỏ qua nếu thiếu `TEST_DATABASE_URL` (PostgreSQL 18 có `pg_textsearch`; xem README).
- Docker daemon có thể đang trỏ tới máy từ xa (`docker context ls`). Kiểm tra context trước khi build hoặc chạy container, và không đưa khóa SSI thật vào máy từ xa.
- Chạy ứng dụng ngoài Docker cần `DATABASE_URL`, `MIGRATION_DATABASE_URL`, `CHARTS_DIR` và `PUBLIC_BASE_URL` (xem `.env.example`).
- Đổi công thức xếp hạng tìm kiếm phải kiểm tra lại trên danh mục SSI thật, không chỉ fixture: `word_similarity` bão hòa với tên chứa cùng cụm từ nên điểm fuzzy phải trộn thêm `similarity`.
- Cấu trúc phản hồi và đơn vị SSI (giá VND ở nguồn, `corporateActions` lọc theo ngày không hưởng quyền, 429 khi gọi song song): `docs/plans/ssi-data-fields.md`. Lịch nghỉ lễ chỉ có năm 2026; thêm 2027 vào `market_calendar_data.py` khi HOSE công bố. Kế hoạch đợt công cụ đầu tư: `docs/plans/agent-investing-tools.md`.
- Nhiều thị trường: kế hoạch và trạng thái ở `docs/plans/multi-market-multi-source.md`; vàng (`global_commodity`) tắt mặc định bằng cờ `market.<code>.enabled` (cờ trong DB thắng env; đặt bằng `vnstock-mcp flags set`). Mới có migration expand `0002`; `instruments`/`instrument_sources` chưa được code dùng, danh mục vẫn là `securities`. FHSC chỉ nhận khung `1D` (`1W`/`1M` do server gộp), dữ liệu: `docs/plans/fhsc-data-fields.md`.
- Biểu đồ PNG: `services/charts.py` vẽ SVG rồi chuyển bằng `resvg-py` (vnstock không vẽ ảnh). Định dạng chỉ nằm ở đuôi file `<chart_id>.svg|png`, không có cột trong DB. resvg bỏ chữ lặng lẽ nếu thiếu font, nên Dockerfile cài `fonts-dejavu-core` và `FONT_FAMILY` liệt kê font dự phòng; đổi font phải render thử PNG có dấu tiếng Việt.
- Image `app` xuất bản không được chứa `vnstock`/`vnstock-oapi` (giấy phép riêng); chỉ target `runtime` cài chúng.

<!-- gitnexus:start -->
# GitNexus — Code Intelligence

This project is indexed by GitNexus as **vnstock-mcp** (1661 symbols, 3298 relationships, 118 execution flows).

> Index stale? Run `node .gitnexus/run.cjs analyze --index-only` from the project root — it auto-selects an available runner. No `.gitnexus/run.cjs` yet? Bootstrap with `npx`, `bunx`, or `pnpm dlx` — e.g. `bunx gitnexus@latest analyze` (npm 11 npx crash; #1939).

## Always Do

- **MUST run impact before editing.** Use `impact({target: "symbolName", direction: "upstream"})` or `node .gitnexus/run.cjs impact "symbolName" --direction upstream --repo .`; report callers, processes, and risk. Never substitute grep for graph analysis.
- **MUST analyze graph changes before committing.** Use `detect_changes({scope: "all"})` (MCP) or `node .gitnexus/run.cjs detect-changes --scope all --repo .` (CLI fallback). `partial: true` or `truncated: true` is not a clean check — a zero means unseen, not unaffected; re-run it. For regression review: `detect_changes({scope: "compare", base_ref: "main"})` or `node .gitnexus/run.cjs detect-changes --scope compare --base-ref "main" --repo .`.
- MUST warn on HIGH/CRITICAL `risk` pre-edit; never use `riskSharedAxes` to waive a HIGH/CRITICAL `risk` warning. Compare File/symbol: MCP File omits axes; Graph-RAG expands File.
- **MUST treat `risk: UNKNOWN` as unresolved, not as low.** An empty caller set is not evidence the symbol is unused — it can also mean the callers are not resolvable by the index (plain-object property access, dynamic dispatch, cross-language calls). `impact` pairs `UNKNOWN` with a `riskNote` saying so. Confirm with a text search before treating the symbol as safe to change or delete; do not proceed on the strength of a zero.
- **MUST use `query({search_query: "concept"})` for concepts/flows, `context({name: "symbolName"})` for a named symbol, or `impact` for blast radius, on read-only callers, dependencies, imports, or execution flow.** Graph first; text search only for empty/`UNKNOWN`/literals.
- For security review, `explain({target: "fileOrSymbol"})` lists taint findings (source→sink flows; needs `analyze --pdg`).

## Never Do

- NEVER edit a function, class, or method before MCP/CLI impact analysis.
- NEVER ignore HIGH or CRITICAL risk warnings from impact analysis, and never read `UNKNOWN` as an all-clear — it means the walk could not answer, which is the one verdict that requires confirming by other means.
- NEVER rename symbols with find-and-replace — use `rename` which understands the call graph.
- NEVER commit before MCP/CLI graph change analysis.

## Resources

| Resource | Use for |
| --- | --- |
| `gitnexus://repo/vnstock-mcp/context` | Codebase overview, check index freshness |
| `gitnexus://repo/vnstock-mcp/clusters` | All functional areas |
| `gitnexus://repo/vnstock-mcp/processes` | All execution flows |
| `gitnexus://repo/vnstock-mcp/process/{name}` | Step-by-step execution trace |

## CLI

| Task | Read this skill file |
| --- | --- |
| Understand architecture / "How does X work?" | `.claude/skills/gitnexus-exploring/SKILL.md` |
| Blast radius / "What breaks if I change X?" | `.claude/skills/gitnexus-impact-analysis/SKILL.md` |
| Trace bugs / "Why is X failing?" | `.claude/skills/gitnexus-debugging/SKILL.md` |
| Rename / extract / split / refactor | `.claude/skills/gitnexus-refactoring/SKILL.md` |
| Tools, resources, schema reference | `.claude/skills/gitnexus-guide/SKILL.md` |
| Index, status, clean, wiki CLI commands | `.claude/skills/gitnexus-cli/SKILL.md` |

<!-- gitnexus:end -->
