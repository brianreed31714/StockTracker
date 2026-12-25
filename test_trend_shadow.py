import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import trend_shadow as study


class ShadowTests(unittest.TestCase):
    def test_closed_only(self):
        t = study.Trend(1)
        n = study.PERIODS[-1]
        for i in range(n):
            self.assertIsNone(t.observe(i * 60, i + 1))
        data = t.observe(n * 60, 0.01)
        self.assertEqual(data["direction"], 1)
        self.assertEqual(data["persistence"], 1)
        self.assertGreater(data["spread_pct"], 0)
        self.assertEqual(data, t.observe(n * 60 + 59, 10000))
        self.assertIsNone(t.observe(10**9))

    def test_filter(self):
        bull, bear = {"direction": 1}, {"direction": -1}
        self.assertEqual(study.verdict([bull, None]), "UNKNOWN")
        self.assertEqual(study.verdict([bull, bear]), "SKIP")
        self.assertEqual(study.verdict([bull, bull]), "KEEP")

    def test_outcomes(self):
        stats = study.summarize([("KEEP", 2), ("SKIP", -5), ("SKIP", 1), ("UNKNOWN", -2)])
        self.assertEqual(stats["ALL"]["closed_drawdown_usd"], 6)
        self.assertEqual(stats["SKIP"]["wins"], 1)
        self.assertEqual(stats["SKIP"]["losses"], 1)
        self.assertEqual(stats["FILTERED"]["pnl_usd"], 0)

    def test_replay(self):
        events = [(i * 60, "A", 2000 - i, "m", "BUY", i, (i * 60 + 1, -1))
                  for i in range(study.MINUTES[1] * study.PERIODS[-1] + 1)]
        stats = study.replay(events, io.StringIO())
        self.assertEqual(stats["closed"]["m"]["SKIP"]["count"], 1)

    def test_database(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "trader.sqlite3"
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE decisions(id,ts,symbol,price,decision);
                CREATE TABLE decision_funnel(event_id,ts,symbol,side,final_disposition);
                CREATE TABLE orders(alpaca_order_id,ts,price);
                CREATE TABLE fills(ts,symbol,side,qty,price,alpaca_order_id);
                INSERT INTO decisions VALUES ('a','2026-01-01','A',10,'BUY');
                INSERT INTO decision_funnel VALUES ('b','2026-01-01','B','BUY','BLOCKED');
                INSERT INTO orders VALUES ('x','2026-01-01',10);
                INSERT INTO fills VALUES ('2026-01-01','A','buy',2,10,'x'),
                    ('2026-01-02','A','sell',1,11,'y'),('2026-01-03','A','sell',1,12,'z');
            """)
            db.close()
            before = path.read_bytes()
            out = io.StringIO()
            report = study.replay(study.read_events(path), out)
            self.assertEqual(before, path.read_bytes())
            self.assertEqual(report["closed"]["stocks"]["UNKNOWN"]["pnl_usd"], 3)
            self.assertEqual(report["coverage"]["GATE_BLOCKED/UNKNOWN"], 1)
            self.assertEqual(json.loads(out.getvalue().splitlines()[0])["reference"], "a")
