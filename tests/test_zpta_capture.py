import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from research.zpta_capture import poll, sample, schedule, stock_eod, STEP, UTC


DAY = date(2025, 12, 15)


def fixture(url, **params):
    if url.endswith("/calendar"):
        return [{"date": str(DAY), "open": "09:30", "close": "16:00"}]
    if "/assets/" in url:
        return dict(id="66ed2a8d-cd25-4fc8-ba2f-c74d1c0abe8f", symbol="ZPTA",
                    name="Zapata", status="active", exchange="OTC", tradable=False)
    kind = url.split("/")[-1]
    return {"symbol": "ZPTA", kind: [dict(t=params["start"] if kind == "bars" else params["end"],
                                          p=.5, s=100, bp=.48, ap=.51, o=.5, h=.52, l=.45, c=.49, v=500)]}


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.slots = schedule(DAY, fixture)
        self.open = self.slots[0]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "research.db"

    def test_calendar(self):
        self.assertEqual(len(self.slots), 14)
        self.assertEqual(self.open.astimezone(UTC).hour, 14)
        self.assertEqual(self.slots[-1].hour, 16)
        self.assertEqual(schedule(DAY, lambda *a, **k: []), [])
        early = schedule(DAY, lambda *a, **k: [dict(date=str(DAY), open="09:30", close="13:00")])
        self.assertEqual(len(early), 8)
        with self.assertRaises(ValueError):
            schedule(date(2025, 7, 7), fixture)

    def test_no_backfill_restart_and_eod(self):
        self.assertIsNone(stock_eod(self.path, DAY)["valid"])
        self.assertFalse(self.path.exists())
        poll(self.path, self.open, fixture)
        poll(self.path, self.open, fixture)
        poll(self.path, self.open + STEP + timedelta(minutes=2), fixture)
        poll(self.path, self.slots[-1], fixture)
        report = stock_eod(self.path, DAY)
        self.assertEqual((report["expected"], report["attempted"], report["valid"]), (14, 2, 2))
        self.assertEqual(len(report["missed"]), 12)
        self.assertEqual(report["missed"], report["gaps"])
        self.assertEqual(report["artifact"], str(self.path.resolve()))

    def test_nanosecond_cutoffs(self):
        def run(stamp):
            def get(url, **params):
                obj = fixture(url, **params)
                if url.endswith(("/quotes", "/trades", "/bars")):
                    kind = url.split("/")[-1]
                    obj[kind][0]["t"] = stamp if kind != "bars" else "2025-12-15T14:30:00.000000001Z"
                return obj
            return sample(self.slots[1], self.open, get)
        self.assertTrue(run("2025-12-15T14:59:59.999999999Z")["valid"])
        self.assertTrue(run("2025-12-15T15:00:00.000000000Z")["valid"])
        row = run("2025-12-15T15:00:00.000000001Z")
        self.assertFalse(row["valid"])
        for key in ("trade", "quote", "bar"):
            self.assertIsNone(row[key])

    def test_actual_trade(self):
        row = sample(self.slots[1], self.open, fixture)
        self.assertTrue(row["valid"])
        self.assertEqual(row["trade"]["price"], .5)
        self.assertEqual(row["quote"]["bid"], .48)
        self.assertEqual(row["bar"]["volume"], 500)
        self.assertEqual(row["flags"], [])

    def test_stale(self):
        def stale(url, **params):
            if url.endswith(("/trades", "/quotes")):
                params["end"] = self.open.isoformat()
            return fixture(url, **params)
        row = sample(self.slots[1], self.open, stale)
        self.assertFalse(row["valid"])
        self.assertIn("STALE_TRADE", row["flags"])
        self.assertIn("STALE_QUOTE", row["flags"])
        self.assertIn("NO_INTERVAL_TRADE", row["flags"])

    def test_denied_delayed_never_valid(self):
        def denied(url, **params):
            if "yahoo" in url:
                return {"chart": {"result": [dict(
                    meta=dict(symbol="ZPTA", exchangeName="OQB", dataGranularity="30m"),
                    timestamp=[params["period1"]],
                    indicators={"quote": [dict(open=[1], high=[2], low=[1], close=[2], volume=[10])]})]}}
            if "/assets/" in url:
                return fixture(url, **params)
            raise ValueError("HTTP_403")
        row = sample(self.slots[1], self.open, denied)
        self.assertIsNone(row["trade"])
        self.assertFalse(row["valid"])
        self.assertEqual(row["delayed_bar"]["volume"], 10)
        self.assertIn("TRADE_FAILURE_HTTP_403", row["flags"])

    def test_empty_future_and_wrong_symbol(self):
        def empty(url, **params):
            if url.endswith("/trades"):
                return dict(symbol="ZPTA", trades=[])
            return fixture(url, **params)
        self.assertIn("NO_TRADES", sample(self.open, self.open, empty)["flags"])
        def future(url, **params):
            params["end"] = self.slots[1].isoformat()
            return fixture(url, **params)
        self.assertFalse(sample(self.open, self.open, future)["valid"])
        self.assertFalse(sample(self.open, self.open, lambda *a, **kw: {"symbol": "OTHER"})["valid"])
