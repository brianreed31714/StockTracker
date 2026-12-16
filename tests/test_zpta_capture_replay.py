import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from analysis.zpta_capture_replay import ASSET, from_capture
from analysis.zpta_intraday import NY, STEP, slots


class CaptureReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"fixture.sqlite"
        self.a = datetime(2026,12,15,9,30,tzinfo=NY)
        self.b = self.a.replace(hour=13,minute=0)
        self.calendar = [(self.a,self.b)]
        self.times = slots(self.a,self.b)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("CREATE TABLE sessions(day TEXT PRIMARY KEY,calendar TEXT);"
                             "CREATE TABLE snapshots(slot_et TEXT PRIMARY KEY,payload TEXT);")
            db.execute("INSERT INTO sessions VALUES (?,?)", (str(self.a.date()),
                       json.dumps([x.isoformat() for x in [self.a,*self.times]])))
            db.commit()

    def put(self, t, **changes):
        key = t.isoformat()
        row = dict(source="alpaca_otc", symbol="ZPTA", valid=True, flags=[], slot_et=key,
                   slot_utc=t.astimezone(timezone.utc).isoformat(), started_utc=key,
                   received_utc=(t+timedelta(seconds=4)).isoformat(),
                   asset=dict(symbol="ZPTA",exchange="OTC",id=ASSET,tradable=False),
                   trade=dict(timestamp=key,price=.5,size=10),
                   quote=dict(timestamp=key,bid=.499,ask=.501),
                   bar=dict(timestamp=(t-STEP).isoformat(),open=.5,high=.51,
                            low=.49,close=.5,volume=100000))
        row.update(changes)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT OR REPLACE INTO snapshots VALUES (?,?)",(key,json.dumps(row)))
            db.commit()

    def test_nanosecond_cutoffs(self):
        t = self.times[0]
        for suffix, valid in (("14:59:59.999999999Z", 1), ("15:00:00.000000000Z", 1),
                              ("15:00:00.000000001Z", 0)):
            ts = "2026-12-15T"+suffix
            for change in (dict(trade=dict(timestamp=ts,price=.5,size=10)),
                           dict(quote=dict(timestamp=ts,bid=.499,ask=.501))):
                self.put(t, **change)
                self.assertEqual(from_capture(self.path,self.calendar,self.b)[0]["valid"],valid)

    def test_bar_start_requires_exact_boundary(self):
        t = self.times[0]
        for suffix, valid in (("14:29:59.999999999Z", 0), ("14:30:00.000000000Z", 1),
                              ("14:30:00.000000001Z", 0)):
            self.put(t, bar=dict(timestamp="2026-12-15T"+suffix,open=.5,high=.51,
                                 low=.49,close=.5,volume=100000))
            self.assertEqual(from_capture(self.path,self.calendar,self.b)[0]["valid"],valid)

    def test_collector_metadata_precision(self):
        t = self.times[0]
        for field in ("slot_utc", "started_utc", "received_utc"):
            for tail, valid in ((".000000Z", 1), (".000000001Z", 0)):
                self.put(t, **{field: "2026-12-15T15:00:00"+tail})
                self.assertEqual(from_capture(self.path,self.calendar,self.b)[0]["valid"],valid)
        with self.assertRaises(ValueError):
            from_capture(self.path,self.calendar,"2026-12-15T18:00:00.000000001Z")

    def test_repeatable_read_only_and_time_cutoff(self):
        for t in self.times:
            self.put(t)
        original = self.path.read_bytes()
        read = lambda: from_capture(self.path,self.calendar,self.b+STEP)
        self.assertEqual(read(),read())
        self.assertEqual(self.path.read_bytes(),original)
        self.assertEqual(read()[0]["valid"],7)
        self.assertEqual(from_capture(self.path,self.calendar,self.b)[0]["valid"],6)
        with self.assertRaises(ValueError):
            from_capture(self.path,self.calendar,self.b-STEP)
        with self.assertRaises(ValueError):
            from_capture(self.path,[(self.a,self.b-STEP)],self.b)

    def test_unusable_and_missing_inputs(self):
        t = self.times[0]
        for bad in (dict(source="yahoo_delayed"),dict(flags=["STALE_QUOTE"]),
                    dict(asset=dict(symbol="ZPTA",exchange="OTC",id=ASSET,status="inactive")),
                    dict(quote=None),dict(bar=None),dict(asset={}),dict(valid=False),
                    dict(slot_utc=(t+STEP).isoformat()),dict(trade=None),
                    dict(delayed_bar={"close":.5})):
            self.put(t,**bad)
            r = from_capture(self.path,self.calendar,self.b)[0]
            self.assertEqual((r["valid"],r["expected"]),(0,7))
        with self.assertRaises(sqlite3.OperationalError):
            from_capture(self.path.with_name("absent"),self.calendar,self.b)
