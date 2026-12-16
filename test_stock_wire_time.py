import json
import sqlite3
import unittest

from stock_wire_time import compare, ingest, ingest_response, instant_ns


class WireTimeTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("CREATE TABLE fills(alpaca_order_id TEXT PRIMARY KEY, ts TEXT, "
                        "symbol TEXT, side TEXT, qty REAL, price REAL)")
        self.db.execute("BEGIN")
        self.order = dict(id="fixture", filled_at="2026-12-16T20:04:35.385500462Z",
                          symbol="NVDA", side="sell", filled_qty="20.918912133",
                          filled_avg_price="123.23", status="filled", asset_class="us_equity")

    def test_exact_capture(self):
        self.assertEqual(ingest(self.db, self.order), "INSERTED")
        equivalent = dict(self.order, filled_at="2026-12-16T15:04:35.385500462-05:00")
        self.assertEqual(ingest(self.db, equivalent), "EXACT")
        self.assertEqual(self.db.execute("SELECT raw_ts FROM fill_wire_time").fetchone()[0],
                         self.order["filled_at"])
        self.assertEqual(self.db.execute("SELECT ts FROM fills").fetchone()[0],
                         "2026-12-16T20:04:35.385500+00:00")
        self.assertTrue(self.db.in_transaction)

    def test_never_round(self):
        ingest(self.db, self.order)
        for fraction in ("385500", "385500461", "385500463", "385501"):
            other = dict(self.order, filled_at="2026-12-16T20:04:35." + fraction + "Z")
            self.assertEqual(compare(self.db, other), "MISMATCH")
            with self.assertRaises(ValueError):
                ingest(self.db, other)
        self.assertEqual(compare(self.db, self.order), "EXACT")

    def test_legacy_before_and_after_capture(self):
        self.db.execute("INSERT INTO fills VALUES('fixture','2026-12-16T20:04:35.385500+00:00',"
                        "'NVDA','sell',20.918912133,123.23)")
        self.assertEqual(ingest(self.db, self.order), "UNKNOWN_LEGACY")
        ingest(self.db, dict(self.order, id="new"))
        self.assertEqual(ingest(self.db, self.order), "UNKNOWN_LEGACY")
        self.assertEqual(self.db.execute("SELECT oid FROM fill_wire_time").fetchall(), [("new",)])

    def test_write_failure_preserves_outer_transaction(self):
        ingest(self.db, self.order)
        self.db.execute("CREATE TRIGGER refuse BEFORE INSERT ON fill_wire_time BEGIN "
                        "SELECT RAISE(ABORT,'fixture failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            ingest(self.db, dict(self.order, id="new"))
        self.assertEqual(self.db.execute("SELECT alpaca_order_id FROM fills").fetchall(),
                         [("fixture",)])
        self.assertTrue(self.db.in_transaction)

    def test_caller_rollback(self):
        ingest(self.db, self.order)
        self.db.rollback()
        self.assertEqual(compare(self.db, self.order), "ABSENT")
        with self.assertRaises(ValueError):
            ingest(self.db, self.order)

    def test_conflict_or_corruption(self):
        ingest(self.db, self.order)
        for change in (dict(symbol="AMZN"), dict(side="buy"), dict(filled_qty="3"),
                       dict(filled_avg_price="NaN"), dict(filled_qty="1.00000000000000001")):
            with self.assertRaises(ValueError):
                ingest(self.db, dict(self.order, **change))
        self.db.execute("UPDATE fill_wire_time SET utc_ns=utc_ns+1")
        with self.assertRaises(ValueError):
            compare(self.db, self.order)

    def test_boundaries(self):
        close = instant_ns("2026-12-16T21:00:00Z")
        self.assertEqual(instant_ns("2026-12-16T21:00:00.000000001Z"), close + 1)
        self.assertEqual(instant_ns("2026-12-16T20:59:59.999999999Z"), close - 1)
        self.assertEqual(instant_ns("1969-12-31T23:59:59.999999999Z"), -1)

    def test_invalid_input(self):
        for suffix in ("", "-00:00", "+00:60", ".1234567890Z", "Z ", "+24:00"):
            with self.assertRaises(ValueError):
                ingest(self.db, dict(self.order, filled_at="2026-12-16T21:00:00" + suffix))
        self.assertEqual(compare(self.db, self.order), "ABSENT")

    def test_raw_detail_before_datetime_projection(self):
        body = json.dumps(self.order).encode()
        self.assertEqual(ingest_response(self.db, "fixture", body), "INSERTED")
        raw, ns = self.db.execute("SELECT raw_ts,utc_ns FROM fill_wire_time").fetchone()
        self.assertEqual(raw, self.order["filled_at"])
        self.assertEqual(ns % 1000, 462)
        self.assertEqual(ingest_response(self.db, "fixture", body), "EXACT")
        with self.assertRaises(ValueError):
            ingest_response(self.db, "fixture", body.replace(b"500462", b"500463"))
        self.assertEqual(compare(self.db, self.order), "EXACT")

    def test_reject_ambiguous_or_lossy_input(self):
        body = json.dumps(self.order).encode()
        for bad in (self.order, body.decode(), b"[]", b"null", b'{"id":"fixture"}',
                    body.replace(b"fixture", b"wrong"), b'{"filled_at":null,' + body[1:],
                    body.replace(b'"123.23"', b"123.230000000000000001"),
                    body.replace(b'"123.23"', b"NaN")):
            with self.assertRaises(ValueError):
                ingest_response(self.db, "fixture", bad)
        self.assertEqual(compare(self.db, self.order), "ABSENT")



def create_ledger(db):
    db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE fills(alpaca_order_id TEXT PRIMARY KEY,ts TEXT,symbol TEXT,side TEXT,qty REAL,price REAL);
        CREATE TABLE decisions(symbol, ts);
        CREATE TABLE regime_decision_shadow(symbol, ts);
        CREATE TABLE financial_leverage_signals(candidate, ts);
        CREATE TABLE financial_leverage_shadow(ts);
        CREATE TABLE zpta_observations(ts);
        CREATE TABLE zpta_shadow_trades(entry_ts);
    """)


class ReaderIntegrationTests(unittest.TestCase):
    """Offline bridge from raw response through portfolio accounting."""
    def setUp(self):
        from stock_close import UNIVERSE
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        create_ledger(self.db)
        self.db.execute("BEGIN")
        self.cfg = dict(TRADE_SYMBOLS=",".join(sorted(UNIVERSE)), PUSHOVER_STOCK_EOD_ENABLED="0",
                        REGIME_SHADOW_ENABLED="1", FIN_LEVERAGE_SHADOW_ENABLED="1", ZPTA_SHADOW_ENABLED="1")
        self.orders, self.parts = [], []

    def fill(self, oid, side, qty, price, stamp):
        order = dict(id=oid, symbol="NVDA", side=side, status="filled", asset_class="us_equity",
                     filled_at=stamp, filled_qty=qty, filled_avg_price=price)
        self.assertEqual(ingest_response(self.db, oid, json.dumps(order).encode()), "INSERTED")
        self.orders.append(order)
        self.parts.append(dict(id="exec-" + oid, order_id=oid, symbol="NVDA", side=side,
                               transaction_time=stamp, activity_type="FILL", qty=qty, price=price))

    def report(self, shares):
        from datetime import datetime, timezone
        from stock_close import render
        from stock_snapshot import collect
        session = (datetime(2026, 12, 16, 14, 30, tzinfo=timezone.utc),
                   datetime(2026, 12, 16, 21, tzinfo=timezone.utc))
        pos = [dict(symbol="NVDA", asset_class="us_equity", qty=shares, unrealized_pl="1.25")] if shares else []
        return render(collect(self.db, self.cfg, session, session[1], pos, self.orders, executions=self.parts))

    def test_partial_exit_and_inventory(self):
        self.fill("one", "buy", "2", "100", "2026-12-16T15:00:00Z")
        self.fill("two", "sell", "1", "102", "2026-12-16T16:00:00Z")
        self.assertIn("gross realized USD +2.00 on closed cost USD 100.00", self.report("1"))
        with self.assertRaises(ValueError):
            self.report("2")

    def test_projected_order_cannot_hide_wire_difference(self):
        self.fill("one", "buy", "1", "100", "2026-12-16T15:00:00.385500462Z")
        self.parts[0]["transaction_time"] = "2026-12-16T15:00:00.386Z"
        with self.assertRaisesRegex(ValueError, "precision"):
            self.report("1")
        self.orders[0]["filled_at"] = "2026-12-16T15:00:00.385500Z"
        with self.assertRaisesRegex(ValueError, "wire"):
            self.report("1")

    def test_missing_companion_fails_in_capture_mode(self):
        self.fill("one", "buy", "1", "100", "2026-12-16T15:00:00Z")
        self.db.execute("DELETE FROM fill_wire_time")
        with self.assertRaisesRegex(ValueError, "wire"):
            self.report("1")

    def test_required_capture_never_falls_back_to_legacy(self):
        self.fill("one", "buy", "1", "100", "2026-12-16T15:00:00Z")
        self.cfg["REQUIRE_FILL_WIRE_TIME"] = "1"
        self.db.execute("DROP TABLE fill_wire_time")
        with self.assertRaisesRegex(ValueError, "wire evidence table"):
            self.report("1")

    def test_close_boundary_tail_cannot_be_lost(self):
        self.fill("one", "buy", "1", "100", "2026-12-16T21:00:00.000000001Z")
        self.parts[0]["transaction_time"] = self.orders[0]["filled_at"] = "2026-12-16T21:00:00Z"
        with self.assertRaisesRegex(ValueError, "wire"):
            self.report("1")


class CapturedReportTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from datetime import datetime, timezone
        from pathlib import Path
        from stock_close import UNIVERSE
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "paper ledger.db"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        create_ledger(self.db)
        self.config = dict(TRADE_SYMBOLS=",".join(sorted(UNIVERSE)), PUSHOVER_STOCK_EOD_ENABLED="0",
                           REGIME_SHADOW_ENABLED="1", FIN_LEVERAGE_SHADOW_ENABLED="1", ZPTA_SHADOW_ENABLED="1")
        self.session = (datetime(2026, 12, 16, 14, 30, tzinfo=timezone.utc),
                        datetime(2026, 12, 16, 21, tzinfo=timezone.utc))
        self.order = dict(id="buy", symbol="NVDA", side="buy", filled_at="2026-12-16T15:00:00.123456Z",
                          status="filled", asset_class="us_equity", filled_qty="2", filled_avg_price="100")

    def capture(self):
        self.db.execute("BEGIN")
        return ingest_response(self.db, "buy", json.dumps(self.order).encode())

    def report(self):
        from stock_snapshot import captured_report
        pos = dict(symbol="NVDA", asset_class="us_equity", qty="2", unrealized_pl="1.25")
        part = dict(id="exec", order_id="buy", symbol="NVDA", side="buy",
                    transaction_time="2026-12-16T15:00:00.124Z", activity_type="FILL", qty="2", price="100")
        return captured_report(self.path, self.config, self.session, self.session[1],
                               [pos], [self.order], executions=[part])

    def test_committed_capture_only(self):
        self.assertEqual(self.capture(), "INSERTED")
        with self.assertRaisesRegex(ValueError, "wire evidence table"):
            self.report()
        self.db.rollback()
        self.assertEqual(compare(self.db, self.order), "ABSENT")
        self.assertEqual(self.capture(), "INSERTED")
        self.db.commit()
        self.assertIn("NVDA 2", self.report())
        self.assertNotIn("REQUIRE_FILL_WIRE_TIME", self.config)

    def test_no_downgrade_after_table_loss(self):
        self.capture()
        self.db.commit()
        self.db.execute("DROP TABLE fill_wire_time")
        for config in ({}, {"REQUIRE_FILL_WIRE_TIME": "0"}):
            self.config.update(config)
            with self.assertRaisesRegex(ValueError, "wire evidence table"):
                self.report()

    def test_no_backfill_of_legacy_record(self):
        self.capture()
        self.db.commit()
        self.db.execute("DELETE FROM fill_wire_time")
        self.db.commit()
        self.assertEqual(self.capture(), "UNKNOWN_LEGACY")
        self.db.commit()
        with self.assertRaisesRegex(ValueError, "wire evidence"):
            self.report()
        self.assertEqual(self.db.execute("SELECT count(*) FROM fill_wire_time").fetchone()[0], 0)

    def test_nonzero_tail_stays_blocked(self):
        self.order["filled_at"] = "2026-12-16T15:00:00.123456462Z"
        self.capture()
        self.db.commit()
        with self.assertRaisesRegex(ValueError, "precision"):
            self.report()
        self.order["filled_at"] = "2026-12-16T15:00:00.123456Z"
        with self.assertRaisesRegex(ValueError, "wire evidence"):
            self.report()
