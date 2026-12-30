#!/usr/bin/env python3
"""Build the weekly theme/trend ranking for the static site (stdlib only).

Ranks liquid ETFs that stand in for sectors, themes, countries and asset
classes. Inputs are daily bars from Yahoo Finance's public chart endpoint and
Reddit mention counts from ApeWisdom's public API. Missing inputs stay None;
nothing is estimated. Weekly rank history is recomputed from prices on every
run, so it is available from day one and needs no stored state.
"""

from __future__ import annotations

import argparse
import bisect
import concurrent.futures
import json
import math
import random
import statistics
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = ROOT / "docs" / "trend_tracker.json"
HISTORY_PATH = ROOT / "data" / "trend_tracker" / "history.json"
UNIVERSE_PATH = ROOT / "tools" / "trend_universe.json"
YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
APEWISDOM = "https://apewisdom.io/api/v1.0/filter/all-stocks/page/{page}"
USER_AGENT = "Mozilla/5.0 (compatible; trend-tracker/1.0)"
TIMEOUT = 20
SGT = timezone(timedelta(hours=8))
BENCHMARK = "SPY"
WEEKS = 13          # current week + 12 earlier weekly snapshots
MIN_BARS = 130      # ~6 months; shorter histories are skipped
OVERHEAT_DIST50 = 15.0
REGIME_SYMBOLS = [
    "SPY", "QQQ", "RSP", "IWM", "MTUM", "^VIX", "^VIX3M", "HYG", "IEF", "SPHB",
    "SPLV", "XLY", "XLP", "CPER", "GLD", "^TNX", "UUP",
]
WEIGHTS = {"momentum": 45, "trend": 20, "breadth": 15, "flow": 15, "quality": 5}


# ── fetching ────────────────────────────────────────────────────────────────
def fetch_json(url: str) -> Any:
    last: Exception | None = None
    for attempt in range(3):
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
            )
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            last = exc
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1) + random.random())
    assert last is not None
    raise last


def new_york_date(timestamp: float) -> str:
    # Regular-session bars are stamped 09:30 New York (13:30/14:30 UTC), so the
    # UTC date equals the session date in both EST and EDT.
    return datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat()


def drop_unfinished(bars: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Remove today's bar unless the US session has certainly finished (21:15 UTC)."""
    if bars and bars[-1]["date"] == now.date().isoformat() and (now.hour, now.minute) < (21, 15):
        return bars[:-1]
    return bars


def fetch_bars(symbol: str, now: datetime) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({"range": "2y", "interval": "1d", "includeAdjustedClose": "true"})
    payload = fetch_json(f"{YAHOO_CHART.format(symbol=urllib.parse.quote(symbol))}?{query}")
    result = (((payload or {}).get("chart") or {}).get("result") or [None])[0]
    if not result:
        raise ValueError("empty chart response")
    quote = (result["indicators"].get("quote") or [{}])[0]
    adjusted = ((result["indicators"].get("adjclose") or [{}])[0]).get("adjclose") or quote.get("close") or []
    bars: list[dict[str, Any]] = []
    for i, stamp in enumerate(result.get("timestamp") or []):
        raw, adj = quote["close"][i], adjusted[i]
        if not raw or not adj or raw <= 0 or adj <= 0:
            continue
        factor = adj / raw  # adjust high/low the same way as the close
        high, low = quote["high"][i] or raw, quote["low"][i] or raw
        bar = {
            "date": new_york_date(stamp), "c": adj, "raw": raw,
            "h": max(high, raw) * factor, "l": min(low, raw) * factor, "v": quote["volume"][i] or 0,
        }
        if bars and bars[-1]["date"] == bar["date"]:
            bars[-1] = bar
        else:
            bars.append(bar)
    return drop_unfinished(bars, now)


def align(bars: list[dict[str, Any]], calendar: list[str]) -> list[dict[str, Any]] | None:
    """Put a series on the benchmark's sessions so equal offsets mean equal dates."""
    if not bars or bars[-1]["date"] < calendar[-6]:  # stale or delisted
        return None
    dates = [bar["date"] for bar in bars]
    out = []
    for day in calendar:
        i = bisect.bisect_right(dates, day) - 1
        if i < 0:
            continue
        bar = bars[i]
        if bar["date"] != day:  # no trade that session: carry the price, not the volume
            bar = {**bar, "h": bar["c"], "l": bar["c"], "v": 0, "date": day}
        out.append(bar)
    return out if len(out) >= MIN_BARS else None


def fetch_reddit() -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    pages = 1
    page = 1
    while page <= min(pages, 10):
        payload = fetch_json(APEWISDOM.format(page=page))
        pages = int(payload.get("pages") or 1)
        for row in payload.get("results") or []:
            out[str(row.get("ticker"))] = {
                "now": int(row.get("mentions") or 0), "before": int(row.get("mentions_24h_ago") or 0),
            }
        page += 1
        time.sleep(0.5)
    return out


# ── indicators ──────────────────────────────────────────────────────────────
def r(value: float | None, digits: int = 2) -> float | None:
    return round(value, digits) if value is not None and math.isfinite(value) else None


def change(values: list[float], sessions: int, skip: int = 0) -> float | None:
    if len(values) <= sessions:
        return None
    return (values[-1 - skip] / values[-1 - sessions] - 1) * 100


def sma(values: list[float], n: int, offset: int = 0) -> float | None:
    end = len(values) - offset
    return statistics.fmean(values[end - n:end]) if end >= n else None


def ema(values: list[float], n: int) -> list[float]:
    alpha, out = 2 / (n + 1), [values[0]]
    for value in values[1:]:
        out.append(out[-1] + alpha * (value - out[-1]))
    return out


def rsi(closes: list[float], n: int = 14) -> float:
    gains = losses = 0.0
    for i in range(1, len(closes)):
        delta = closes[i] - closes[i - 1]
        up, down = max(delta, 0), max(-delta, 0)
        if i <= n:
            gains += up / n
            losses += down / n
        else:
            gains = (gains * (n - 1) + up) / n
            losses = (losses * (n - 1) + down) / n
    return 50.0 if gains + losses == 0 else 100 * gains / (gains + losses)


def atr_adx(bars: list[dict[str, Any]], n: int = 14) -> tuple[float, float]:
    """Wilder ATR and ADX."""
    tr_s = plus_s = minus_s = adx = 0.0
    dxs: list[float] = []
    for i in range(1, len(bars)):
        b, p = bars[i], bars[i - 1]
        tr = max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"]))
        up, down = b["h"] - p["h"], p["l"] - b["l"]
        plus = up if up > down and up > 0 else 0.0
        minus = down if down > up and down > 0 else 0.0
        if i <= n:
            tr_s, plus_s, minus_s = tr_s + tr, plus_s + plus, minus_s + minus
        else:
            tr_s, plus_s, minus_s = (s - s / n + x for s, x in ((tr_s, tr), (plus_s, plus), (minus_s, minus)))
        if i >= n:
            total = plus_s + minus_s
            dx = 100 * abs(plus_s - minus_s) / total if total else 0.0
            dxs.append(dx)
            adx = statistics.fmean(dxs) if len(dxs) <= n else (adx * (n - 1) + dx) / n
    return tr_s / n, adx


def max_drawdown(closes: list[float]) -> float:
    peak, worst = closes[0], 0.0
    for value in closes:
        peak = max(peak, value)
        worst = min(worst, value / peak - 1)
    return worst * 100


def log_returns(closes: list[float]) -> list[float]:
    return [math.log(b / a) for a, b in zip(closes, closes[1:])]


def analyse(bars: list[dict[str, Any]], bench: list[dict[str, Any]]) -> dict[str, Any]:
    """All single-series indicators as of the last bar."""
    c = [bar["c"] for bar in bars]
    v = [bar["v"] for bar in bars]
    b = [bar["c"] for bar in bench][-len(c):]
    price = c[-1]
    ma20, ma50, ma200 = sma(c, 20), sma(c, 50), sma(c, 200)
    dist = lambda ma: (price / ma - 1) * 100 if ma else None
    ret = {k: change(c, n) for k, n in (("1w", 5), ("1m", 21), ("3m", 63), ("6m", 126), ("12m", 252))}
    bret = {k: change(b, n) for k, n in (("1w", 5), ("1m", 21), ("3m", 63), ("6m", 126))}
    rel = {k: ret[k] - bret[k] if ret[k] is not None and bret[k] is not None else None for k in bret}
    year = bars[-1]["date"][:4]
    prior = [bar["c"] for bar in bars if bar["date"][:4] < year]

    line = [x / y for x, y in zip(c, b)]  # relative-strength line
    window = c[-252:]
    macd_line = [x - y for x, y in zip(ema(c, 12), ema(c, 26))]
    macd_hist = macd_line[-1] - ema(macd_line, 9)[-1]
    atr, adx = atr_adx(bars[-150:])
    band_mean, band_sd = sma(c, 20), statistics.pstdev(c[-20:])

    has_volume = sum(1 for x in v[-60:] if x > 0) >= 50
    up_down = cmf = obv_trend = vol_ratio = dollar = None
    if has_volume:
        up = sum(v[i] for i in range(-50, 0) if c[i] > c[i - 1])
        down = sum(v[i] for i in range(-50, 0) if c[i] < c[i - 1])
        up_down = up / down if down else None
        flow = sum(
            ((x["c"] - x["l"]) - (x["h"] - x["c"])) / (x["h"] - x["l"]) * x["v"]
            for x in bars[-20:] if x["h"] > x["l"]
        )
        cmf = flow / sum(v[-20:]) if sum(v[-20:]) else None
        obv = [0.0]
        for i in range(-60, 0):
            obv.append(obv[-1] + (v[i] if c[i] > c[i - 1] else -v[i] if c[i] < c[i - 1] else 0))
        obv_trend = (obv[-1] - statistics.fmean(obv[-21:])) / statistics.fmean(v[-20:])
        vol_ratio = statistics.fmean(v[-5:]) / statistics.fmean(v[-60:])
        dollar = statistics.fmean(bar["raw"] * bar["v"] for bar in bars[-20:]) / 1e6

    lr, br = log_returns(c[-121:]), log_returns(b[-121:])
    beta = corr = None
    if statistics.pvariance(br) > 0 and statistics.pvariance(lr) > 0:
        ml, mb = statistics.fmean(lr), statistics.fmean(br)
        cov = statistics.fmean((x - ml) * (y - mb) for x, y in zip(lr, br))
        beta = cov / statistics.pvariance(br)
        corr = cov / math.sqrt(statistics.pvariance(br) * statistics.pvariance(lr))
    path = sum(abs(x) for x in log_returns(c[-64:]))
    ma50_old = sma(c, 50, 20)
    return {
        "price": r(bars[-1]["raw"]),
        **{f"ret{k}": r(x) for k, x in ret.items()},
        "retYtd": r((price / prior[-1] - 1) * 100) if prior else None,
        "mom12_1": r(change(c, 252, 21)),
        **{f"rel{k}": r(x) for k, x in rel.items()},
        # monthly pace now minus the average monthly pace of the last 3 months
        "accel": r(rel["1m"] - rel["3m"] / 3) if rel["1m"] is not None and rel["3m"] is not None else None,
        "rsLine50": r((line[-1] / statistics.fmean(line[-50:]) - 1) * 100),
        "rsNewHigh": line[-1] >= max(line[-252:]) * 0.995,
        "dist20": r(dist(ma20)), "dist50": r(dist(ma50)), "dist200": r(dist(ma200)),
        "goldenCross": ma50 > ma200 if ma50 and ma200 else None,
        "ma50Slope": r((ma50 / ma50_old - 1) * 100) if ma50 and ma50_old else None,
        "adx": r(adx, 1), "macdHist": r(macd_hist / price * 100, 3),
        "rsi": r(rsi(c[-200:]), 1), "atrPct": r(atr / price * 100),
        "atrFrom50": r((price - ma50) / atr, 1) if ma50 and atr else None,
        "pctB": r((price - band_mean + 2 * band_sd) / (4 * band_sd), 2) if band_sd else None,
        "fromHigh": r((price / max(window) - 1) * 100), "fromLow": r((price / min(window) - 1) * 100),
        "volRatio": r(vol_ratio), "upDownVol": r(up_down), "cmf": r(cmf, 3), "obvTrend": r(obv_trend),
        "dollarVol": r(dollar, 1),
        "vol20": r(statistics.pstdev(log_returns(c[-21:])) * math.sqrt(252) * 100, 1),
        "maxDd6m": r(max_drawdown(c[-126:])), "beta": r(beta), "corr": r(corr),
        "efficiency": r(math.log(c[-1] / c[-64]) / path, 3) if path else None,
    }


# ── scoring ─────────────────────────────────────────────────────────────────
def percentile(value: float | None, population: list[float]) -> float | None:
    if value is None or len(population) < 2:
        return None
    below = sum(1 for x in population if x < value)
    equal = sum(1 for x in population if x == value)
    return (below + (equal - 1) / 2) / (len(population) - 1) * 100


def blend(parts: list[tuple[float | None, float]]) -> float | None:
    """Weighted mean over the parts that exist."""
    present = [(x, w) for x, w in parts if x is not None]
    return sum(x * w for x, w in present) / sum(w for _, w in present) if present else None


def flag(value: Any) -> float | None:
    return None if value is None else 100.0 if value else 0.0


def positive(value: float | None) -> float | None:
    return None if value is None else flag(value > 0)


def breadth(members: list[str], stocks: dict[str, dict[str, Any]]) -> dict[str, Any]:
    rows = [stocks[m] for m in members if m in stocks]
    if len(rows) < 4:
        return {"breadthN": len(rows), "above50": None, "above200": None, "up1m": None,
                "beatSpy1m": None, "nearHigh": None, "medianRet1m": None}

    def share(key: str, test: Any) -> float | None:
        known = [row[key] for row in rows if row.get(key) is not None]
        return r(100 * sum(1 for x in known if test(x)) / len(known), 0) if known else None

    return {
        "breadthN": len(rows),
        "above50": share("dist50", lambda x: x > 0), "above200": share("dist200", lambda x: x > 0),
        "up1m": share("ret1m", lambda x: x > 0), "beatSpy1m": share("rel1m", lambda x: x > 0),
        "nearHigh": share("fromHigh", lambda x: x >= -5),
        "medianRet1m": r(statistics.median(row["ret1m"] for row in rows)),
    }


def stage_of(row: dict[str, Any]) -> str:
    d50, d200 = row.get("dist50"), row.get("dist200")
    r1, r3, r6 = row.get("rel1m"), row.get("rel3m"), row.get("rel6m")
    if None in (d50, d200, r1, r3, r6):
        return "数据不足"
    if d50 > 0 and d200 > 0:
        leading = r1 > 0 and r3 > 0 and r6 > 0
        if d50 >= OVERHEAT_DIST50 or (row["rsi"] >= 80 and d50 > 5):
            return "过热"
        if leading and row.get("goldenCross"):
            return "主升"
        if r1 > 0 and (row.get("accel") or 0) > 0:
            return "启动"
        return "震荡"
    if d50 > 0:
        return "反弹待确认" if r1 > 0 else "震荡"
    if d200 > 0:
        return "转弱"
    return "退潮"


ACTIONS = {
    "主升": "趋势完整：回踩50日线不破时分批参与，跌破则减仓",
    "启动": "早期信号：小仓试探，等3个月相对强度转正再加",
    "过热": "强但涨幅过大：持有者上移止损，不追高，等回踩或横盘",
    "震荡": "方向不明：只观察",
    "反弹待确认": "仍在200日线下：视为反弹，站稳200日线前不当作新趋势",
    "转弱": "跌破50日线：停止加仓，两周收不回则减仓",
    "退潮": "趋势已坏：回避，不抄底",
    "数据不足": "历史数据不足，暂不判断",
}


def score_rows(rows: list[dict[str, Any]]) -> None:
    """Add component scores, total score, rank and stage in place."""
    pop = {
        key: [row[key] for row in rows if row.get(key) is not None]
        for key in ("rel1m", "rel3m", "rel6m", "mom12_1", "accel", "upDownVol", "cmf", "obvTrend",
                    "volRatio", "efficiency")
    }
    rank = lambda row, key: percentile(row.get(key), pop[key])
    for row in rows:
        parts = {
            "momentum": blend([(rank(row, "rel1m"), 12), (rank(row, "rel3m"), 13), (rank(row, "rel6m"), 10),
                               (rank(row, "mom12_1"), 5), (rank(row, "accel"), 5)]),
            "trend": blend([(positive(row["dist50"]), 5), (positive(row["dist200"]), 5),
                            (flag(row["goldenCross"]), 3), (positive(row["ma50Slope"]), 3),
                            (positive(row["macdHist"]), 2), (flag(row["rsNewHigh"]), 2)]),
            "breadth": blend([(row.get("above50"), 5), (row.get("above200"), 4), (row.get("beatSpy1m"), 4),
                              (row.get("nearHigh"), 2)]),
            "flow": blend([(rank(row, "upDownVol"), 5), (rank(row, "cmf"), 5), (rank(row, "obvTrend"), 5)]),
            "quality": rank(row, "efficiency"),
        }
        row["scores"] = {k: r(x, 0) for k, x in parts.items()}
        row["score"] = r(blend([(parts[k], w) for k, w in WEIGHTS.items()]), 1)
        row["stage"] = stage_of(row)
    for i, row in enumerate(sorted(rows, key=lambda x: (-x["score"], x["symbol"])), 1):
        row["rank"] = i


def snapshot(universe: list[dict[str, Any]], series: dict[str, list[dict[str, Any]]], back: int) -> tuple[
        list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Rank every theme as it stood `back` sessions ago, using only data up to then."""
    cut = {}
    for symbol, bars in series.items():
        kept = bars[:len(bars) - back] if back else bars
        if len(kept) >= MIN_BARS:
            cut[symbol] = kept
    bench = cut[BENCHMARK]
    members = {m for theme in universe for m in theme["members"]}
    stocks = {m: analyse(cut[m], bench) for m in members if m in cut}
    rows = []
    for theme in universe:
        if theme["symbol"] in cut:
            rows.append({
                "symbol": theme["symbol"], "name": theme["name"], "group": theme["group"],
                **analyse(cut[theme["symbol"]], bench), **breadth(theme["members"], stocks),
            })
    score_rows(rows)
    return rows, stocks


# ── market regime ───────────────────────────────────────────────────────────
def regime(series: dict[str, list[dict[str, Any]]], rows: list[dict[str, Any]],
           stocks: dict[str, dict[str, Any]]) -> dict[str, Any]:
    close = {s: [bar["c"] for bar in series[s]] for s in REGIME_SYMBOLS if s in series}
    signals: list[dict[str, Any]] = []

    def add(name: str, good: bool | None, value: str, why: str) -> None:
        signals.append({"name": name, "ok": good, "value": value if good is not None else "数据缺失", "why": why})

    def versus(symbol: str, n: int) -> float | None:
        average = sma(close[symbol], n) if symbol in close else None
        return (close[symbol][-1] / average - 1) * 100 if average else None

    def ratio(a: str, b: str) -> float | None:
        if a not in close or b not in close:
            return None
        n = min(len(close[a]), len(close[b]), 50)
        line = [x / y for x, y in zip(close[a][-n:], close[b][-n:])]
        return (line[-1] / statistics.fmean(line) - 1) * 100

    def test(name: str, value: float | None, why: str, suffix: str) -> None:
        add(name, None if value is None else value > 0, "" if value is None else f"{value:+.1f}%{suffix}", why)

    test("标普500长期趋势", versus("SPY", 200), "站上200日线时，动量策略环境更友好", " 对200日线")
    test("标普500中期趋势", versus("SPY", 50), "站上50日线说明中期方向向上", " 对50日线")
    test("纳斯达克100长期趋势", versus("QQQ", 200), "成长股主线是否健康", " 对200日线")
    test("等权/市值加权", ratio("RSP", "SPY"), "上升表示上涨不只靠少数巨头", " 对50日均值")
    test("小盘/大盘", ratio("IWM", "SPY"), "上升表示资金愿意承担风险", " 对50日均值")
    test("高波动/低波动", ratio("SPHB", "SPLV"), "风险偏好的直接衡量", " 对50日均值")
    test("可选/必需消费", ratio("XLY", "XLP"), "上升表示市场预期经济改善", " 对50日均值")
    test("高收益债/国债", ratio("HYG", "IEF"), "上升表示信用市场不紧张", " 对50日均值")
    test("铜/黄金", ratio("CPER", "GLD"), "上升偏向增长，下降偏向避险", " 对50日均值")
    test("动量因子/标普", ratio("MTUM", "SPY"), "上升表示追随强者近期有效", " 对50日均值")
    vix = close.get("^VIX", [None])[-1]
    add("VIX恐慌指数", None if vix is None else vix < 20, "" if vix is None else f"{vix:.1f}", "低于20视为平稳")
    vix3 = close.get("^VIX3M", [None])[-1]
    term = vix / vix3 if vix and vix3 else None
    add("VIX期限结构", None if term is None else term < 1, "" if term is None else f"{term:.2f}",
        "近月低于3个月（<1）为正常，>1表示短期恐慌")
    for name, pool, key in (("主题广度", rows, "dist50"), ("个股广度", list(stocks.values()), "dist200")):
        known = [x[key] for x in pool if x.get(key) is not None]
        share = 100 * sum(1 for x in known if x > 0) / len(known) if known else None
        add(name, None if share is None else share > 50, "" if share is None else f"{share:.0f}%",
            f"站上{'50' if key == 'dist50' else '200'}日线的比例，过半为健康")

    known_signals = [s for s in signals if s["ok"] is not None]
    passed = sum(1 for s in known_signals if s["ok"])
    share = passed / len(known_signals) if known_signals else 0
    long_term = signals[0]["ok"]
    if share >= 0.65 and long_term:
        label, advice = "进攻", "环境支持跟随趋势，可按计划正常开仓"
    elif share <= 0.35 or long_term is False:
        label, advice = "防守", "环境不利于追逐动量，新开仓减半并收紧止损"
    else:
        label, advice = "中性", "信号分歧，只做排名最前且阶段为主升或启动的方向"
    context = []
    if "^TNX" in close:
        yields = close["^TNX"]
        context.append({"name": "美国10年期国债收益率", "value": f"{yields[-1]:.2f}%",
                        "change": f"1个月 {(yields[-1] - yields[-22]) * 100:+.0f}个基点"})
    if "UUP" in close:
        context.append({"name": "美元（UUP）", "value": f"{close['UUP'][-1]:.2f}",
                        "change": f"1个月 {change(close['UUP'], 21):+.1f}%"})
    return {"label": label, "advice": advice, "passed": passed, "total": len(known_signals),
            "signals": signals, "context": context}


# ── output ──────────────────────────────────────────────────────────────────
def headlines(rows: list[dict[str, Any]], market: dict[str, Any]) -> list[str]:
    top = sorted(rows, key=lambda x: x["rank"])
    names = lambda items: "、".join(f"{x['name']}（{x['symbol']}）" for x in items) or "无"
    pick = lambda stage: [x for x in top if x["stage"] == stage]
    movers = sorted((x for x in rows if x.get("rankChange1w") is not None), key=lambda x: -x["rankChange1w"])
    return [
        f"市场环境：{market['label']}（{market['passed']}/{market['total']}项信号偏多）。{market['advice']}。",
        f"综合排名前五：{names(top[:5])}。",
        f"主升阶段：{names(pick('主升')[:6])}。",
        f"启动阶段（早期，需验证）：{names(pick('启动')[:6])}。",
        f"过热（强势但不宜追高）：{names(pick('过热')[:6])}。",
        "本周排名上升最快：" + ("、".join(f"{x['name']}（+{x['rankChange1w']}）" for x in movers[:4] if x["rankChange1w"] > 0) or "无") + "。",
        "本周排名下滑最快：" + ("、".join(f"{x['name']}（{x['rankChange1w']}）" for x in reversed(movers[-4:]) if x["rankChange1w"] < 0) or "无") + "。",
    ]


def already_current(now: datetime) -> bool:
    """True when this week's edition (generated since the latest Friday, Singapore) exists."""
    try:
        made = datetime.fromisoformat(json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))["generatedAt"])
    except (FileNotFoundError, KeyError, ValueError):
        return False
    local = now.astimezone(SGT)
    friday = (local - timedelta(days=(local.weekday() - 4) % 7)).replace(hour=0, minute=0, second=0, microsecond=0)
    return made >= friday


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--skip-if-current", action="store_true", help="exit 0 if this week's edition exists")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    now = datetime.now(timezone.utc)
    if args.skip_if_current and already_current(now):
        print("This week's edition already exists; nothing to do.")
        return 0

    universe = json.loads(UNIVERSE_PATH.read_text(encoding="utf-8"))["themes"]
    symbols = sorted({t["symbol"] for t in universe} | {m for t in universe for m in t["members"]} | set(REGIME_SYMBOLS))
    raw: dict[str, list[dict[str, Any]]] = {}
    warnings: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        futures = {pool.submit(fetch_bars, s, now): s for s in symbols}
        for future in concurrent.futures.as_completed(futures):
            symbol = futures[future]
            try:
                raw[symbol] = future.result()
            except Exception as exc:
                warnings.append(f"{symbol}: {type(exc).__name__}")
    if not raw.get(BENCHMARK):
        print("ERROR: benchmark prices unavailable; keeping the previous edition")
        return 1
    calendar = [bar["date"] for bar in raw[BENCHMARK]]
    series = {}
    for symbol, bars in raw.items():
        aligned = align(bars, calendar)
        if aligned:
            series[symbol] = aligned
        else:
            warnings.append(f"{symbol}: 历史不足或数据过期")

    rows, stocks = snapshot(universe, series, 0)
    if len(rows) < 0.9 * len(universe):
        print(f"ERROR: only {len(rows)}/{len(universe)} themes available; keeping the previous edition")
        return 1

    try:
        reddit = fetch_reddit()
    except Exception as exc:
        reddit = {}
        warnings.append(f"Reddit热度: {type(exc).__name__}")

    past = [snapshot(universe, series, 5 * week)[0] for week in range(1, WEEKS)]
    ranks = [{row["symbol"]: row["rank"] for row in rows}] + [{x["symbol"]: x["rank"] for x in week} for week in past]
    stages = [{x["symbol"]: x["stage"] for x in week} for week in past]
    theme_members = {t["symbol"]: t["members"] for t in universe}
    for row in rows:
        s = row["symbol"]
        track = [week.get(s) for week in ranks]
        row["rankHistory"] = track[::-1]  # oldest first
        row["rankChange1w"] = track[1] - track[0] if track[1] else None
        row["rankChange4w"] = track[4] - track[0] if track[4] else None
        weeks = 0
        for value in track:
            if value is None or value > 10:
                break
            weeks += 1
        row["weeksTop10"] = weeks
        row["prevStage"] = stages[0].get(s)
        row["action"] = ACTIONS[row["stage"]]
        row["spark"] = [r(bar["c"], 2) for bar in series[s][-126:]][::3]
        # ETF plus representative stocks; a stock can belong to several themes
        names = {s, *theme_members[s]}
        if reddit:
            row["reddit"] = sum(reddit.get(x, {}).get("now", 0) for x in names)
            row["redditPrev"] = sum(reddit.get(x, {}).get("before", 0) for x in names)
        else:
            row["reddit"] = row["redditPrev"] = None
        leaders = sorted((m for m in theme_members[s] if m in stocks), key=lambda m: -(stocks[m]["rel3m"] or -999))
        row["leaders"] = [{"symbol": m, **{k: stocks[m][k] for k in ("ret1m", "ret3m", "dist50", "fromHigh")}}
                          for m in leaders]
    rows.sort(key=lambda x: x["rank"])

    # Individual leaders: pass the same trend filter, ranked by blended relative strength.
    owner: dict[str, list[str]] = {}
    for theme in universe:
        for m in theme["members"]:
            owner.setdefault(m, []).append(theme["name"])
    passing = [
        {"symbol": s, "themes": owner[s],
         "strength": r((x["rel1m"] + x["rel3m"] + x["rel6m"]) / 3, 1),
         **{k: x[k] for k in ("price", "ret1w", "ret1m", "ret3m", "ret6m", "dist50", "dist200", "rsi", "fromHigh",
                              "upDownVol", "vol20", "rsNewHigh")}}
        for s, x in stocks.items()
        if None not in (x["rel1m"], x["rel3m"], x["rel6m"], x["dist200"])
        and x["dist50"] > 0 and x["dist200"] > 0 and x["goldenCross"]
        and x["rel1m"] > 0 and x["rel3m"] > 0 and x["rel6m"] > 0
    ]
    passing.sort(key=lambda x: -x["strength"])

    market = regime(series, rows, stocks)
    payload = {
        "generatedAt": now.isoformat(timespec="seconds"), "asOf": calendar[-1],
        "weekDates": [calendar[-1 - 5 * week] for week in range(WEEKS)][::-1],
        "benchmark": {k: v for k, v in analyse(series[BENCHMARK], series[BENCHMARK]).items() if k.startswith("ret")},
        "regime": market, "headlines": headlines(rows, market), "themes": rows,
        "stockLeaders": passing[:40], "stockPool": len(stocks), "stockPassing": len(passing),
        "weights": WEIGHTS, "redditAvailable": bool(reddit), "warnings": sorted(warnings),
    }
    OUTPUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")

    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        history = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        history = {"editions": []}
    edition = {"asOf": payload["asOf"], "generatedAt": payload["generatedAt"], "regime": market["label"],
               "themes": [{k: x[k] for k in ("symbol", "rank", "score", "stage", "price")} for x in rows]}
    history["editions"] = [e for e in history["editions"] if e["asOf"] != edition["asOf"]] + [edition]
    HISTORY_PATH.write_text(json.dumps(history, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"OK: {len(rows)} themes, {len(stocks)} stocks, as of {payload['asOf']}, {len(warnings)} warnings")
    for warning in warnings:
        print("  -", warning)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
