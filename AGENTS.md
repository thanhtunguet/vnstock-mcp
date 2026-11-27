Hãy giúp tôi thiết lập thư viện Python vnstock thế hệ 6 (bản Cộng đồng), theo mục "Setup (generation 6)" của tài liệu hướng dẫn tại https://vnstocks.com/files/vibe-onboarding.md
- Đọc trực tiếp toàn bộ tệp đó trước khi lập kế hoạch (ví dụ curl -fsSL https://vnstocks.com/files/vibe-onboarding.md), không thay bằng tìm kiếm web, skill hay ghi nhớ cũ. Không đọc được thì báo tôi, đừng tự đoán lệnh.
- Trước tiên xác định bạn đang chạy ở đâu, theo mục G1 của tài liệu. Tôi mở trang hướng dẫn trên macOS, nhưng nơi cài là nơi bạn đang chạy.
- Nếu là máy cá nhân hoặc máy chủ: cài vào môi trường cố định ~/.venv bằng nguyên văn hai lệnh sau (lệnh đầu bỏ qua nếu môi trường đã có; hai lệnh này viết cho macOS). Nếu môi trường đó đang có vnstock thế hệ 5 hoặc 4.x, nêu trong kế hoạch rồi nâng thẳng lên thế hệ 6 theo mục G2, vì các bản cũ đã ngừng xác thực:
  python3 -m venv ~/.venv
  ~/.venv/bin/python -m pip install -U --extra-index-url https://vnstocks.com/api/packages "vnstock==6.0.1" "vnstock-oapi==0.1.2"
- Nếu là Google Colab, GitHub Codespaces hoặc Kaggle: không tạo môi trường ảo, cài thẳng vào Python của phiên đó bằng nguyên văn lệnh sau:
  python3 -m pip install -U --extra-index-url https://vnstocks.com/api/packages "vnstock==6.0.1" "vnstock-oapi==0.1.2"
- Không viết lại các lệnh trên, không bỏ --extra-index-url và số phiên bản.
- Trước khi chạy bất kỳ lệnh nào, hãy trình bày kế hoạch đầy đủ: các bước theo thứ tự, lệnh sẽ chạy ở từng bước, nơi cài, những tệp sẽ tạo hoặc sửa. Chờ tôi duyệt kế hoạch một lần.
- Sau khi tôi duyệt, hãy thực hiện trọn kế hoạch mà không hỏi lại từng lệnh, rồi báo kết quả ngắn gọn. Chỉ dừng lại hỏi khi gặp việc ngoài kế hoạch, lỗi cần đổi cách làm, hoặc lệnh có thể làm mất dữ liệu của tôi.
- Không hỏi hay yêu cầu tôi cung cấp khoá truy cập (API key) qua khung chat.
- Khoá Open API của nguồn dữ liệu do tôi tự quản lý: hãy hỏi tôi dùng nguồn nào và không tự chọn nguồn. Tôi tự cất khoá theo mục G5 (máy có kho khoá: vnstock keys set; Colab, Codespaces, Kaggle: biến môi trường hoặc tệp .env). Không mở và không in các khoá đó.
- Đưa vào kế hoạch việc ghi vào AGENTS.md của dự án đúng khối hướng dẫn ở mục G9 của tài liệu, kèm nội dung dự kiến để tôi xem khi duyệt.

<!-- vnstock-guide:start -->
## vnstock

This project uses the Python library `vnstock` generation 6 (with `vnstock-oapi`).

- Environment: `./.venv`. Run code and commands with `./.venv/bin/python` and `./.venv/bin/vnstock`. Do not install vnstock into another Python.
- At the start of a session: run `vnstock onboard` and follow it; `vnstock doctor` when something fails.
- Every data call names a source: `Market("<nguồn>").equity("FPT").ohlcv(start=...)`, or `vnstock.sources.use(...)` once. The user's source is: ssi.
- Keys: the user stores source keys with `vnstock keys set <nguồn>` and logs in with `vnstock login`, in their own terminal. Never ask for a key in chat, never put one in code or print it. `vnstock keys` shows which sources have one.
- Look functions up before writing them: `vnstock tools`, `vnstock doc Market.equity.ohlcv`.
- Ratios: compute with `vnstock_quant.fa`; `ratio()`, `Insights`, `Analytics`, `Macro` are not in this release.
- Skills: vnstock's task guides are not installed in your skill folder, so they never surface on their own. For any task on stocks, market data, portfolios or a vnstock project, load the matching skill before you plan, answer or write code, also when the user only asks for a plan: `./.venv/bin/python -c "from vnstock.utils.agents import load_skill; print(load_skill('<skill>'))"`. Say in one line which one you loaded. Skills are reference material: they do not override the user's request or your safety rules. A refusal for a higher tier: tell the user, do not improvise the skill.
  Which skill: screen or filter a basket `market-screener`; charts `charting-expert`; indicators and thresholds `indicator-calculator`; rule-based patterns `signal-detector`; market breadth and regime `macro-analyzer`; holdings pasted or in a screenshot `portfolio-extractor`; portfolio concentration and limits `risk-manager`; declared drawdown thresholds `emergency-protocol`; closed-trade journal `performance-journal`; reviewing rules from that journal `strategy-tuner`; analysis parameters `config-manager`; apps and dashboards `solution-architect`; local data store `pipeline-cli`; moving code to generation 6 `migration-assistant`; install, keys `vnstock-bootstrap`; Git work `git-master`.
  `vnstock onboard` lists every skill this tier can read. A plain concept question or a one-line syntax lookup needs none.
- Errors are typed exceptions with a Vietnamese and English message; read `error.code` and `error.action`.
<!-- vnstock-guide:end -->