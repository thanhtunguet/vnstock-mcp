import pytest

from vnstock_mcp.core.normalize import adjacent_swaps, escape_like, looks_like_symbol, normalize_symbol, normalize_text


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Ngân hàng TMCP Ngoại thương Việt Nam", "ngan hang tmcp ngoai thuong viet nam"),
        ("Đầu tư & Phát triển (ĐTPT)", "dau tu phat trien dtpt"),
        ("  Vietcombank\t-  VCB ", "vietcombank vcb"),
        ("ＦＰＴ", "fpt"),
        ("", ""),
        (None, ""),
    ],
)
def test_normalize_text(raw, expected):
    assert normalize_text(raw) == expected


def test_normalize_text_same_for_accented_and_plain():
    assert normalize_text("Ngoại thương") == normalize_text("NGOAI THUONG")


@pytest.mark.parametrize(
    "raw,expected",
    [("fpt", "FPT"), (" vn50  growth ", "VN50 GROWTH"), ("FPT!", "FPT"), ("c-fpt_1.2", "C-FPT_1.2"), (None, "")],
)
def test_normalize_symbol(raw, expected):
    assert normalize_symbol(raw) == expected


def test_adjacent_swaps():
    assert "FPT" in adjacent_swaps("FTP")
    assert adjacent_swaps("AAA") == []
    assert len(set(adjacent_swaps("ABCD"))) == 3


def test_looks_like_symbol_and_escape():
    assert looks_like_symbol("FPT") and not looks_like_symbol("NGAN HANG")
    assert escape_like("A_B%") == "A\\_B\\%"
