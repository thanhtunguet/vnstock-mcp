# VNStock

- **Python** — 3.10.22 trong `./.venv`. `mise.toml` khai báo Python 3.10. Dùng `./.venv/bin/python` và `./.venv/bin/vnstock`.
- **Thư viện** — `vnstock==6.0.1` (thế hệ 6) và `vnstock-oapi==0.1.2`.
- **Nguồn dữ liệu** — SSI FastConnect. Chỉ định nguồn `ssi` khi gọi API dữ liệu.

## Lưu ý của dự án

- Chạy từ thư mục gốc của workspace để `vnstock-oapi` tự nạp `SSI_API_KEY` và `SSI_API_SECRET` từ `.env`. Xem tên biến trong `.env.example`. Git bỏ qua `.env` và `./.venv`.
- Kết nối SSI đã được xác minh bằng API danh sách chứng khoán. Báo cáo tài chính cần nguồn hỗ trợ tuyến tương ứng.
- Hai lệnh `vnstock` và `vnstock-oapi` trong `./.venv/bin` dùng đường dẫn tuyệt đối tới Python của workspace. Kiểm tra dòng shebang nếu di chuyển workspace.
