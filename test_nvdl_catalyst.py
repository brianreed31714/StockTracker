from datetime import datetime, timedelta, timezone
import unittest
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

from nvdl_catalyst import decide, event_key, evaluate_slot, due_slot, completed_quant


class CatalystTest(unittest.TestCase):
    def setUp(self):
        now = datetime(2026, 12, 21, 16, tzinfo=timezone.utc)
        self.result = dict(novel=True, material=True, credible=True, relevant=True,
                           direction="bullish")
        self.model = Mock(return_value=self.result)
        self.args = dict(now=now, opened=now-timedelta(minutes=90),
                         close=now+timedelta(hours=5), paper=True, held=False,
                         risk_exit=False, entry_allowed=True, classify=self.model, seen=set(),
                         news=dict(title="Nvidia raises sales guidance - Reuters",
                                   source="Reuters", published=now, first_seen=now),
                         quant=dict(symbol="NVDA", end=now, score=65, price=101, vwap=100,
                                    momentum_5m=.01, momentum_15m=.02, volume_ratio=1.2),
                         quote=dict(symbol="NVDL", timestamp=now, bid=50, ask=50.05))

    def action(self, **changes):
        return decide(**{**self.args, **changes})[0]

    def evaluate(self, **changes):
        if not hasattr(self, "db"):
            self.db = sqlite3.connect(":memory:")
            self.addCleanup(self.db.close)
        args = self.args.copy()
        args.pop("seen")
        values = tuple(args.pop(k) for k in ("news", "quant", "quote"))
        args.update(collect=lambda: (*values, {}), clock=lambda: self.args["now"])
        return evaluate_slot(self.db, **{**args, **changes})

    def test_calendar_boundaries(self):
        opened = self.args["opened"]
        for minutes, count in [(390, 26), (210, 14)]:
            close = opened + timedelta(minutes=minutes)
            slots = [due_slot(opened+timedelta(minutes=i), opened, close)
                     for i in range(-1, minutes+1)]
            self.assertEqual(len(set(filter(None, slots))), count)
            self.assertIsNone(slots[-1])
            self.assertIsNone(slots[0])
        self.assertIsNone(due_slot(opened.replace(tzinfo=None), opened, close))
        self.assertIsNone(self.evaluate(paper=False))

    def test_claims_across_cycles(self):
        self.assertEqual(self.evaluate()[1], "BUY")
        again = Mock()
        self.assertIsNone(self.evaluate(collect=again))
        again.assert_not_called()
        later = self.args["now"] + timedelta(minutes=15)
        self.args["now"] = self.args["quant"]["end"] = self.args["quote"]["timestamp"] = later
        self.assertEqual(self.evaluate()[2], "duplicate or irrelevant")
        self.model.assert_called_once()
        self.assertEqual(self.db.execute("SELECT count(*) FROM nvdl_events").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(inputs) FROM nvdl_decisions").fetchone()[0], 2)

    def test_collection_failure_is_recorded(self):
        self.assertEqual(self.evaluate(collect=Mock(side_effect=TimeoutError()))[1], "HOLD")
        self.assertIsNone(self.evaluate())
        self.model.assert_not_called()
        self.assertEqual(self.db.execute("SELECT reason FROM nvdl_decisions").fetchone()[0],
                         "input failure TimeoutError")

    def test_recheck_after_model_latency(self):
        now = self.args["now"]
        self.assertEqual(self.evaluate(clock=Mock(side_effect=[now, now+timedelta(seconds=6)]))[1],
                         "HOLD")
        self.model.assert_called_once()

    def test_quant_window(self):
        now = self.args["now"]
        rows = [SimpleNamespace(symbol="NVDA", timestamp=now-timedelta(minutes=i),
                                close=100, volume=100, vwap=99) for i in range(21, -1, -1)]
        snapshot = Mock(return_value={"symbol": "NVDA"})
        def build(bars):
            return completed_quant(bars, self.args["opened"], now, snapshot, lambda s: 70)
        self.assertEqual(build(rows)["end"], now)
        snapshot.assert_called_once_with("NVDA", rows[:-1])
        self.assertIsNone(build(rows[1:]))
        rows[4].timestamp = rows[3].timestamp
        self.assertIsNone(build(rows))

    def test_long_only(self):
        self.assertEqual(self.action(), "BUY")
        self.assertEqual(self.action(held=True), "HOLD")
        self.result["direction"] = "bearish"
        self.assertEqual(self.action(), "HOLD")
        self.assertEqual(self.action(held=True), "SELL")

    def test_exits_survive_feed_loss(self):
        for change in (dict(risk_exit=True), dict(close=self.args["now"]+timedelta(minutes=15))):
            self.assertEqual(self.action(held=True, news=None, quant=None, quote=None,
                                         entry_allowed=False, **change), "SELL")
        self.assertEqual(self.action(held=True, news=None,
                                     quant=dict(self.args["quant"], score=49)), "SELL")
        self.model.assert_not_called()

    def test_duplicate_across_publishers(self):
        key = event_key("NVDA raises sales guidance - CNBC", "CNBC")
        self.assertEqual(self.action(seen={key}), "HOLD")
        self.model.assert_not_called()

    def test_preconditions_before_inference(self):
        now = self.args["now"]
        for change in (dict(paper=False, held=True, risk_exit=True), dict(entry_allowed=False),
                       dict(now=self.args["close"]), dict(quant=None), dict(news=None),
                       dict(quote=None), dict(close=now+timedelta(minutes=30))):
            self.assertEqual(self.action(**change), "HOLD")
        for field, cases in [
            ("news", [dict(published=now-timedelta(seconds=901)), dict(first_seen=now+timedelta(seconds=1)),
                      dict(source=""), dict(title="Other company news")]),
            ("quant", [dict(end=now-timedelta(seconds=91)), dict(score=float("nan")),
                       dict(symbol="NVDL"), dict(volume_ratio=1.19), dict(vwap=102)]),
            ("quote", [dict(timestamp=now-timedelta(seconds=6)), dict(symbol="NVDA"),
                       dict(bid=51), dict(ask=51), dict(ask=float("inf"))])]:
            for change in cases:
                with self.subTest(field=field, change=change):
                    self.assertEqual(self.action(**{field: dict(self.args[field], **change)}), "HOLD")
        self.model.assert_not_called()

    def test_fail_closed(self):
        for key in ("novel", "material", "credible", "relevant", "direction"):
            self.model.return_value = dict(self.result, **{key: "BUY"})
            self.assertEqual(self.action(), "HOLD")
        self.model.side_effect = TimeoutError()
        self.assertEqual(self.action(), "HOLD")
