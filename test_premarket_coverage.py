"""Exercise real premarket functions without importing a trader or opening a network."""
import ast
import csv
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock
from zoneinfo import ZoneInfo


class Premarket(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        src = Path(__file__).with_name("momentum_trader_v1_10_runtime_audit.py").read_text(encoding="utf8")
        tree = ast.parse(src)
        names = set("""_aware_utc _session_date pct_change clamp _prior_close append_csv
            previous_market_session unique_coverage
            premarket_symbol_snapshot premarket_bias_from current_assessment
            assessed_context load_latest_premarket_context premarket_context_adjustment
            run_premarket_assessment fetch_vix""".split())
        funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
        self.assertEqual({n.name for n in funcs}, names)
        db = self.db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        for table in ("premarket_intelligence", "premarket_symbols"):
            start = src.index("CREATE TABLE IF NOT EXISTS " + table + "(")
            db.executescript(src[start:src.index(";", start)+1])
        ny = ZoneInfo("America/New_York")
        self.open = datetime(2026, 12, 17, 9, 30, tzinfo=ny)
        self.now = self.open - timedelta(seconds=57)
        self.mode = {}
        self.vix = [int(self.open.timestamp()) - i*60 for i in range(21, 5, -1)]
        self.prior_days = 1
        self.calendar = Mock(return_value=[NS(date=self.open.date()-timedelta(days=1)),
                                           NS(date=self.open.date())])
        self.env = dict(globals(), MARKET_TZ=ny, PREMARKET_ENABLED=True,
                        PREMARKET_CONTEXT_ACTIVE_MINUTES=60, PREMARKET_CONTEXT_MAX_ADJ=5,
                        PREMARKET_REFRESH_OFFSETS=(30, 20, 10, 5, 1),
                        PREMARKET_SOCIAL_SOURCE="UNAVAILABLE", PREMARKET_STATE_PATH=self.path/"state",
                        db_connect=lambda: db, StockBarsRequest=NS, TimeFrame=NS(Day="day", Minute="minute"),
                        data_client=NS(get_stock_bars=self.bars), ALPACA_DATA_FEED="iex",
                        market_now=lambda: self.now, utc_now=lambda: self.now.astimezone(timezone.utc),
                        geo_snapshot=lambda: {}, market_regime_shadow=lambda v: {},
                        daily_paths=lambda: dict(premarket_symbols=self.path/"symbols.csv",
                                                 premarket_intelligence=self.path/"intel.csv"),
                        trading=NS(get_calendar=self.calendar), GetCalendarRequest=NS,
                        log=Mock(), requests=Mock())
        exec(compile(ast.Module(body=funcs, type_ignores=[]), "offline", "exec"), self.env)
        self.env["requests"].get.return_value.json.side_effect = lambda: {
            "chart": {"result": [{"timestamp": self.vix, "indicators": {
                "quote": [{"close": [100]*15+[105]}]}}]}}

    def bars(self, req):
        class Response(dict):
            @property
            def data(self):
                return self
        sym = req.symbol_or_symbols
        mode = self.mode.get(sym)
        if req.timeframe == "day":
            return Response({sym: [NS(close=100, timestamp=self.open-timedelta(days=self.prior_days))]})
        if mode == "error":
            raise RuntimeError("private provider detail")
        if mode == "empty":
            return Response({})
        age = 8 if mode == "stale" else getattr(self, "age", 2)
        prices = [100, 99] if mode != "flat" else [100]*16
        return Response({sym: [NS(close=price, volume=0,
                                  timestamp=self.open-timedelta(minutes=age+len(prices)-1-i))
                               for i, price in enumerate(prices)]})

    def generate(self):
        self.env["run_premarket_assessment"](NS(next_open=self.open), 1)
        return self.env["_PREMARKET_CONTEXT"]

    def check_both(self, status, adjustment=0):
        fresh = self.generate()
        self.assertEqual(fresh["status"], status)
        self.now = self.open + timedelta(minutes=20)
        self.assertEqual(self.env["premarket_context_adjustment"]("SPY"), adjustment)
        self.assertEqual(self.env["load_latest_premarket_context"](), fresh)
        self.assertEqual(self.env["premarket_context_adjustment"]("SPY"), adjustment)
        self.assertEqual(self.env["premarket_context_adjustment"]("GLD"), -adjustment/2)
        return fresh

    def test_real_zero_score_and_zero_volume(self):
        self.mode["FAS"] = "empty"  # separate leverage consumer
        self.assertEqual(self.check_both("AVAILABLE", -5)["bias_score"], 0)
        row = self.db.execute("SELECT * FROM premarket_symbols WHERE symbol='SPY'").fetchone()
        self.assertEqual(row["premarket_volume"], 0)
        self.assertIsNone(row["momentum_5m"])
        self.assertIsNone(row["momentum_15m"])

    def test_incomplete_directional_score_suppressed(self):
        self.mode["XLF"] = "empty"
        self.assertEqual(self.check_both("INCOMPLETE")["bias"], "BEARISH")
        row = self.db.execute("SELECT * FROM premarket_symbols WHERE symbol='XLF'").fetchone()
        self.assertIsNone(row["premarket_volume"])
        self.assertIsNone(row["gap_pct"])

    def test_error_is_distinct_and_redacted(self):
        self.mode["SPY"] = "error"
        self.check_both("ERROR")
        self.assertNotIn("private provider detail", (self.path/"state").read_text())

    def test_stale_minute(self):
        self.mode["QQQ"] = "stale"
        self.check_both("STALE")

    def test_vix_timing_unavailable(self):
        self.vix = []
        self.check_both("INCOMPLETE")

    def test_stale_vix(self):
        self.vix = [t-600 for t in self.vix]
        self.check_both("STALE")

    def test_contiguous_flat_momentum(self):
        self.mode["SPY"] = "flat"
        self.generate()
        row = self.db.execute("SELECT * FROM premarket_symbols WHERE symbol='SPY'").fetchone()
        self.assertEqual((row["momentum_5m"], row["momentum_15m"]), (0, 0))

    def test_expiry_and_missing_child(self):
        self.check_both("AVAILABLE", -5)
        with self.db:
            self.db.execute("DELETE FROM premarket_symbols WHERE symbol='SPY'")
        self.assertEqual(self.env["load_latest_premarket_context"]()["status"], "INCOMPLETE")
        self.assertEqual(self.env["premarket_context_adjustment"]("XOM"), 0)

    def test_expiry_and_legacy_reload(self):
        self.check_both("AVAILABLE", -5)
        self.now = self.open + timedelta(minutes=61)
        self.assertEqual(self.env["premarket_context_adjustment"]("SPY"), 0)
        self.assertEqual(self.env["load_latest_premarket_context"]()["status"], "STALE")
        with self.db:
            self.db.execute("UPDATE premarket_intelligence SET reasons_json='[]'")
        self.assertEqual(self.env["load_latest_premarket_context"]()["status"], "INCOMPLETE")
        self.now += timedelta(days=1)
        self.assertIsNone(self.env["load_latest_premarket_context"]()["bias_score"])

    def test_missing_vix_is_not_zero(self):
        self.env["fetch_vix"] = lambda **kw: dict(source="unavailable", change_15m=0)
        self.check_both("ERROR")
        row = self.db.execute("SELECT * FROM premarket_intelligence").fetchone()
        self.assertIsNone(row["vix_15m"])
        self.assertIn("BIAS_STATUS=ERROR", json.loads(row["reasons_json"]))

    def test_tampered_score_and_missing_record(self):
        self.check_both("AVAILABLE", -5)
        with self.db:
            self.db.execute("UPDATE premarket_intelligence SET bias_score=50")
        self.assertEqual(self.env["load_latest_premarket_context"]()["status"], "ERROR")
        self.assertEqual(self.env["premarket_context_adjustment"]("AMZN"), 0)
        with self.db:
            self.db.execute("DELETE FROM premarket_intelligence")
        self.assertEqual(self.env["load_latest_premarket_context"]()["status"], "INCOMPLETE")

    def test_older_slot_cannot_survive_new_deadline(self):
        self.generate()
        with self.db:
            self.db.execute("UPDATE premarket_intelligence SET scheduled_offset_minutes=5")
        self.assertEqual(self.env["load_latest_premarket_context"]()["status"], "STALE")
        self.assertEqual(self.env["premarket_context_adjustment"]("AAPL"), 0)

    def holiday(self):
        # Monday following Christmas Friday.
        self.open += timedelta(days=11)
        self.now += timedelta(days=11)
        self.vix = [t+11*86400 for t in self.vix]
        self.calendar.return_value = [NS(date=self.open.date()-timedelta(days=4)),
                                      NS(date=self.open.date())]

    def test_holiday_prior_session(self):
        self.holiday()
        self.prior_days = 4
        self.check_both("AVAILABLE", -5)
        self.calendar.assert_called_once()

    def test_non_session_close(self):
        self.holiday()
        self.prior_days = 3
        self.check_both("STALE")

    def test_calendar_error(self):
        self.calendar.side_effect = TimeoutError
        self.check_both("INCOMPLETE")

    def test_unknown_calendar_after_restart(self):
        self.generate()
        del self.env["previous_market_session"].confirmed
        self.calendar.return_value = [NS(date=self.open.date())]*2
        self.assertEqual(self.env["load_latest_premarket_context"]()["status"], "INCOMPLETE")

    def test_gap_last_completed_0924(self):
        self.now = self.open-timedelta(seconds=1)
        self.check_both("AVAILABLE", -5)

    def test_gap_0925_excluded(self):
        self.vix = [t+60 for t in self.vix]
        self.check_both("STALE")

    def test_gap_0923_too_old(self):
        self.vix = [t-60 for t in self.vix]
        self.check_both("STALE")

    def test_forming_minute_before_gap(self):
        self.age = 11
        self.now = self.open-timedelta(minutes=10)
        self.vix = [t-240 for t in self.vix]
        self.env["run_premarket_assessment"](NS(next_open=self.open), 10)
        self.assertEqual(self.env["_PREMARKET_CONTEXT"]["status"], "STALE")

    def test_consistent_score_edits_cannot_replace_evidence(self):
        for change in ("UPDATE premarket_symbols SET premarket_change_pct=0.03 WHERE symbol='SPY'",
                       "UPDATE premarket_intelligence SET vix_15m=-0.05"):
            self.generate()
            with self.db:
                self.db.execute(change)
                self.db.execute("UPDATE premarket_intelligence SET bias_score=15, bias='BEARISH'")
            row = dict(self.db.execute("SELECT * FROM premarket_intelligence").fetchone())
            children = {s["symbol"]: dict(s) for s in self.db.execute("SELECT * FROM premarket_symbols")}
            self.assertEqual(self.env["premarket_bias_from"](children, {"change_15m": row["vix_15m"]})[:2],
                             ("BEARISH", 15))
            self.assertEqual(self.env["load_latest_premarket_context"]()["status"], "ERROR")

    def test_malformed_evidence_on_reload(self):
        self.generate()
        original = self.db.execute("SELECT reasons_json FROM premarket_intelligence").fetchone()[0]
        for mutate in (lambda e: e.pop("vix_prices"),
                       lambda e: e["vix_prices"].__setitem__(0, True),
                       lambda e: e["vix"].__setitem__(1, e["vix"][0]),
                       lambda e: e["vix"].__setitem__(0, e["vix"][0]-86400),
                       lambda e: e["symbols"]["SPY"].pop("first_close"),
                       lambda e: e["symbols"]["SPY"].update(first_minute="bad"),
                       lambda e: e["symbols"]["SPY"].update(first_minute=e["symbols"]["SPY"]["last_minute"]),
                       lambda e: e["symbols"]["SPY"].update(prior_date="2026-12-15"),
                       lambda e: e["symbols"]["SPY"].update(first_minute="2026-12-16T09:00:00-05:00")):
            reasons = json.loads(original)
            i = next(i for i, r in enumerate(reasons) if r.startswith("COVERAGE_V2="))
            evidence = json.loads(reasons[i].split("=", 1)[1])
            mutate(evidence)
            reasons[i] = "COVERAGE_V2=" + json.dumps(evidence)
            with self.db:
                self.db.execute("UPDATE premarket_intelligence SET reasons_json=?", (json.dumps(reasons),))
            self.assertNotEqual(self.env["load_latest_premarket_context"]()["status"], "AVAILABLE")
            self.assertEqual(self.env["premarket_context_adjustment"]("SPY"), 0)

    def test_nullable_report_consumers(self):
        self.mode["XLF"] = "empty"
        self.generate()
        with (self.path/"symbols.csv").open(newline="", encoding="utf8") as f:
            rows = {s["symbol"]: s for s in csv.DictReader(f)}
        state = json.loads((self.path/"state").read_text())["symbols"]
        for key in ("momentum_5m", "momentum_15m", "premarket_volume"):
            self.assertEqual(rows["XLF"][key], "")
            self.assertIsNone(state["XLF"][key])
        self.assertEqual(float(rows["SPY"]["premarket_volume"]), 0)
        self.assertNotIn("first_close", rows["SPY"])
