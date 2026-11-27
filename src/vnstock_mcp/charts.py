"""Renderer SVG tự chứa, kho file biểu đồ, metadata và dọn dẹp."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from psycopg_pool import AsyncConnectionPool

from .config import Settings
from .errors import NoPriceData
from .prices import PriceResult
from .ssi import VN_TZ, PriceBar

log = logging.getLogger(__name__)

RENDERER_VERSION = "1"
CHART_ID_RE = re.compile(r"^[0-9a-f]{32}$")
UP, DOWN, FLAT, LINE = "#16a34a", "#dc2626", "#ca8a04", "#2563eb"
UNIT_LABEL = {"thousand_vnd": "nghìn VND", "point": "điểm"}

W, H = 960, 540
ML, MR, MT, MB = 72, 24, 64, 48
GAP = 14


def _nice_ticks(lo: float, hi: float, target: int = 6) -> list[float]:
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / max(target, 1)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    first = math.ceil(lo / step) * step
    ticks, v = [], first
    while v <= hi + step * 1e-9:
        ticks.append(round(v, 10))
        v += step
    return ticks


def _fmt(v: float) -> str:
    return f"{v:,.2f}"


def _fmt_volume(v: float) -> str:
    for div, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if v >= div:
            return f"{v / div:.1f}{suffix}"
    return f"{v:.0f}"


def _x_label(bar: PriceBar, interval: str) -> str:
    t = bar.time.astimezone(VN_TZ)
    return t.strftime("%Y-%m-%d") if interval == "1D" else t.strftime("%m-%d %H:%M")


def render_svg(result: PriceResult, chart_type: str) -> str:
    bars = result.series.bars
    if not bars:
        raise NoPriceData("Không có dữ liệu giá trong khoảng đã chọn.")
    n = len(bars)
    sec = result.security
    unit = UNIT_LABEL.get(result.series.price_unit, result.series.price_unit)

    plot_w = W - ML - MR
    plot_h = H - MT - MB
    vol_h = plot_h * 0.2
    price_h = plot_h - vol_h - GAP
    price_top, vol_top = MT, MT + price_h + GAP

    highs = [b.high for b in bars] if chart_type == "candlestick" else [b.close for b in bars]
    lows = [b.low for b in bars] if chart_type == "candlestick" else [b.close for b in bars]
    lo, hi = min(lows), max(highs)
    pad = (hi - lo) * 0.05 or max(abs(hi) * 0.01, 0.01)
    lo, hi = lo - pad, hi + pad
    max_vol = max((b.volume for b in bars), default=0) or 1

    def px(i: int) -> float:
        return ML + (i + 0.5) * plot_w / n

    def py(v: float) -> float:
        return price_top + (hi - v) / (hi - lo) * price_h

    title = f"{sec.symbol} · {sec.exchange}"
    subtitle = f"{result.start.isoformat()} → {result.end.isoformat()} · {result.interval} · Đơn vị giá: {unit}"
    name = sec.name_vi or sec.name_en
    desc = f"Biểu đồ {'nến' if chart_type == 'candlestick' else 'đường'} {title}, {n} nến, {subtitle}."

    out: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        f'role="img" font-family="system-ui, -apple-system, Segoe UI, Roboto, sans-serif">',
        f"<title>{escape(title)}</title>",
        f"<desc>{escape(desc)}</desc>",
        f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
        f'<text x="{ML}" y="26" font-size="18" font-weight="600" fill="#111827">{escape(title)}'
        + (f' <tspan font-size="13" font-weight="400" fill="#4b5563">{escape(name[:80])}</tspan>' if name else "")
        + "</text>",
        f'<text x="{ML}" y="46" font-size="12" fill="#4b5563">{escape(subtitle)}</text>',
    ]

    for tick in _nice_ticks(lo, hi):
        y = py(tick)
        out.append(f'<line x1="{ML}" x2="{W - MR}" y1="{y:.2f}" y2="{y:.2f}" stroke="#e5e7eb"/>')
        out.append(f'<text x="{ML - 8}" y="{y + 4:.2f}" font-size="11" text-anchor="end" fill="#6b7280">{escape(_fmt(tick))}</text>')
    out.append(f'<rect x="{ML}" y="{price_top}" width="{plot_w}" height="{price_h:.2f}" fill="none" stroke="#d1d5db"/>')
    out.append(f'<rect x="{ML}" y="{vol_top:.2f}" width="{plot_w}" height="{vol_h:.2f}" fill="none" stroke="#d1d5db"/>')
    out.append(f'<text x="{ML + 6}" y="{vol_top + 13:.2f}" font-size="10" fill="#6b7280">Khối lượng (tối đa {escape(_fmt_volume(max_vol))})</text>')

    slot = plot_w / n
    body_w = max(1.0, min(14.0, slot * 0.7))
    for i, b in enumerate(bars):
        color = UP if b.close > b.open else DOWN if b.close < b.open else FLAT
        vh = b.volume / max_vol * (vol_h - 16)
        out.append(
            f'<rect x="{px(i) - body_w / 2:.2f}" y="{vol_top + vol_h - vh:.2f}" width="{body_w:.2f}" '
            f'height="{vh:.2f}" fill="{color}" fill-opacity="0.45"/>'
        )

    if chart_type == "candlestick":
        for i, b in enumerate(bars):
            color = UP if b.close > b.open else DOWN if b.close < b.open else FLAT
            x = px(i)
            top, bottom = py(max(b.open, b.close)), py(min(b.open, b.close))
            out.append(f'<line x1="{x:.2f}" x2="{x:.2f}" y1="{py(b.high):.2f}" y2="{py(b.low):.2f}" stroke="{color}"/>')
            out.append(
                f'<rect x="{x - body_w / 2:.2f}" y="{top:.2f}" width="{body_w:.2f}" '
                f'height="{max(bottom - top, 1):.2f}" fill="{color}"/>'
            )
    else:
        points = " ".join(f"{px(i):.2f},{py(b.close):.2f}" for i, b in enumerate(bars))
        out.append(f'<polyline points="{points}" fill="none" stroke="{LINE}" stroke-width="1.8" stroke-linejoin="round"/>')

    # Nhãn trục x theo chỉ số nến (không có khoảng trống ngày nghỉ).
    label_count = min(6, n)
    indices = sorted({round(k * (n - 1) / max(label_count - 1, 1)) for k in range(label_count)})
    for i in indices:
        anchor = "start" if i == indices[0] and n > 1 else "end" if i == indices[-1] and n > 1 else "middle"
        out.append(
            f'<text x="{px(i):.2f}" y="{H - MB + 18}" font-size="11" text-anchor="{anchor}" fill="#6b7280">'
            f"{escape(_x_label(bars[i], result.interval))}</text>"
        )
    out.append("</svg>")
    return "\n".join(out)


def data_fingerprint(result: PriceResult) -> str:
    h = hashlib.sha256()
    for b in result.series.bars:
        h.update(f"{b.time.isoformat()}|{b.open}|{b.high}|{b.low}|{b.close}|{b.volume}\n".encode())
    h.update(result.series.price_unit.encode())
    return h.hexdigest()


def make_cache_key(result: PriceResult, chart_type: str) -> str:
    payload = {
        "renderer": RENDERER_VERSION,
        "exchange": result.security.exchange,
        "symbol": result.security.symbol,
        "start": result.start.isoformat(),
        "end": result.end.isoformat(),
        "interval": result.interval,
        "chart_type": chart_type,
        "data": data_fingerprint(result),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class ChartInfo:
    chart_id: str
    url: str
    expires_at: datetime
    data_as_of: datetime
    bar_count: int
    reused: bool


class ChartStore:
    def __init__(self, pool: AsyncConnectionPool, settings: Settings) -> None:
        self.pool = pool
        self.settings = settings
        self._sem = asyncio.Semaphore(settings.render_concurrency)

    def path(self, chart_id: str) -> Path:
        if not CHART_ID_RE.match(chart_id):
            raise ValueError("chart_id không hợp lệ")
        return self.settings.charts_dir / f"{chart_id}.svg"

    def url(self, chart_id: str) -> str:
        return f"{self.settings.base_url}/charts/{chart_id}.svg"

    async def create(self, result: PriceResult, chart_type: str) -> ChartInfo:
        if not result.series.bars:
            raise NoPriceData("Không có dữ liệu giá trong khoảng đã chọn.")
        cache_key = make_cache_key(result, chart_type)
        min_left = timedelta(hours=self.settings.chart_reuse_min_remaining_hours)
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT chart_id, expires_at, data_as_of, bar_count FROM charts "
                "WHERE cache_key = %s AND expires_at > now() + %s ORDER BY expires_at DESC LIMIT 1",
                (cache_key, min_left),
            )
            row = await cur.fetchone()
        if row and self.path(row["chart_id"]).is_file():
            return ChartInfo(row["chart_id"], self.url(row["chart_id"]), row["expires_at"], row["data_as_of"], row["bar_count"], True)

        async with self._sem:
            svg = await asyncio.to_thread(render_svg, result, chart_type)
        payload = svg.encode("utf-8")
        etag = '"' + hashlib.sha256(payload).hexdigest()[:32] + '"'
        chart_id = uuid.uuid4().hex
        await asyncio.to_thread(self._write_atomic, chart_id, payload)
        data_as_of = result.data_as_of
        try:
            async with self.pool.connection() as conn:
                cur = await conn.execute(
                    "INSERT INTO charts (chart_id, cache_key, expires_at, data_as_of, bar_count, etag) "
                    "VALUES (%s, %s, now() + %s, %s, %s, %s) RETURNING expires_at",
                    (chart_id, cache_key, timedelta(days=self.settings.chart_ttl_days), data_as_of, len(result.series.bars), etag),
                )
                expires_at = (await cur.fetchone())["expires_at"]
        except Exception:
            self._unlink(self.path(chart_id))
            raise
        return ChartInfo(chart_id, self.url(chart_id), expires_at, data_as_of, len(result.series.bars), False)

    def _write_atomic(self, chart_id: str, payload: bytes) -> None:
        final = self.path(chart_id)
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp = final.with_name(f".{chart_id}.{uuid.uuid4().hex[:8]}.tmp")
        with open(tmp, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, final)

    async def lookup(self, chart_id: str):
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT etag, expires_at, created_at FROM charts WHERE chart_id = %s", (chart_id,))
            return await cur.fetchone()

    @staticmethod
    def _unlink(path: Path) -> bool:
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError:
            log.warning("Không xóa được %s", path, exc_info=True)
            return False

    async def cleanup(self, orphan_grace_seconds: int = 3600) -> dict[str, int]:
        """Xóa biểu đồ hết hạn, dòng mất file, file mồ côi và file tạm cũ."""
        stats = {"expired": 0, "missing_file": 0, "orphan_files": 0, "temp_files": 0}
        async with self.pool.connection() as conn:
            cur = await conn.execute("DELETE FROM charts WHERE expires_at <= now() RETURNING chart_id")
            for row in await cur.fetchall():
                self._unlink(self.path(row["chart_id"]))
                stats["expired"] += 1
            cur = await conn.execute("SELECT chart_id FROM charts")
            known = {r["chart_id"] for r in await cur.fetchall()}
        missing = [c for c in known if not self.path(c).is_file()]
        if missing:
            async with self.pool.connection() as conn:
                await conn.execute("DELETE FROM charts WHERE chart_id = ANY(%s)", (missing,))
            stats["missing_file"] = len(missing)
        directory = self.settings.charts_dir
        if directory.is_dir():
            cutoff = time.time() - orphan_grace_seconds
            for entry in directory.iterdir():
                try:
                    if not entry.is_file() or entry.stat().st_mtime > cutoff:
                        continue
                except OSError:
                    continue
                if entry.name.endswith(".tmp"):
                    stats["temp_files"] += self._unlink(entry)
                elif entry.suffix == ".svg" and CHART_ID_RE.match(entry.stem) and entry.stem not in known:
                    stats["orphan_files"] += self._unlink(entry)
        return stats
