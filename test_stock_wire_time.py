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
