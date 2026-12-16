import tempfile
import sqlite3
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from stock_close import NY, REGISTRY, UNIVERSE, render, reserve
from stock_snapshot import collect


def sample(hour=16):
    close = datetime(2026, 12, 15, hour, tzinfo=NY)
    def fill(i, side, price):
        return dict(source="StockTracker", strategy="Momentum", symbol="AAPL",
                    id=str(i), ts=close-timedelta(minutes=3-i), side=side, qty=1, price=price)
    return dict(source="StockTracker", paper=True, symbols=sorted(UNIVERSE),
                observations={"Financial leverage": 0, "ZPTA": 0},
                open=close.replace(hour=9, minute=30), close=close, observed=close,
                fills=[fill(1,"buy",100), fill(2,"sell",101)], positions=[],
                activity={name:dict(source="StockTracker", symbols=sorted(symbols),
                                    count=1, latest=close) for name,symbols in REGISTRY.items()})


class CloseTests(unittest.TestCase):
    def test_partition_at_collection(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE decisions(symbol, ts);
            CREATE TABLE regime_decision_shadow(symbol, ts);
            CREATE TABLE financial_leverage_signals(candidate, ts);
            CREATE TABLE financial_leverage_shadow(ts);
            CREATE TABLE zpta_observations(ts);
            CREATE TABLE zpta_shadow_trades(entry_ts);
            CREATE TABLE fills(alpaca_order_id,ts,symbol,side,qty,price);
            CREATE TABLE combined_metrics(total);
            INSERT INTO combined_metrics VALUES(999999);
            BEGIN;
        """)
        data = sample()
        cfg = dict(TRADE_SYMBOLS=",".join(sorted(UNIVERSE)), PUSHOVER_STOCK_EOD_ENABLED="0",
                   REGIME_SHADOW_ENABLED="1", FIN_LEVERAGE_SHADOW_ENABLED="1", ZPTA_SHADOW_ENABLED="1")
        orders = []
        parts = []
        def read():
            return render(collect(db, cfg, (data["open"], data["close"]), data["observed"], [], orders, executions=parts))
        for f in data["fills"]:
            db.execute("INSERT INTO fills VALUES(?,?,?,?,?,?)",
                       (f["id"], f["ts"].isoformat(), f["symbol"], f["side"], f["qty"], f["price"]))
            orders.append(dict(id=f["id"], symbol=f["symbol"], side=f["side"], asset_class="us_equity",
                               status="filled", filled_at=f["ts"].isoformat(), filled_qty="1", filled_avg_price=str(f["price"])))
            for part in ("0.3", "0.7"):
                parts.append(dict(id=f["id"]+part, order_id=f["id"], symbol=f["symbol"],
                                  side=f["side"], transaction_time=f["ts"].isoformat(),
                                  activity_type="FILL", qty=part, price=str(f["price"])))
        self.assertIn("2 filled orders", read())
        self.assertIn("gross realized", read())
        self.assertIn("Net P&L and net return unavailable", read())
        self.assertIn("Momentum | DATA GAP", read())
        for state in ("partially_filled", "canceled"):
            orders[0]["status"] = state
            with self.assertRaisesRegex(ValueError, "partial"):
                read()
        orders[0]["status"] = "filled"
        saved = parts[0]
        for updates, reason in ((dict(transaction_time=(data["open"]-timedelta(days=1)).isoformat()),"cross-session"),
                                (dict(qty="0.29"),"quantity"), (dict(price="101"),"average"),
                                (dict(id=parts[1]["id"]),"duplicate execution")):
            parts[0] = dict(saved, **updates)
            with self.assertRaisesRegex(ValueError, reason):
                read()
        parts[0] = saved
        db.execute("SAVEPOINT bad_ledger")
        db.execute("INSERT INTO fills SELECT * FROM fills LIMIT 1")
        with self.assertRaisesRegex(ValueError, "duplicate aggregate"):
            read()
        db.execute("ROLLBACK TO bad_ledger")
        db.execute("DROP TABLE decisions")
        with self.assertRaisesRegex(ValueError, "ledger table"):
            read()
        db.execute("ROLLBACK TO bad_ledger")
        db.execute("RELEASE bad_ledger")
        self.assertIn("+1.0000%", read())
        self.assertNotIn("999999", read())
        last = orders[1]["filled_at"]
        end = "2026-12-15T21:00:00.000000000Z"
        orders[1]["filled_at"] = end
        db.execute("UPDATE fills SET ts=? WHERE alpaca_order_id='2'", (end,))
        parts[-1]["transaction_time"] = end
        self.assertIn("2 filled orders", read())
        for obj, key in ((parts[-1], "transaction_time"), (orders[1], "filled_at")):
            obj[key] = "2026-12-15T21:00:00.000000001Z"
            with self.assertRaisesRegex(ValueError, "precision"):
                read()
            obj[key] = end
        db.execute("UPDATE fills SET ts=? WHERE alpaca_order_id='2'", ("2026-12-15T20:59:00.123456002Z",))
        orders[1]["filled_at"] = "2026-12-15T20:59:00.123456001Z"
        with self.assertRaisesRegex(ValueError, "precision"):
            read()
        orders[1]["filled_at"] = "2026-12-15T20:59:00.123456Z"
        with self.assertRaisesRegex(ValueError, "precision"):
            read()
        db.execute("UPDATE fills SET ts=? WHERE alpaca_order_id='2'", (last,))
        parts[-1]["transaction_time"] = orders[1]["filled_at"] = last
        original = orders[0]["filled_at"]
        orders[0]["filled_at"] = data["close"].isoformat()
        with self.assertRaises(ValueError):
            read()
        orders[0]["filled_at"] = (data["fills"][0]["ts"]+timedelta(microseconds=1)).isoformat()
        with self.assertRaisesRegex(ValueError, "aggregate timestamp mismatch"):
            read()
        orders[0]["filled_at"] = original
        for extra in (dict(orders[0], id="negative", filled_qty="-1", filled_at=None),
                      dict(orders[0], id="zero", filled_qty="0"),
                      dict(orders[0], filled_qty="0", filled_at=None)):
            with self.subTest(extra=extra):
                orders.append(extra)
                with self.assertRaises(ValueError):
                    read()
                orders.pop()
        orders.append(dict(orders[0], id="pending", filled_qty="0", filled_at=None))
        self.assertIn("+1.0000%", read())
        orders[0]["asset_class"] = "crypto"
        with self.assertRaises(ValueError):
            read()
        orders[0]["asset_class"] = "us_equity"
        db.execute("INSERT INTO decisions VALUES('BTC',?)", (data["close"].isoformat(),))
        with self.assertRaises(ValueError):
            read()

    def test_exact_activity_and_observation_windows(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE decisions(symbol, ts);
            CREATE TABLE regime_decision_shadow(symbol, ts);
            CREATE TABLE financial_leverage_signals(candidate, ts);
            CREATE TABLE financial_leverage_shadow(ts);
            CREATE TABLE zpta_observations(ts);
            CREATE TABLE zpta_shadow_trades(entry_ts);
            CREATE TABLE fills(alpaca_order_id,ts,symbol,side,qty,price);
            BEGIN;
        """)
        data = sample()
        cfg = dict(TRADE_SYMBOLS=",".join(sorted(UNIVERSE)), PUSHOVER_STOCK_EOD_ENABLED="0",
                   REGIME_SHADOW_ENABLED="1", FIN_LEVERAGE_SHADOW_ENABLED="1", ZPTA_SHADOW_ENABLED="1")
        def read():
            return collect(db, cfg, (data["open"], data["close"]), data["close"], [], [], executions=[])
        for table in ("financial_leverage_shadow", "zpta_observations", "decisions"):
            insert = f"INSERT INTO {table}(ts) VALUES(?)"
            if table == "decisions":
                insert = "INSERT INTO decisions VALUES('AAPL',?)"
            for value in ("14:29:59.999999Z", "14:30:00.000000000Z",
                          "16:00:00-05:00", "21:00:00.000001Z"):
                db.execute(insert, ("2026-12-15T"+value,))
            result = read()
            counts = {"financial_leverage_shadow":result["observations"]["Financial leverage"],
                      "zpta_observations":result["observations"]["ZPTA"],
                      "decisions":result["activity"]["Momentum"]["count"]}
            self.assertEqual(counts[table], 2)
            for bad in (None, "invalid", "2026-12-15T14:30:00",
                        "2026-12-15T14:29:59.999999999Z", "2026-12-15T21:00:00.000000001Z"):
                with self.subTest(table=table, bad=bad):
                    db.execute("SAVEPOINT invalid_ts")
                    db.execute(insert, (bad,))
                    with self.assertRaises(ValueError):
                        read()
                    db.execute("ROLLBACK TO invalid_ts")
                    db.execute("RELEASE invalid_ts")

    def test_one_shot_rows_cannot_hide_trades(self):
        for key in ("fills", "positions"):
            data = sample()
            data[key] = iter(data[key])
            with self.assertRaises(ValueError):
                render(data)

    def test_scope_and_cost(self):
        text = render(sample())
        self.assertIn("+1.0000%", text)
        self.assertIn("AAPL sell", text)
        self.assertNotIn("Crypto", text)

    def test_mixed_source_rejected(self):
        for key, value in (("source","CryptoTracker"), ("symbol","BTC"),
                           ("strategy","ZPTA"), ("combined",100), ("qty",float("nan"))):
            data = sample()
            data["fills"][1][key] = value
            with self.assertRaises(ValueError):
                render(data)
        data = sample()
        data["activity"]["ZPTA"]["source"] = "CryptoTracker"
        with self.assertRaises(ValueError):
            render(data)
        data = sample()
        data["positions"].append(dict(source="CryptoTracker", strategy="Momentum",
                                      symbol="AAPL", qty=1, unrealized=100))
        with self.assertRaises(ValueError):
            render(data)

    def test_missing_and_stale(self):
        data = sample()
        data["activity"]["ZPTA"].update(count=None, latest=None)
        data["activity"]["Momentum"]["latest"] -= timedelta(minutes=9)
        self.assertIn("unknown shadow entries", render(data))
        self.assertIn("Financial leverage | DATA GAP", render(data))
        self.assertIn("ZPTA | DATA GAP", render(data))
        self.assertIn("missing or stale", render(data))
        del data["activity"]["Regime"]
        with self.assertRaises(ValueError):
            render(data)

    def test_paper_date_inventory_and_duplicate(self):
        for change in (lambda d: d.update(paper=False),
                       lambda d: d.update(observed=d["close"]-timedelta(seconds=1)),
                       lambda d: d["fills"].pop(),
                       lambda d: d["fills"].append(d["fills"][0]),
                       lambda d: d["activity"]["Regime"].update(latest=d["open"]-timedelta(days=1))):
            data = sample()
            change(data)
            with self.assertRaises(ValueError):
                render(data)

    def test_early_close_and_rendered_output(self):
        data = sample(13)
        text = render(data)
        self.assertIn("10:00:00 PT", text)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                reserve(data, text+"\\nCombined P&L", tmp, data["close"])
            with self.assertRaises(ValueError):
                reserve(data, text, tmp, data["close"]+timedelta(minutes=10,seconds=1))
            self.assertFalse(list(Path(tmp).iterdir()))
            reserve(data, text, tmp, data["close"]+timedelta(minutes=10))
            with self.assertRaises(FileExistsError):
                reserve(data, text, tmp, data["close"]+timedelta(minutes=10))


class PrecisionAuditTests(unittest.TestCase):
    def setUp(self):
        self.order = dict(id="a", symbol="AAPL", asset_class="us_equity", side="buy",
                          status="filled", filled_qty="1", filled_avg_price="10",
                          filled_at="2026-12-15T15:00:00.123457Z")
        self.detail = dict(self.order, filled_at="2026-12-15T15:00:00.123456937Z")
        self.row = ("a", "2026-12-15T15:00:00.123456+00:00", "AAPL", "buy", 1, 10)
        self.part = dict(id="e", order_id="a", symbol="AAPL", side="buy", qty="1",
                         price="10", activity_type="FILL", transaction_time=self.order["filled_at"])

    def audit(self, **changes):
        from stock_snapshot import precision_audit
        data = sample()
        args = dict(listed=[self.order], details=[self.detail], ledger=[self.row],
                    executions=[self.part], start=data["open"], close=data["close"])
        return precision_audit(**{**args, **changes})["a"]

    def test_precision_is_diagnostic(self):
        self.assertEqual(self.audit(), "consistent_with_truncation_and_rounding_only")
        self.assertEqual(self.audit(details=[self.order]), "unresolved")
        self.assertEqual(self.audit(details=[self.order], ledger=[("a",self.order["filled_at"],*self.row[2:])]), "exact")
        for suffix in ("123456100", "123456500", "123455999", "123457999"):
            d = dict(self.detail, filled_at="2026-12-15T15:00:00."+suffix+"Z")
            self.assertEqual(self.audit(details=[d]), "unresolved")

    def test_same_microsecond_list_and_ledger(self):
        row = ("a", self.order["filled_at"], *self.row[2:])
        for suffix in ("123456940", "123457050"):
            detail = dict(self.detail, filled_at="2026-12-15T15:00:00."+suffix+"Z")
            self.assertEqual(self.audit(details=[detail], ledger=[row]),
                             "list_ledger_agree_detail_rounds_to_both")

    def test_identity_and_scope(self):
        for bad in (dict(listed=[self.order]*2), dict(details=[self.detail]*2),
                    dict(ledger=[self.row]*2), dict(executions=[self.part]*2),
                    dict(executions=[]), dict(executions=[dict(self.part, order_id="b")]),
                    dict(executions=[dict(self.part, transaction_time="2026-12-15T21:00:00.000000001Z")])):
            with self.assertRaises(ValueError):
                self.audit(**bad)
        for change in (dict(id="b"), dict(side="sell"), dict(symbol="XOM"),
                       dict(filled_qty="1.0000001"), dict(filled_avg_price="10.0000001"),
                       dict(status="canceled"), dict(filled_at="2026-12-16T15:00:00.123456937Z")):
            with self.assertRaises(ValueError):
                self.audit(details=[dict(self.detail, **change)])
