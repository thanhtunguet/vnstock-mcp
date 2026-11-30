"""Market specifications shared by services and adapters."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MarketSpec:
    code: str
    name_vi: str
    name_en: str
    timezone: str
    currency: str
    venues: tuple[str, ...]


MARKETS: dict[str, MarketSpec] = {
    "vn_equity": MarketSpec(
        code="vn_equity",
        name_vi="Chứng khoán Việt Nam",
        name_en="Vietnam equity",
        timezone="Asia/Ho_Chi_Minh",
        currency="VND",
        venues=("HOSE", "HNX", "UPCOM"),
    ),
    "global_commodity": MarketSpec(
        code="global_commodity",
        name_vi="Hàng hóa toàn cầu",
        name_en="Global commodity",
        timezone="America/New_York",
        currency="USD",
        venues=("OTC",),
    ),
}


def get_market(code: str) -> MarketSpec:
    try:
        return MARKETS[code]
    except KeyError as exc:
        raise KeyError(f"Market không được hỗ trợ: {code}") from exc
