import sqlite3
import ast
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import Mock

from nvdl_runtime import tick, wake_target
from nvdl_eod import summarize, lines


class RuntimeTests(TestCase):
    def test_session_cadence_includes_nvdl_collection(self):
        # Run the actual scheduling loop without importing the broker or startup code.
        path = Path(__file__).with_name("momentum_trader_v1_10_runtime_audit.py")
        main = next(n for n in ast.parse(path.read_bytes()).body
                    if isinstance(n, ast.FunctionDef) and n.name == "main")
        loop = next(n for n in main.body if isinstance(n, ast.While))
        code = compile(ast.Module(body=[loop], type_ignores=[]), str(path), "exec")
        from nvdl_catalyst import due_slot
        for enabled, duration, count, expected in (
                (True, 1.5, 390, 60), (False, 0, 3, 60.2), (True, 65, 1, 68.2)):
            elapsed = 0.0
            visits = []
            sleeps = []
            def advance(seconds):
                nonlocal elapsed
                elapsed += seconds
            def sleep(seconds):
                sleeps.append(seconds)
                advance(seconds)
                if len(sleeps) == count:
                    raise KeyboardInterrupt
            def visit(now, opened, close):
                slot = due_slot(now, opened, close)
                if slot:
                    advance(duration)
                    visits.append((slot, due_slot(current(), opened, close)))
            def current():
                return self.open + timedelta(seconds=elapsed)
            clock = Mock(is_open=True, next_close=self.open + timedelta(minutes=390))
            report = Mock()
            log = Mock()
            exec(code, dict(time=Mock(monotonic=lambda: elapsed, sleep=sleep), timezone=timezone,
                            trading=Mock(get_clock=lambda: advance(.2) or clock),
                            utc_now=current, market_now=current, MARKET_TZ=timezone(timedelta(hours=-5)),
                            _PREMARKET_CONTEXT={"session_date": "2026-12-21"},
                            market_warmup_remaining_minutes=lambda: 0, NVDL_ENABLED=enabled,
                            _aware_utc=lambda t: t, nvdl_cycle=visit, run_once=lambda: advance(2),
                            maybe_send_stock_eod_report=report, CHECK_INTERVAL_SECONDS=60, log=log))
            log.exception.assert_not_called()
            self.assertEqual(report.call_count, count)
            self.assertAlmostEqual(elapsed, count * expected)
            if count == 390:
                self.assertEqual(len(set(visits)), 26)
                self.assertEqual(len(visits), 26)
                self.assertTrue(all(start == end for start, end in visits))
            elif enabled:
                self.assertEqual(sleeps, [1])
            else:
                self.assertEqual(visits, [])

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.open = datetime(2026, 12, 21, 14, 30, tzinfo=timezone.utc)
        self.close = self.open + timedelta(minutes=210)
        self.route, self.model = Mock(), Mock()
        self.collect = Mock(return_value=(None, None, None, {"quant": "incomplete regular window"}))

    def visit(self, minute, price=None, paper=True, drain=False):
        now = self.open + timedelta(minutes=minute)
        positions = {} if price is None else {
            "NVDL": dict(qty=1, avg_entry_price=100, current_price=price)}
        return tick(self.db, now=now, opened=self.open, close=self.close, paper=paper,
                    positions=positions, limits=dict(stop=.02, take=.05, activation=.01, trail=.0125),
                    entry_allowed=True, collect=self.collect, classify=self.model,
                    clock=lambda: now, route=self.route, drain=drain)

    def test_drain_only(self):
        self.visit(31, 100, drain=True)
        self.assertEqual(self.route.call_args.args[:2], ("SELL", "rollback exit"))
        self.assertEqual(self.visit(45, drain=True)[2], "entry restricted")
        self.model.assert_not_called()
        self.route.assert_called_once()

    def test_warmup_slots(self):
        now = self.open
        end = now + timedelta(minutes=20)
        while now < end:
            self.visit((now-self.open).total_seconds()/60)
            now = wake_target(now, self.open, end)
        self.assertEqual(now, end)
        self.assertEqual(self.collect.call_count, 2)
        self.assertEqual(self.db.execute("select count(*) from nvdl_decisions where action='HOLD'"
                                         " and inputs like '%incomplete regular window%'").fetchone()[0], 2)
        self.model.assert_not_called()
        self.route.assert_not_called()

    def test_intracycle_stop(self):
        self.visit(31, 97)
        self.assertEqual(self.route.call_args.args[:2], ("SELL", "hard stop"))
        self.collect.assert_not_called()

    def test_dated_report(self):
        self.visit(0)
        self.db.executescript("""
            CREATE TABLE fills(alpaca_order_id,side,qty,price,ts,symbol);
            CREATE TABLE nvdl_routes(order_id,ts);
            INSERT INTO fills VALUES ('x','buy',1,100,'2026-12-21T14:40','NVDA'),
                ('a','buy',3,50,'2026-12-21T14:42','NVDL'),
                ('b','sell',3,51,'2026-12-21T14:44','NVDL');
            INSERT INTO nvdl_routes VALUES ('a','2026-12-21T14:42'),('b','2026-12-21T14:44');
        """)
        def read():
            return summarize(self.db, "2026-12-21", "2026-12-22")
        self.assertIsNone(read()["gross_realized"])
        self.visit(15)
        result = read()
        self.assertEqual(result["gross_realized"], 3)
        self.assertEqual(result["gaps"], {"quant": 2})
        self.assertIn("B/S: 1/1", " ".join(lines(result)))
        # Load the actual formatters without starting the production review or loading credentials.
        path = Path(__file__).with_name("daily_model_review.py")
        tree = ast.parse(path.read_bytes())
        tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name in ("performance_markdown", "prompt_for")]
        import json
        ns = {"json": json, "MIN_SAMPLES": 12}
        exec(compile(tree, str(path), "exec"), ns)
        metrics = {"review_date": "2026-12-21"}
        baseline = ns["performance_markdown"](metrics, {})
        prompt = ns["prompt_for"](metrics)
        metrics["nvdl_news_quant"] = result
        output = ns["performance_markdown"](metrics, {})
        self.assertTrue(output.startswith(baseline))
        self.assertIn("Gross realized $+3.00", output)
        self.assertEqual(ns["prompt_for"](metrics), prompt)
        self.assertEqual(summarize(self.db, "2026-12-22", "2026-12-23")["status"], "no dated marks")

    def test_high_water(self):
        self.visit(31, 103)
        self.route.assert_not_called()
        self.visit(32, 101)
        self.assertEqual(self.route.call_args.args[:2], ("SELL", "trailing stop"))

    def test_early_close(self):
        self.visit(195, 100)
        self.route.assert_called_once()
        self.assertEqual(self.route.call_args.args[:2], ("SELL", "session exit"))
        self.collect.assert_not_called()
        self.model.assert_not_called()

    def test_paper_session_only(self):
        self.visit(30, 90, paper=False)
        self.visit(210, 90)
        self.visit(-1, 90)
        self.route.assert_not_called()
        self.collect.assert_not_called()
