from datetime import datetime, timedelta, timezone
import sqlite3
from types import SimpleNamespace as Row
from unittest import TestCase
from unittest.mock import Mock

from alpaca.common.enums import BaseURL
from nvdl_orders import route, exposure_confirmed


class PaperOrders(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE orders(id,ts,symbol,side,qty,price,notional,reason,alpaca_order_id)")
        self.now = datetime(2026, 12, 21, 16, tzinfo=timezone.utc)
        self.close = self.now + timedelta(hours=5)
        self.client = c = Mock(_sandbox=True, _base_url=BaseURL.TRADING_PAPER)
        c.get_orders.return_value = []
        c.get_all_positions.return_value = []
        c.get_clock.return_value = Row(is_open=True, next_close=self.close)
        c.get_account.return_value = Row(cash="5000", trading_blocked=False, account_blocked=False)
        c.submit_order.return_value = Row(id="paper-id")
        self.quote = dict(symbol="NVDL", ask=50, bid=49.99, ask_size=30, timestamp=self.now)
        self.limits = dict(positions=4, exposure=10000, trade=2500, trades=12, loss=300)

    def send(self, **change):
        params = dict(client=self.client, paper=True, action="BUY", reason="fixture",
                      opened=self.now-timedelta(minutes=90), close=self.close, clock=lambda: self.now,
                      quote=lambda: self.quote, limits=self.limits, trades=lambda: 0,
                      realized=lambda: 0, record=Mock())
        return route(self.db, **{**params, **change})

    def test_endpoint(self):
        self.assertEqual(self.send(paper=False), "route denied")
        self.client._base_url = BaseURL.TRADING_LIVE
        self.assertEqual(self.send(), "route denied")
        self.client.submit_order.assert_not_called()

    def test_exposure_cash_and_limits(self):
        self.assertEqual(self.send(trades=lambda: 11), "daily limit")
        self.assertEqual(self.send(realized=lambda: -300), "daily limit")
        self.client.get_all_positions.return_value = [Row(symbol="NVDA", market_value="9990")]
        self.assertEqual(self.send(), "insufficient size")
        self.client.get_all_positions.return_value = []
        self.client.get_account.return_value.cash = "40"
        self.assertEqual(self.send(), "insufficient size")
        self.client.submit_order.assert_not_called()

    def test_partial_fill_exit(self):
        self.assertEqual(self.send(), "submitted")
        buy = self.client.submit_order.call_args.kwargs["order_data"]
        self.assertEqual((buy.symbol, buy.qty, buy.limit_price), ("NVDL", 9, 50.03))
        self.assertEqual(self.send(), "already claimed")
        self.client.get_all_positions.return_value = [Row(symbol="NVDL", qty="2", qty_available="2",
                                                          current_price=49)]
        self.assertEqual(self.send(action="SELL"), "unverified quantity")
        fill = Row(id="paper-id", filled_qty="2", client_order_id=buy.client_order_id, side="buy",
                   symbol="NVDL", status="canceled")
        self.client.get_orders.side_effect = [[], [fill]]
        self.assertEqual(self.send(action="SELL"), "submitted")
        sell = self.client.submit_order.call_args.kwargs["order_data"]
        self.assertEqual((sell.symbol, sell.qty, sell.side), ("NVDL", 2, "sell"))
        self.assertEqual(self.db.execute("select count(*) from orders").fetchone()[0], 2)
        self.client.get_orders.side_effect = None
        self.client.get_order_by_id.return_value = Row(client_order_id=sell.client_order_id,
                                                       symbol="NVDL", status="new")
        self.assertEqual(self.send(action="SELL"), "unresolved exit")
        self.client.get_order_by_id.return_value.status = "filled"
        self.assertEqual(self.send(action="SELL"), "exit history pending")
        self.assertEqual(self.client.submit_order.call_count, 2)

    def test_ambiguous_exit_blocks_next_minute(self):
        self.send()
        self.db.execute("INSERT INTO nvdl_routes VALUES(?,?,?,?,NULL)",
                        ("unconfirmed", self.now.isoformat(), "SELL", "stop"))
        self.client.get_all_positions.return_value = [Row(symbol="NVDL", qty="3")]
        self.now += timedelta(minutes=1)
        self.assertEqual(self.send(action="SELL"), "unresolved exit")
        self.client.submit_order.assert_called_once()

    def test_timeout_not_replayed(self):
        self.client.submit_order.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.send()
        self.assertEqual(self.send(), "already claimed")
        self.client.submit_order.assert_called_once()
        self.assertFalse(exposure_confirmed(self.db, self.client, {}, "2026-12-21"))

    def test_pending_capital(self):
        self.send()
        order = Row(symbol="NVDL", status="partially_filled", filled_qty="3", id="paper-id",
                    client_order_id="nvdl1-2026-12-21-buy", side="buy")
        self.client.get_order_by_id.return_value = order
        def check(pos):
            return exposure_confirmed(self.db, self.client, pos, "2026-12-21")
        self.assertFalse(check({"NVDL": {"qty": 3}}))
        order.status = "canceled"
        self.assertFalse(check({}))
        self.assertTrue(check({"NVDL": {"qty": 3}}))

    def test_carried_partial_exit_next_open(self):
        from nvdl_runtime import tick
        self.send()
        prior = self.now
        buy = Row(id="paper-id", client_order_id="nvdl1-2026-12-21-buy", symbol="NVDL",
                  side="buy", filled_qty="5", status="canceled")
        sell = Row(id="prior-exit", client_order_id="nvdl1-2026-12-21-sell-2059", symbol="NVDL",
                   side="sell", filled_qty="3", status="expired")
        with self.db:
            self.db.execute("INSERT INTO nvdl_routes VALUES(?,?,?,?,?)",
                            (sell.client_order_id, "2026-12-21T20:59:00+00:00", "SELL", "stop", sell.id))
        self.now = prior + timedelta(days=1) - timedelta(minutes=90)
        self.close += timedelta(days=1)
        c = self.client
        c.get_clock.return_value.next_close = self.close
        c.get_order_by_id.side_effect = {buy.id:buy, sell.id:sell}.__getitem__
        c.get_all_positions.return_value = [Row(symbol="NVDL", qty="2", qty_available="2", current_price=49)]
        pos = {"NVDL": dict(qty=2, current_price=49, avg_entry_price=50, unrealized_pl=-2)}
        self.assertTrue(exposure_confirmed(self.db, c, pos, "2026-12-22"))
        self.assertFalse(exposure_confirmed(self.db, c, {}, "2026-12-22"))
        c.get_orders.side_effect = [[], [sell, buy]]
        c.submit_order.return_value = Row(id="today-exit")
        outcomes = []
        tick(self.db, now=self.now, opened=self.now, close=self.close, paper=True, positions=pos,
             limits=dict(stop=.02, take=.05, activation=.01, trail=.01), entry_allowed=False,
             drain=True, collect=Mock(), classify=Mock(), clock=lambda:self.now,
             route=lambda side, reason, at: outcomes.append(self.send(action=side,opened=at)))
        self.assertEqual(outcomes, ["submitted"])
        self.assertLess(c.get_orders.call_args.kwargs["filter"].after, prior)
        req = c.submit_order.call_args.kwargs["order_data"]
        self.assertEqual((req.side, req.qty, req.client_order_id), ("sell",2,"nvdl1-2026-12-22-sell-1430"))

    def test_unknown_prior_order_blocks_entry_and_exit(self):
        self.client.submit_order.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.send()
        self.now += timedelta(days=1)
        self.close += timedelta(days=1)
        self.assertEqual(self.send(), "prior exposure unresolved")
        self.client.get_all_positions.return_value = [Row(symbol="NVDL",qty="1")]
        self.assertEqual(self.send(action="SELL"), "unverified quantity")
        self.client.submit_order.assert_called_once()

    def test_pending_stale_and_closed(self):
        self.client.get_orders.return_value = [Row(symbol="NVDL")]
        self.assertEqual(self.send(), "pending order")
        self.client.get_orders.return_value = []
        self.quote["timestamp"] -= timedelta(seconds=6)
        self.assertEqual(self.send(), "invalid quote")
        self.quote["timestamp"] = self.now
        self.client.get_clock.return_value.is_open = False
        self.assertEqual(self.send(), "session or quote changed")
        self.client.submit_order.assert_not_called()
