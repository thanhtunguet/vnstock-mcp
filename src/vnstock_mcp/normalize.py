"""Chuẩn hóa văn bản và mã dùng chung cho đồng bộ và tìm kiếm."""

from __future__ import annotations

import re
import unicodedata

_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_SPACES = re.compile(r"\s+")
_SYMBOL_ALLOWED = re.compile(r"[^A-Z0-9 ._\-]")


def normalize_text(value: str | None) -> str:
    """Unicode NFD, case-fold, bỏ dấu, `đ` → `d`, ký tự không phải chữ/số thành khoảng trắng."""
    if not value:
        return ""
    text = unicodedata.normalize("NFKD", value.casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("đ", "d")
    return _NON_ALNUM.sub(" ", text).strip()


def normalize_symbol(value: str | None) -> str:
    """Mã chuẩn hóa: chữ hoa, giữ chữ/số và `. _ -`, gom khoảng trắng. Không bỏ dấu để không đổi nghĩa mã."""
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value).upper()
    text = _SYMBOL_ALLOWED.sub("", text)
    return _SPACES.sub(" ", text).strip()


def adjacent_swaps(symbol: str) -> list[str]:
    """Các biến thể hoán đổi hai ký tự liền kề (khác nhau), ví dụ FTP → TFP, FPT."""
    out: list[str] = []
    for i in range(len(symbol) - 1):
        if symbol[i] == symbol[i + 1]:
            continue
        swapped = symbol[:i] + symbol[i + 1] + symbol[i] + symbol[i + 2 :]
        if swapped != symbol and swapped not in out:
            out.append(swapped)
    return out


def looks_like_symbol(value: str) -> bool:
    return bool(value) and len(value) <= 12 and re.fullmatch(r"[A-Z0-9]+", value) is not None


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
