import sqlite3
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import Mock

from nvdl_runtime import tick, wake_target


class RuntimeTests(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.open = datetime(2026, 12, 21, 14, 30, tzinfo=timezone.utc)
        self.close = self.open + timedelta(minutes=210)
        self.route, self.model = Mock(), Mock()
        self.collect = Mock(return_value=(None, None, None, {"quant": "incomplete regular window"}))

    def visit(self, minute, price=None, paper=True):
        now = self.open + timedelta(minutes=minute)
        positions = {} if price is None else {
            "NVDL": dict(qty=1, avg_entry_price=100, current_price=price)}
        return tick(self.db, now=now, opened=self.open, close=self.close, paper=paper,
                    positions=positions, limits=dict(stop=.02, take=.05, activation=.01, trail=.0125),
                    entry_allowed=True, collect=self.collect, classify=self.model,
                    clock=lambda: now, route=self.route)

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
