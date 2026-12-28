"""Offline integration tests for both registered generic paper engines."""
from datetime import datetime, timedelta, timezone
import importlib
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import momentum_guard


class MomentumSafety(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 18, tzinfo=timezone.utc)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engines = []
        for version in ("v1_9_zpta_shadow", "v1_10_runtime_audit"):
            with patch.dict(os.environ, {"ALPACA_API_KEY": "test", "ALPACA_SECRET_KEY": "test"}), \
                    patch("dotenv.load_dotenv"), patch("alpaca.trading.client.TradingClient"), \
                    patch("alpaca.data.historical.stock.StockHistoricalDataClient"):
                engine = importlib.import_module("momentum_trader_" + version)
            broker = Mock()
            broker.get_orders.return_value = []
            broker.get_all_positions.return_value = []
            broker.get_clock.return_value.is_open = True
            self.enterContext(patch.multiple(
                engine, trading=broker, DB_PATH=Path(tmp.name) / version,
                utc_now=lambda: self.now, append_csv=Mock(), send_pushover=Mock(),
                log=Mock(), daily_paths=Mock(return_value={"trades": "unused"}),
                buy_counts={"SPY": 0}, sell_counts={"SPY": 0}, last_signal_bar={}, highs={},
            ))
            engine.init_db()
            self.engines.append(engine)

    def test_bar_boundaries(self):
        bars = [SimpleNamespace(timestamp=self.now + timedelta(minutes=i)) for i in (-3, -1, 0)]
        self.assertEqual(momentum_guard.completed_bars(bars, self.now), bars[:2])
        with self.assertRaises(ValueError):
            momentum_guard.completed_bars(bars[:1], self.now)

    def test_repeated_bar_and_gap_cannot_confirm_or_disable_stops(self):
        for e in self.engines:
            for minute, expected in [(0, "HOLD"), (0, "HOLD"), (5, "HOLD"), (6, "BUY")]:
                ts = self.now + timedelta(minutes=minute)
                self.assertEqual(e.decide("SPY", 75, None, 100, ts)[0], expected)
            self.assertEqual(e.decide("SPY", 75, {"avg_entry_price": 105}, 100, ts)[0], "SELL")

    def test_failed_position_read_or_orders_block_entry(self):
        for e in self.engines:
            e.trading.get_all_positions.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                e.all_positions(strict=True)
            self.assertEqual(e.place_buy("SPY", 100, "test", {}), (False, "exposure unverified"))
            e.trading.get_orders.return_value = [object()]
            self.assertEqual(e.place_buy("SPY", 100, "test", {}), (False, "orders pending"))
            e.trading.get_orders.side_effect = [[], TimeoutError()]
            self.assertEqual(e.place_buy("SPY", 100, "test", {}), (False, "fills unavailable"))
            e.trading.submit_order.assert_not_called()
            for message, gate in momentum_guard.PREFLIGHT_BLOCKS.items():
                self.assertFalse(e._order_was_attempted(message))
                self.assertEqual(e._audit_gate_reason(message), gate)

    def test_unsettled_submission_reserves_exposure(self):
        for e in self.engines:
            e.trading.submit_order.return_value.id = "buy"
            self.assertEqual(e.place_buy("SPY", 100, "test", {}), (True, "submitted"))
            e.trading.get_order_by_id.return_value = SimpleNamespace(id="buy", status="new")
            self.assertEqual(e.place_buy("QQQ", 100, "test", {}), (False, "orders pending"))
            e.trading.submit_order.assert_called_once()

    def test_no_short_sale_or_order_after_session_close(self):
        for e in self.engines:
            self.assertFalse(e.place_sell("SPY", {"qty": -1}, 100, "test")[0])
            e.trading.get_clock.return_value.is_open = False
            self.assertEqual(e.place_buy("SPY", 100, "test", {}), (False, "market closed"))
            e.trading.submit_order.assert_not_called()

    def test_late_shadow_observation_is_not_backfilled_at_shorter_horizon(self):
        for e in self.engines:
            with e.db_connect() as db:
                db.execute("INSERT INTO financial_leverage_signals "
                           "(signal_id,ts,candidate,xlf_price,fas_price,faz_price) "
                           "VALUES ('test',?,'FAS',100,100,100)",
                           ((self.now - timedelta(minutes=16)).isoformat(),))
            e.daily_paths.return_value = {"financial_leverage_outcomes": "unused"}
            e.capture_financial_leverage_outcomes({k: {"price": 101} for k in ("xlf", "fas", "faz")})
            with e.db_connect() as db:
                rows = db.execute("SELECT horizon_minutes FROM financial_leverage_outcomes")
                self.assertEqual([r[0] for r in rows], [15])

    def test_matching_position_and_realized_limit(self):
        for e in self.engines:
            buy = SimpleNamespace(id="b", side="buy", symbol="SPY", filled_qty=20,
                                  filled_avg_price=100, filled_at=self.now - timedelta(minutes=1))
            sell = SimpleNamespace(id="s", side="sell", symbol="SPY", filled_qty=10,
                                   filled_avg_price=65, filled_at=self.now)
            e.trading.get_orders.side_effect = lambda filter: [] if filter.status == "open" else [sell, buy, sell]
            self.assertEqual(e.place_buy("QQQ", 100, "test", {}), (False, "exposure unverified"))
            e.trading.get_all_positions.return_value = [SimpleNamespace(
                symbol="SPY", market_value=650, qty=10, current_price=65, avg_entry_price=100,
                unrealized_pl=-350)]
            self.assertEqual(e.place_buy("SPY", 100, "test", {}), (False, "position already open"))
            self.assertEqual(e.place_buy("QQQ", 100, "test", {}), (False, "daily realized loss limit"))
            self.assertEqual(e.realized_today(), -350)
            e.trading.submit_order.assert_not_called()

    def test_peaks_persist_and_new_buy_resets_them(self):
        for e in self.engines:
            pos = dict(qty=10, avg_entry_price=100)
            with e.db_connect() as db:
                db.execute("INSERT INTO fills VALUES ('a','1','SPY','buy',10,100)")
                self.assertEqual(momentum_guard.position_peak(db, "SPY", pos, 102), ("a", 102))
            with e.db_connect() as db:
                self.assertEqual(momentum_guard.position_peak(db, "SPY", pos, 101), ("a", 102))
                db.execute("INSERT INTO fills VALUES ('b','2','SPY','sell',10,101)")
                self.assertEqual(momentum_guard.position_peak(db, "SPY", pos, 101), (None, None))
                db.execute("INSERT INTO fills VALUES ('c','3','SPY','buy',10,100)")
                self.assertEqual(momentum_guard.position_peak(db, "SPY", pos, 99), ("c", 99))

    def test_opening_capture_cannot_route_or_raise_a_stop(self):
        for e in self.engines:
            bar = SimpleNamespace(timestamp=self.now-timedelta(minutes=1), close=109)
            with e.db_connect() as db:
                db.execute("INSERT INTO fills VALUES ('a','1','SPY','buy',10,100)")
            holdings = {"SPY": dict(qty=10, market_value=1090, avg_entry_price=100)}
            with patch.object(e, "all_positions", return_value=holdings), \
                    patch.object(e, "get_recent_bars", return_value=[bar]):
                e.opening_observations(self.now + timedelta(hours=3))
                with patch.object(e.momentum_trials, "record", side_effect=RuntimeError()):
                    e.opening_observations(self.now + timedelta(hours=3))
            with e.db_connect() as db:
                self.assertEqual(db.execute("SELECT phase FROM momentum_trials_v1").fetchone()[0], "open")
                self.assertEqual(db.execute("SELECT count(*) FROM momentum_peaks").fetchone()[0], 0)
            e.trading.submit_order.assert_not_called()

    def test_exit_requires_fresh_long_and_no_unsettled_sell(self):
        for e in self.engines:
            pos = dict(qty=10)
            e.trading.get_open_position.return_value = SimpleNamespace(symbol="SPY", qty=10, qty_available=9)
            self.assertFalse(e.place_sell("SPY", pos, 100, "test")[0])
            e.trading.get_open_position.return_value.qty_available = 10
            e.trading.get_orders.return_value = [object()]
            self.assertFalse(e.place_sell("SPY", pos, 100, "test")[0])
            e.trading.get_orders.return_value = []
            e.trading.submit_order.return_value.id = "exit"
            self.assertTrue(e.place_sell("SPY", pos, 100, "test")[0])
            e.trading.get_order_by_id.return_value = SimpleNamespace(
                id="exit", symbol="SPY", status="filled", filled_qty=10)
            self.assertFalse(e.place_sell("SPY", pos, 100, "test")[0])
            e.trading.submit_order.assert_called_once()

    def test_full_cycle_with_flat_book_records_only_shadow_observations(self):
        from contextlib import ExitStack
        for e in self.engines:
            e.trading.get_clock.return_value.next_close = self.now + timedelta(hours=3)
            bars = [SimpleNamespace(timestamp=self.now-timedelta(minutes=m), high=101,
                                    low=99, close=100, volume=100) for m in range(30,0,-1)]
            with ExitStack() as stack:
                stack.enter_context(patch.object(e.zpta_specialist, "ZPTA_SHADOW_ENABLED", False))
                stack.enter_context(patch.multiple(
                    e, get_recent_bars=Mock(return_value=bars), geo_snapshot=Mock(return_value={"score_adjustment":0}),
                    fetch_vix=Mock(return_value={"level":15}), market_regime_shadow=Mock(
                        return_value={"state":"NEUTRAL", "score":50}), maybe_log_market_regime=Mock(),
                    financial_leverage_shadow=Mock(return_value={"candidate":None, "score":0}),
                    maybe_log_financial_leverage_shadow=Mock(), maybe_log_financial_leverage_signal=Mock(),
                    premarket_context_adjustment=Mock(return_value=0), write_state=Mock(),
                    daily_paths=Mock(return_value={"decisions":"unused"})))
                e.run_once()
                e.trading.submit_order.assert_not_called()
                with e.db_connect() as db:
                    count = db.execute("SELECT COUNT(*) FROM momentum_trials_v1").fetchone()[0]
                    self.assertEqual(count, len(e.TRADE_SYMBOLS))
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 0)
