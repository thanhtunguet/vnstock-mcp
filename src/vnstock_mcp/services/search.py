"""Tìm mã: khớp chính xác, tiền tố, BM25 (pg_textsearch) và fuzzy (pg_trgm), hợp nhất bằng RRF có trọng số."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from psycopg_pool import AsyncConnectionPool

from vnstock_mcp.core.config import Settings
from vnstock_mcp.core.errors import CatalogUnavailable, InvalidInput, UnsupportedMarket
from vnstock_mcp.core.flags import market_enabled
from vnstock_mcp.core.markets import MARKETS
from vnstock_mcp.core.normalize import adjacent_swaps, escape_like, looks_like_symbol, normalize_symbol, normalize_text
from vnstock_mcp.services.sync import last_sync_success

BM25_INDEX = "securities_search_bm25_idx"
_COLUMNS = "exchange, symbol, name_vi, name_en, instrument_type"
MATCH_ORDER = ("exact", "prefix", "bm25", "fuzzy")


@dataclass
class Hit:
    exchange: str | None
    symbol: str
    name_vi: str
    name_en: str
    instrument_type: str
    market: str = "vn_equity"
    venue: str | None = None
    quote_currency: str = "VND"
    matched_by: set[str] = field(default_factory=set)

    @property
    def key(self) -> tuple[str, str]:
        return (self.exchange or "", self.symbol)


def _hit(row: dict[str, Any]) -> Hit:
    return Hit(row["exchange"], row["symbol"], row["name_vi"], row["name_en"], row["instrument_type"])


def rrf_order(
    bm25_keys: list[tuple[str, str]],
    fuzzy_keys: list[tuple[str, str]],
    *,
    k: int,
    w_bm25: float,
    w_fuzzy: float,
) -> list[tuple[str, str]]:
    """Reciprocal Rank Fusion có trọng số; bằng điểm thì sắp theo (symbol, exchange)."""
    scores: dict[tuple[str, str], float] = {}
    for rank, key in enumerate(bm25_keys, start=1):
        scores[key] = scores.get(key, 0.0) + w_bm25 / (k + rank)
    for rank, key in enumerate(fuzzy_keys, start=1):
        scores[key] = scores.get(key, 0.0) + w_fuzzy / (k + rank)
    return sorted(scores, key=lambda key: (-scores[key], key[1], key[0]))


class SearchService:
    def __init__(self, pool: AsyncConnectionPool, settings: Settings) -> None:
        self.pool = pool
        self.settings = settings

    async def search(
        self,
        query: str,
        *,
        exchange: str | None = None,
        instrument_type: str | None = None,
        limit: int = 20,
        market: str = "vn_equity",
    ) -> tuple[list[Hit], Any]:
        if market != "vn_equity":
            if market not in MARKETS or not await market_enabled(self.pool, market):
                raise UnsupportedMarket(f"Thị trường '{market}' chưa được bật.", details={"market": market})
            q = normalize_text(query)
            if q in {"xau", "xau usd", "gold", "vang", "vang giao ngay", "vang the gioi"}:
                hit = Hit(None, "XAU", "Vàng giao ngay", "Gold spot", "commodity", "global_commodity", "OTC", "USD", {"exact"})
                return [hit], await last_sync_success(self.pool)
            return [], await last_sync_success(self.pool)
        qs = normalize_symbol(query)
        qn = normalize_text(query)
        if not qs and not qn:
            raise InvalidInput("Từ khóa tìm kiếm trống hoặc chỉ gồm ký tự đặc biệt.")
        s = self.settings
        cand = max(s.search_candidates, limit * 2)
        filters = (
            "is_active AND (%(exchange)s::text IS NULL OR exchange = %(exchange)s) "
            "AND (%(itype)s::text IS NULL OR instrument_type = %(itype)s)"
        )
        base = {"exchange": exchange, "itype": instrument_type, "cand": cand, "qs": qs, "qn": qn}

        synced_at = await last_sync_success(self.pool)
        if synced_at is None:
            raise CatalogUnavailable("Danh mục chứng khoán chưa được đồng bộ lần nào.")

        exact: list[Hit] = []
        prefix: list[Hit] = []
        bm25: list[Hit] = []
        fuzzy: list[Hit] = []

        compact_len = len(qn.replace(" ", ""))
        async with self.pool.connection() as conn:
            async with conn.transaction():
                await conn.execute(
                    "SELECT set_config('pg_trgm.word_similarity_threshold', %s, true), "
                    "set_config('pg_trgm.similarity_threshold', %s, true)",
                    (str(s.trgm_word_similarity), str(s.trgm_similarity)),
                )
                if qs:
                    cur = await conn.execute(
                        f"SELECT {_COLUMNS} FROM securities WHERE {filters} AND symbol_norm = %(qs)s "
                        "ORDER BY symbol, exchange LIMIT %(cand)s",
                        base,
                    )
                    exact = [_hit(r) for r in await cur.fetchall()]
                    cur = await conn.execute(
                        f"SELECT {_COLUMNS} FROM securities WHERE {filters} AND symbol_norm <> %(qs)s "
                        "AND symbol_norm LIKE %(prefix)s ESCAPE '\\' "
                        "ORDER BY length(symbol_norm), symbol, exchange LIMIT %(cand)s",
                        {**base, "prefix": escape_like(qs) + "%"},
                    )
                    prefix = [_hit(r) for r in await cur.fetchall()]
                if qn:
                    cur = await conn.execute(
                        f"SELECT {_COLUMNS}, search_text_norm <@> to_bm25query(%(qn)s, '{BM25_INDEX}') AS score "
                        f"FROM securities WHERE {filters} ORDER BY score ASC LIMIT %(cand)s",
                        base,
                    )
                    # Điểm BM25 của extension là số âm; chỉ giữ ứng viên thật sự khớp từ khóa.
                    bm25 = [_hit(r) for r in await cur.fetchall() if r["score"] < 0]
                if compact_len >= 3:
                    fuzzy = await self._fuzzy(conn, filters, base, qs, qn)

        return self._merge(exact, prefix, bm25, fuzzy, limit), synced_at

    async def _fuzzy(self, conn, filters: str, base: dict[str, Any], qs: str, qn: str) -> list[Hit]:
        scored: dict[tuple[str, str], tuple[float, Hit]] = {}
        # Truy vấn giống mã: thử hoán đổi hai ký tự liền kề bằng B-tree, ví dụ FTP → FPT.
        if looks_like_symbol(qs):
            swaps = adjacent_swaps(qs)
            if swaps:
                cur = await conn.execute(
                    f"SELECT {_COLUMNS} FROM securities WHERE {filters} AND symbol_norm = ANY(%(swaps)s)",
                    {**base, "swaps": swaps},
                )
                for row in await cur.fetchall():
                    hit = _hit(row)
                    scored[hit.key] = (1.0, hit)
        # %% là toán tử pg_trgm (psycopg escape): `<%` word_similarity, `%` similarity; dùng được GIN để chọn ứng viên.
        # word_similarity một mình bão hòa (hàng chục tên chứa cùng cụm từ cùng đạt điểm tối đa và chỉ còn thứ tự
        # chữ cái phân định), nên điểm xếp hạng lấy trung bình với similarity cả chuỗi để phạt tên dài lạc đề.
        cur = await conn.execute(
            f"""
            SELECT {_COLUMNS},
                   GREATEST((word_similarity(%(qn)s, name_vi_norm) + similarity(%(qn)s, name_vi_norm)) / 2,
                            (word_similarity(%(qn)s, name_en_norm) + similarity(%(qn)s, name_en_norm)) / 2,
                            similarity(symbol_norm, %(qs)s)) AS score
            FROM securities
            WHERE {filters}
              AND (%(qn)s <%% name_vi_norm OR %(qn)s <%% name_en_norm OR symbol_norm %% %(qs)s)
            ORDER BY score DESC, symbol, exchange
            LIMIT %(cand)s
            """,
            base,
        )
        for row in await cur.fetchall():
            hit = _hit(row)
            if hit.key not in scored:
                scored[hit.key] = (float(row["score"]), hit)
        ordered = sorted(scored.values(), key=lambda t: (-t[0], t[1].symbol, t[1].exchange))
        return [hit for _, hit in ordered[: base["cand"]]]

    def _merge(self, exact: list[Hit], prefix: list[Hit], bm25: list[Hit], fuzzy: list[Hit], limit: int) -> list[Hit]:
        s = self.settings
        hits: dict[tuple[str, str], Hit] = {}

        def add(items: list[Hit], tag: str) -> None:
            for item in items:
                hits.setdefault(item.key, item).matched_by.add(tag)

        add(exact, "exact")
        add(prefix, "prefix")
        add(bm25, "bm25")
        add(fuzzy, "fuzzy")

        ordered: list[Hit] = [*exact, *prefix]
        seen = {h.key for h in ordered}
        fused = rrf_order(
            [h.key for h in bm25], [h.key for h in fuzzy], k=s.rrf_k, w_bm25=s.rrf_weight_bm25, w_fuzzy=s.rrf_weight_fuzzy
        )
        ordered.extend(hits[key] for key in fused if key not in seen)
        return [hits[h.key] for h in ordered][:limit]


def matched_by_list(hit: Hit) -> list[str]:
    return [tag for tag in MATCH_ORDER if tag in hit.matched_by]
