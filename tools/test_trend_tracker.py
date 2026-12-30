#!/usr/bin/env python3
"""Offline checks for trend_tracker.py. Run: python tools/test_trend_tracker.py"""

import json
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import trend_tracker as t


def bars(closes, start=date(2025, 1, 1), volume=1000):
    return [
        {"date": (start + timedelta(days=i)).isoformat(), "c": c, "raw": c, "h": c * 1.01, "l": c * 0.99, "v": volume}
        for i, c in enumerate(closes)
    ]


UP = [100 * 1.003 ** i for i in range(300)]
DOWN = [100 * 0.997 ** i for i in range(300)]
FLAT = [100 + (i % 2) * 0.1 for i in range(300)]


class Indicators(unittest.TestCase):
    def test_returns_and_relative_strength(self):
        x = t.analyse(bars(UP), bars(FLAT))
        self.assertAlmostEqual(x["ret1m"], (1.003 ** 21 - 1) * 100, places=2)
        self.assertAlmostEqual(x["mom12_1"], (1.003 ** 231 - 1) * 100, places=2)
        self.assertGreater(x["rel3m"], 0)
        self.assertTrue(x["goldenCross"] and x["rsNewHigh"])
        self.assertAlmostEqual(x["fromHigh"], 0)

    def test_rsi_extremes(self):
        self.assertEqual(t.rsi(UP), 100)
        self.assertEqual(t.rsi(DOWN), 0)
        self.assertEqual(t.rsi([5.0] * 50), 50)

    def test_adx_strong_in_trend(self):
        self.assertGreater(t.atr_adx(bars(UP))[1], 90)

    def test_smooth_decline_is_not_quality(self):
        self.assertLess(t.analyse(bars(DOWN), bars(FLAT))["efficiency"], 0)
        self.assertGreater(t.analyse(bars(UP), bars(FLAT))["efficiency"], 0)

    def test_drawdown(self):
        self.assertAlmostEqual(t.max_drawdown([100, 120, 60, 90]), -50)

    def test_volume_indicators_absent_without_volume(self):
        x = t.analyse(bars(UP, volume=0), bars(FLAT))
        self.assertIsNone(x["cmf"])
        self.assertIsNone(x["upDownVol"])

    def test_benchmark_against_itself(self):
        x = t.analyse(bars(UP), bars(UP))
        self.assertEqual((x["rel1m"], x["rel6m"]), (0, 0))
        self.assertAlmostEqual(t.analyse(bars(FLAT), bars(FLAT))["beta"], 1)


class Alignment(unittest.TestCase):
    def test_missing_session_carries_price_without_volume(self):
        full = bars(UP)
        out = t.align(full[:200] + full[201:], [b["date"] for b in full])
        self.assertEqual(len(out), 300)
        self.assertEqual((out[200]["c"], out[200]["v"]), (UP[199], 0))

    def test_stale_series_rejected(self):
        full = bars(UP)
        self.assertIsNone(t.align(full[:280], [b["date"] for b in full]))

    def test_unfinished_session_dropped(self):
        b = bars([1.0, 2.0], start=date(2026, 12, 30))
        self.assertEqual(len(t.drop_unfinished(b, datetime(2026, 12, 31, 16, tzinfo=timezone.utc))), 1)
        self.assertEqual(len(t.drop_unfinished(b, datetime(2026, 12, 31, 22, tzinfo=timezone.utc))), 2)
        self.assertEqual(len(t.drop_unfinished(b, datetime(2027, 1, 1, 2, tzinfo=timezone.utc))), 2)


class Scoring(unittest.TestCase):
    def test_uptrend_ranks_above_downtrend(self):
        themes = [{"symbol": s, "name": s, "group": "x", "members": []} for s in ("UPP", "DWN", "FLT")]
        series = {"SPY": bars(FLAT), "UPP": bars(UP), "DWN": bars(DOWN), "FLT": bars(FLAT)}
        rows, _ = t.snapshot(themes, series, 0)
        rank = {x["symbol"]: x["rank"] for x in rows}
        stage = {x["symbol"]: x["stage"] for x in rows}
        self.assertEqual((rank["UPP"], rank["DWN"]), (1, 3))
        self.assertEqual(stage["DWN"], "退潮")

    def test_past_snapshot_ignores_later_data(self):
        themes = [{"symbol": s, "name": s, "group": "x", "members": []} for s in ("AAA", "BBB")]
        base = {"SPY": FLAT, "AAA": UP, "BBB": DOWN}
        crash = {k: v[:-5] + ([1.0] * 5 if k == "AAA" else v[-5:]) for k, v in base.items()}
        a, _ = t.snapshot(themes, {k: bars(v) for k, v in base.items()}, 5)
        b, _ = t.snapshot(themes, {k: bars(v) for k, v in crash.items()}, 5)
        self.assertEqual(a, b)

    def test_stages(self):
        row = dict(dist50=5, dist200=10, rel1m=2, rel3m=3, rel6m=4, rsi=60, goldenCross=True, accel=1)
        self.assertEqual(t.stage_of(row), "主升")
        self.assertEqual(t.stage_of({**row, "dist50": 16}), "过热")
        self.assertEqual(t.stage_of({**row, "rel6m": -1}), "启动")
        self.assertEqual(t.stage_of({**row, "dist200": -3}), "反弹待确认")
        self.assertEqual(t.stage_of({**row, "dist50": -1}), "转弱")
        self.assertEqual(t.stage_of({**row, "dist50": -1, "dist200": -1}), "退潮")
        self.assertEqual(t.stage_of({**row, "rel6m": None}), "数据不足")
        for stage in ("主升", "过热", "启动", "反弹待确认", "转弱", "退潮", "震荡", "数据不足"):
            self.assertIn(stage, t.ACTIONS)

    def test_missing_parts_are_not_zero(self):
        self.assertEqual(t.blend([(80, 1), (None, 9)]), 80)
        self.assertEqual(sum(t.WEIGHTS.values()), 100)


class WeeklySkip(unittest.TestCase):
    def test_skip_only_after_this_weeks_friday(self):
        original = t.OUTPUT_PATH
        with TemporaryDirectory() as folder:
            t.OUTPUT_PATH = Path(folder) / "x.json"
            try:
                now = datetime(2027, 1, 8, 10, tzinfo=timezone.utc)  # Friday 18:00 Singapore
                self.assertFalse(t.already_current(now))
                for made, expected in (("2027-01-07T15:00:00+00:00", False), ("2027-01-08T03:00:00+00:00", True)):
                    t.OUTPUT_PATH.write_text(json.dumps({"generatedAt": made}), encoding="utf-8")
                    self.assertEqual(t.already_current(now), expected)
            finally:
                t.OUTPUT_PATH = original


class Universe(unittest.TestCase):
    def test_unique_symbols(self):
        themes = json.loads(t.UNIVERSE_PATH.read_text(encoding="utf-8"))["themes"]
        symbols = [x["symbol"] for x in themes]
        self.assertEqual(len(symbols), len(set(symbols)))
        for x in themes:
            self.assertEqual(len(x["members"]), len(set(x["members"])), x["symbol"])


if __name__ == "__main__":
    unittest.main()
