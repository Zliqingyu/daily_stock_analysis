# -*- coding: utf-8 -*-
"""Advisory rule helpers: 退出缓冲 + 大盘闸门标注.

两件事，都只影响“建议/标注”，不执行下单：

1. 退出缓冲 ``EXIT_BUFFER_RATIO = 0.98``：沿用原有买卖建议规则，但对
   “跌破关键均线/支撑”的退出确认留 2% 缓冲——收盘跌破 ``MA20 × 0.98``
   才视为有效破位（盘中触及不算）。
2. 大盘闸门：沪深300 收盘价 vs MA60，仅作为报告/执行清单里的一行标注，
   **不拦截、不修改任何买入/卖出建议**。
"""

from __future__ import annotations

import json
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

EXIT_BUFFER_RATIO = 0.98
GATE_MA_WINDOW = 60
GATE_INDEX_NAME = "沪深300"

_DEFAULT_CACHE_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "market_gate.json"
)

EXIT_BUFFER_PROMPT_RULE = (
    "- 退出/减仓沿用上述原规则，但跌破关键均线（如 MA20）确认退出时保留 2% 缓冲："
    "以收盘价为准，需收盘低于 MA20×0.98 才算有效破位；未破缓冲前维持原建议；买入判断规则不变。"
)


def exit_buffer_level(level: float, ratio: float = EXIT_BUFFER_RATIO) -> float:
    """MA20×0.98 的展示价位（两位小数，仅用于展示/标注）。"""
    return round(float(level) * ratio, 2)


def buffered_break(
    close: float, level: float, ratio: float = EXIT_BUFFER_RATIO
) -> bool:
    """收盘价是否有效跌破缓冲后的关键位（close < level × ratio）。"""
    try:
        lvl = float(level)
        px = float(close)
    except (TypeError, ValueError):
        return False
    if lvl <= 0:
        return False
    return px < lvl * ratio


def compute_market_gate(
    closes: Sequence[float],
    *,
    window: int = GATE_MA_WINDOW,
    as_of: str = "",
) -> Dict[str, Any]:
    """Compute CSI300 close vs MA60. Returns a dict with ``annotation``."""
    vals = []
    for value in closes or []:
        try:
            vals.append(float(value))
        except (TypeError, ValueError):
            continue
    vals = vals[-int(window):]
    if len(vals) < int(window):
        return {
            "available": False,
            "index": GATE_INDEX_NAME,
            "window": int(window),
            "as_of": as_of or date.today().isoformat(),
        }
    close = vals[-1]
    ma = sum(vals) / len(vals)
    gate_open = close > ma
    gate: Dict[str, Any] = {
        "available": True,
        "index": GATE_INDEX_NAME,
        "window": int(window),
        "as_of": as_of or date.today().isoformat(),
        "close": round(close, 2),
        "ma": round(ma, 2),
        "gate_open": bool(gate_open),
    }
    gate["annotation"] = format_market_gate_annotation(gate)
    return gate


def format_market_gate_annotation(gate: Any, *, lang: str = "zh") -> str:
    """One-line gate annotation. Never blocks advice."""
    data = gate if isinstance(gate, dict) else {}
    en = str(lang or "").lower().startswith("en")
    if not data.get("available"):
        return (
            "Market gate: data unavailable | annotation only"
            if en
            else "🧭 大盘闸门：数据不足（仅标注，不改变买卖建议）"
        )
    close = float(data.get("close") or 0)
    ma = float(data.get("ma") or 0)
    window = int(data.get("window") or GATE_MA_WINDOW)
    as_of = str(data.get("as_of") or "")
    opened = bool(data.get("gate_open"))
    relation = ">" if opened else "<"
    if en:
        state = "open" if opened else "closed"
        suffix = f" ({as_of})" if as_of else ""
        return (
            f"Market gate: {state} | CSI300 {close:.2f} {relation} "
            f"MA{window} {ma:.2f}{suffix} | annotation only, advice unchanged"
        )
    state = "已到" if opened else "未到"
    suffix = f"（{as_of}）" if as_of else ""
    return (
        f"🧭 大盘闸门：{state}｜沪深300 {close:.2f} {relation} MA{window} "
        f"{ma:.2f}{suffix}｜仅标注，不改变买卖建议"
    )


def _fetch_csi300_closes(window: int = GATE_MA_WINDOW) -> list:
    """Daily closes for CSI300, plus today's live quote when newer."""
    import akshare as ak

    df = None
    try:
        df = ak.stock_zh_index_daily_em(symbol="sh000300")
    except Exception:
        df = None
    if df is None or getattr(df, "empty", True):
        df = ak.stock_zh_index_daily(symbol="sh000300")
    closes = [float(x) for x in df["close"].tolist() if x is not None]
    try:
        req = urllib.request.Request(
            "https://qt.gtimg.cn/q=sh000300",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        raw = urllib.request.urlopen(req, timeout=6).read().decode("gbk", "replace")
        fields = raw.split("~")
        live_px = float(fields[3])
        stamp = fields[30] if len(fields) > 30 else ""
        live_day = f"{stamp[0:4]}-{stamp[4:6]}-{stamp[6:8]}" if len(stamp) >= 8 else ""
        last_day = ""
        try:
            last_day = str(df["date"].iloc[-1])[:10]
        except Exception:
            last_day = ""
        if live_px > 0 and live_day and live_day > last_day:
            closes.append(live_px)
        elif live_px > 0 and live_day and live_day == last_day and closes:
            closes[-1] = live_px
    except Exception:
        pass
    return closes[-(window + 5):]


def refresh_market_gate(
    *,
    closes: Optional[Sequence[float]] = None,
    cache_path: Optional[Path] = None,
    window: int = GATE_MA_WINDOW,
    as_of: str = "",
) -> Dict[str, Any]:
    """Fetch (or use provided closes), compute and cache the gate summary."""
    path = Path(cache_path) if cache_path else _DEFAULT_CACHE_PATH
    values = list(closes) if closes is not None else _fetch_csi300_closes(window)
    gate = compute_market_gate(values, window=window, as_of=as_of)
    if gate.get("available"):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(gate, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass
    return gate


def load_market_gate(cache_path: Optional[Path] = None) -> Dict[str, Any]:
    """Read the cached gate summary; never performs network IO."""
    path = Path(cache_path) if cache_path else _DEFAULT_CACHE_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"available": False}
    except Exception:
        return {"available": False}


def market_gate_annotation(
    *, lang: str = "zh", cache_path: Optional[Path] = None
) -> str:
    """One-line gate annotation for reports/plans (cached, best effort)."""
    try:
        return format_market_gate_annotation(
            load_market_gate(cache_path=cache_path), lang=lang
        )
    except Exception:
        return format_market_gate_annotation({"available": False}, lang=lang)
