import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from research.momentum_trials import atr_fraction, record, summary, MINUTE


class Trials(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.start = datetime(2026, 12, 22, 14, 30, tzinfo=timezone.utc)
        self.close = self.start + 390 * MINUTE
        self.limits = dict(total=10000, trade=2500, positions=4, stop=.02, take=.03,
                           activation=.01, trail=.0125)

    def report(self):
        return summary(self.db, "2026-12-22", self.limits)

    def point(self, minute, price, signal=False, spy=True, lag=65, atr=.01):
        bar = self.start + minute * MINUTE
        sample = dict(symbol="NVDA", price=price, atr=atr, bar_time=bar.isoformat(),
                      decision="BUY" if signal else "HOLD", momentum_5m=.001, momentum_15m=.005)
        samples = [sample]
        if spy:
            samples.append(dict(sample, symbol="SPY", price=100, momentum_15m=.01, decision="HOLD"))
        record(self.db, now=bar+timedelta(seconds=lag), close=self.close, samples=samples,
               positions={"QQQ": {"market_value": 4000}}, limits=self.limits)

    def test_immutable_signal_inputs_and_matched_next_bar_costs(self):
        self.point(25, 80, True)
        self.point(25, 90, True, atr=.002)
        self.point(26, 100)
        self.point(56, 101)
        result = self.report()["entry_30m"]
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["mean_pct_by_one_way_bps"]["5"],
                         dict(baseline=.9, volatility=.45, overlap=.36, trend=0, cash=0, spy=-.1))
        self.assertEqual(result["mean_pct_by_one_way_bps"]["10"]["baseline"], .8)

    def test_missing_spy_is_unknown_and_later_cross_cannot_replace_it(self):
        self.assertEqual(self.report()["status"], "NO_OBSERVATIONS")
        self.point(25, 99, True, False)
        self.point(26, 100, True)
        self.point(27, 102)
        self.point(56, 103)
        self.point(57, 104)
        self.assertEqual(self.report()["entry_30m"]["unresolved"], 1)

    def test_late_signal_cannot_use_already_closed_entry_bar(self):
        self.point(25, 99, True, lag=125)
        self.point(26, 100, lag=90)
        self.point(56, 101)
        self.assertEqual(self.report()["entry_30m"]["matched"], 0)

    def test_atr_gaps_and_overnight_windows(self):
        bars = [SimpleNamespace(timestamp=self.start + i*MINUTE, high=101, low=99, close=100)
                for i in range(15)]
        self.assertEqual(atr_fraction(bars), .02)
        bars[1].timestamp += MINUTE
        self.assertIsNone(atr_fraction(bars))
        self.assertIsNone(atr_fraction(bars[:10]))

    def carry(self, minute, price, holding="buy"):
        bar = self.start + minute*MINUTE
        close = self.close - timedelta(days=1) if minute < 0 else self.close
        record(self.db, now=bar+timedelta(seconds=62), close=close, limits=self.limits,
               samples=[dict(symbol="XOM", price=price, bar_time=bar.isoformat(),
                             _holding=holding, _peak=100)], positions={"XOM": dict(
                   market_value=100, avg_entry_price=100)}, warmup=0 <= minute < 19)

    def test_open_gap_exit_uses_next_mark_and_requires_continuity(self):
        self.carry(-1053, 100)
        self.carry(0, 97)
        self.carry(1, 96)
        self.carry(19, 94)
        self.assertEqual(self.report()["overnight"]["matched"], 0)
        for m in range(2,19):
            self.carry(m, 95)
        self.assertEqual(self.report()["overnight"]["mean_pct_at_5bps_sell"],
                         dict(warmup=-6.05, early=-4.05, preclose=-.05))
        self.db.execute("UPDATE momentum_trials_v1 SET entry_id='different' WHERE phase='regular'")
        self.assertEqual(self.report()["overnight"]["matched"], 0)

    def test_validation_never_backfills_or_promotes(self):
        from research.momentum_trials import validation
        self.point(25, 80, True)
        self.point(26, 100)
        self.point(56, 101)
        originals = self.db.execute("SELECT * FROM momentum_trials_v1").fetchall()
        for i in range(1,40):
            for row in originals:
                values = list(row)
                values[0] = (self.start.date() + timedelta(days=i)).isoformat()
                values[2] += i*86400
                values[3] += i*86400
                self.db.execute("INSERT INTO momentum_trials_v1 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",values)
        report = validation(self.db, "2027-01-29")
        self.assertIsNone(report["holdout"])
        self.assertEqual(len(report["windows"]), 2)
        report = validation(self.db, "2027-01-30")
        self.assertEqual(report["holdout"]["matched"], 10)
        self.assertEqual(report["holdout"]["mean_pct"]["baseline_10bps"], .8)
        self.assertEqual(report["promotion"], "DISABLED")
