from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from research.exit_attribution import summarize_exits
from research.paper_performance import load_reports, replay, sensitivity, summarize


class PaperPerformance(unittest.TestCase):
    def report(self, day, wins, losses, pnl, cost=None):
        return dict(review_date=day, quality="LIMITED", paper_only=True,
                    schema="stocktracker_sanitized_summary_v1",
                    coverage=dict(database_available=True),
                    daily=dict(wins=wins, losses=losses, closed_trades=wins+losses,
                               realized_pnl_usd=pnl, decision_rows=10),
                    invested_capital=dict(status="MODELED_LOCAL_CLOSED_LOTS_ONLY",
                                          daily_closed_lot_cost_basis_usd=cost))

    def test_trade_weighting_matched_cost_and_drawdown(self):
        result = summarize([self.report("2026-10-01", 1, 0, 100),
                            self.report("2026-10-02", 0, 3, -150, 3000),
                            self.report("2026-10-05", 1, 0, 10, 500)])
        self.assertEqual(result["win_pct"], 40)
        self.assertEqual(result["usd_per_close"], -8)
        self.assertEqual(result["realized_on_sold_cost_pct"], -4)
        self.assertEqual(result["max_realized_drawdown_usd"], 150)
        self.assertEqual(result["cost_matched_closes"], 4)
        self.assertEqual(result["break_even_avg_win_over_avg_loss"], 1.5)

    def test_load_refuses_nonpaper_stale_invalid_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "2026-10-01.json"
            for patch in (dict(paper_only=False), dict(review_date="2026-10-02"),
                          dict(coverage=dict(database_available=False)),
                          dict(daily=dict(wins=2, losses=0, closed_trades=1,
                                          decision_rows=10, realized_pnl_usd=50))):
                report = self.report(path.stem, 1, 0, 50)
                path.write_text(json.dumps(report | patch))
                with self.assertRaises(ValueError):
                    load_reports(directory)

    def test_next_observation_once_and_cost_per_side(self):
        start = datetime(2026, 10, 1, 14, tzinfo=timezone.utc)
        def row(m, p):
            return dict(ts=(start + timedelta(minutes=m)).isoformat(), symbol="SPY",
                        reason="no position;", decision="HOLD", price=p, score=71)
        rows = [row(0, 80), row(1, 95), row(2, 100), row(32, 101), row(33, 105)]
        result = sensitivity(list(replay(rows, 70, 2)))
        self.assertEqual(result["signals"], 1)
        self.assertEqual(result["5bps_per_side"]["mean_pct"], .9)
        self.assertEqual(list(replay(rows[:3], 70, 2)), [None])
        self.assertEqual(list(replay([rows[0], rows[2]], 70, 2)), [])

    def test_ambiguous_exits_do_not_receive_reason(self):
        row = dict(symbol="XOM", ts="time", pnl=-5)
        fill = dict(symbol="XOM", ts="time", alpaca_order_id="a", side="sell")
        order = dict(symbol="XOM", alpaca_order_id="a", side="sell", reason="hard stop -2%")
        result = summarize_exits([row], [fill], [order])
        self.assertEqual(result["HARD_STOP"]["realized_usd"], -5)
        for fills, orders in (([fill, fill], [order]), ([fill], [order, order]), ([], [])):
            result = summarize_exits([row], fills, orders)
            self.assertEqual(result["UNMATCHED"]["closes"], 1)
