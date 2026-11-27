"""Dữ liệu lịch thị trường: ngày nghỉ giao dịch theo năm và lịch phiên theo sàn.

Toàn bộ quy chế đổi theo thời gian (giờ phiên, ngày nghỉ) nằm ở file này để sửa một chỗ.
Mỗi năm cần một người cập nhật `HOLIDAYS` khi HOSE/HNX công bố lịch nghỉ (thường vào tháng 12 của năm trước).
Không tự suy ngày nghỉ từ âm lịch; năm chưa có thông báo chính thức thì để trống, không đoán.
"""

from __future__ import annotations

from datetime import date, time
from typing import NamedTuple


class Window(NamedTuple):
    """Một khung giờ liên tiếp của phiên: [start, end), giờ Việt Nam."""

    start: time
    end: time
    phase: str


# Ngày nghỉ giao dịch (HOSE và HNX nghỉ trùng ngày). Ngày làm bù vào thứ Bảy không tổ chức giao dịch,
# nên không cần khai báo (cuối tuần luôn là ngày không giao dịch).
HOLIDAYS: dict[int, list[tuple[date, str]]] = {
    # Năm 2026: HOSE, Thông báo 2294/TB-SGDHCM ngày 09/12/2025 về lịch nghỉ giao dịch năm 2026
    #   (bản đăng lại: https://www.phs.vn/tin-tuc/hose-thong-bao-lich-nghi-giao-dich-nam-2026/6350507
    #    và https://luatvietnam.vn/chung-khoan/thong-bao-2294-tb-sgdhcm-2025-cong-bo-lich-nghi-giao-dich-nam-2026-421232-d6.html).
    #   Tết Dương lịch được HOSE cập nhật ngày 25/12/2025 từ 1 ngày thành 2 ngày (01-02/01/2026, làm bù thứ Bảy 10/01 không giao dịch):
    #   https://vietstock.vn/2025/12/hose-thong-bao-ve-viec-cap-nhat-lich-nghi-giao-dich-tet-duong-lich-nam-2026-830-1384826.htm
    #   Ngày Văn hóa Việt Nam 24/11/2026 do HOSE (11/11/2026) và HNX (10/11/2026) bổ sung:
    #   https://markettimes.vn/chung-khoan-viet-nam-se-nghi-giao-dich-mot-ngay-trong-thang-11-134262.html
    #   HNX công bố lịch nghỉ trùng từng ngày với HOSE (theo các nguồn tổng hợp trên); chưa đối chiếu được văn bản gốc của HNX.
    #   Lịch gốc ở hsx.vn/hnx.vn; các đường dẫn trên là bản đăng lại vì chưa lấy được văn bản gốc.
    2026: [
        (date(2026, 1, 1), "Tết Dương lịch"),
        (date(2026, 1, 2), "Tết Dương lịch (nghỉ bổ sung, làm bù thứ Bảy 10/01 không giao dịch)"),
        (date(2026, 2, 16), "Tết Nguyên đán"),
        (date(2026, 2, 17), "Tết Nguyên đán"),
        (date(2026, 2, 18), "Tết Nguyên đán"),
        (date(2026, 2, 19), "Tết Nguyên đán"),
        (date(2026, 2, 20), "Tết Nguyên đán"),
        (date(2026, 4, 27), "Giỗ Tổ Hùng Vương (nghỉ bù)"),
        (date(2026, 4, 30), "Ngày Giải phóng miền Nam"),
        (date(2026, 5, 1), "Quốc tế Lao động"),
        (date(2026, 8, 31), "Quốc khánh (hoán đổi, làm bù thứ Bảy 22/08 không giao dịch)"),
        (date(2026, 9, 1), "Quốc khánh"),
        (date(2026, 9, 2), "Quốc khánh"),
        (date(2026, 11, 24), "Ngày Văn hóa Việt Nam"),
    ],
    # Năm 2027: chưa có thông báo của HOSE/HNX tại thời điểm viết (11/2026), nên chưa khai báo.
    # Thêm khi có thông báo; `calendar_covered_until()` sẽ tự theo năm muộn nhất có dữ liệu.
}

# Lịch phiên theo sàn (giờ Việt Nam), áp dụng ngày giao dịch. Đối chiếu với hệ thống KRX (vận hành từ 05/05/2025):
#   - HOSE: ATO 09:00-09:15, liên tục 09:15-11:30 và 13:00-14:30, ATC 14:30-14:45, sau đó chỉ còn giao dịch thỏa thuận đến 15:00.
#   - HNX: khớp liên tục từ 09:00 (không có ATO), ATC 14:30-14:45, khớp lệnh sau giờ (PLO) 14:45-15:00.
#   - UPCoM: khớp liên tục 09:00-11:30 và 13:00-15:00, không có ATO/ATC.
# Nguồn đối chiếu: https://cafef.vn/lich-giao-dich-chung-khoan-viet-nam-nhung-khung-gio-phai-thuoc-188250831225641617.chn ,
# https://www.dsc.com.vn/kien-thuc/gio-giao-dich-chung-khoan-viet-nam , https://help.tcbs.com.vn/quy-dinh-giao-dich-chung-khoan-tai-hnx-krx/
# Giao dịch thỏa thuận thực tế còn diễn ra cả trong các khung khớp lệnh; ở đây `put_through` chỉ là khung sau ATC của HOSE.
SESSION_SCHEDULE: dict[str, tuple[Window, ...]] = {
    "HOSE": (
        Window(time(9, 0), time(9, 15), "ato"),
        Window(time(9, 15), time(11, 30), "continuous"),
        Window(time(11, 30), time(13, 0), "lunch_break"),
        Window(time(13, 0), time(14, 30), "continuous"),
        Window(time(14, 30), time(14, 45), "atc"),
        Window(time(14, 45), time(15, 0), "put_through"),
    ),
    "HNX": (
        Window(time(9, 0), time(11, 30), "continuous"),
        Window(time(11, 30), time(13, 0), "lunch_break"),
        Window(time(13, 0), time(14, 30), "continuous"),
        Window(time(14, 30), time(14, 45), "atc"),
        Window(time(14, 45), time(15, 0), "post_close"),
    ),
    "UPCOM": (
        Window(time(9, 0), time(11, 30), "continuous"),
        Window(time(11, 30), time(13, 0), "lunch_break"),
        Window(time(13, 0), time(15, 0), "continuous"),
    ),
}
