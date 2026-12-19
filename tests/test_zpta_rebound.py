import hashlib
import json
import tempfile
import unittest
from datetime import datetime, date, timedelta
from decimal import Decimal
from pathlib import Path

from analysis.zpta_rebound import load, signals, score, selected, intervals, freeze, read_freeze, report, ZoneInfo


def fixture():
    day = date(2025, 1, 1)
    rows = ["date,open,high,low,close,adjusted_close,volume"]
    while len(rows) < 41:
        if day.weekday() < 5:
            rows.append(f"{day},10,10,10,10,10,100")
        day += timedelta(days=1)
    return "\n".join(rows).encode()


class Rebound(unittest.TestCase):
    def test_validation(self):
        raw = fixture()
        for invalid in (raw + b"\n" + raw.splitlines()[-1], raw.replace(b",10,", b",NaN,",1),
                        raw.replace(b",10,", b",11,",1), raw.replace(b",100",b",0",1)):
            with self.assertRaises(ValueError):
                load(invalid)

    def test_causal_streak_and_reset(self):
        bars = load(fixture())
        bars[21].update(low=Decimal("9"), close=Decimal("9.5"))
        bars[23]["low"] = Decimal("9.45")
        rows = list(signals(bars,20,5))
        self.assertEqual([r["streak"] for r in rows[:5]], [1,2,0,1,0])
        self.assertEqual(rows[1]["state"], "breakdown")
        self.assertEqual(rows[:4], list(signals(bars[:24],20,5)))
        self.assertFalse(selected(rows[0],"B"))
        self.assertEqual(rows[3]["state"], "proximity")

    def test_exact_third(self):
        rows = list(signals(load(fixture()),20,5))
        self.assertEqual([r["i"] for r in rows if selected(r,"E20")], [22])

    def test_outcomes(self):
        bars = load(fixture())
        bars[21].update(open=Decimal(8), low=Decimal(7), close=Decimal(9))
        event = score(bars, next(signals(bars,20,5)))
        self.assertEqual((event["cc"],event["oc"],event["gap"]), (-10,12.5,-20))
        self.assertEqual(event["net_pp"]["2"],10.5)
        self.assertEqual(event["fill"], "unknown")
        self.assertEqual(intervals([event]*6,"oc",3,100), [12.5]*3)

    def test_families_and_overlap(self):
        summary = report(load(fixture()))
        self.assertEqual(len(summary["bonferroni_net_sign_p"]),112)
        self.assertFalse(summary["promotion_allowed"])
        self.assertEqual(summary["overlap"][5]["union"]["n"],1)
        self.assertEqual(summary["variants"]["B"]["total"]["n"],0)

    def test_exclusive_freeze(self):
        bars = load(fixture())
        local = datetime.fromisoformat(bars[-1]["date"]).replace(tzinfo=ZoneInfo("America/New_York"))
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for now in (local, local+timedelta(days=1,hours=18)):
                with self.assertRaises(ValueError):
                    freeze(bars, "abc", directory, now)
            end = local.replace(hour=17)
            freeze(bars, "abc", directory, end)
            with self.assertRaises(FileExistsError):
                freeze(bars, "abc", directory, end)
            entry = json.loads(next(directory.iterdir()).read_text())
            self.assertIsNone(entry["outcome"])
            self.assertTrue(entry["research_only"])

    def test_fail_closed_on_partial_freeze(self):
        raw = fixture()
        bars = load(raw)
        end = datetime.fromisoformat(bars[-1]["date"]).replace(
            hour=17, tzinfo=ZoneInfo("America/New_York"))
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with self.assertRaises(FileNotFoundError):
                read_freeze(raw, directory)
            digest = hashlib.sha256(raw).hexdigest()
            freeze(bars, digest, directory, end)
            path, = directory.iterdir()
            original = path.read_text()
            self.assertEqual(read_freeze(raw, directory), json.loads(original))
            for broken in ("", original[:-1], "{}", original.replace(digest, "0"*64),
                           original.replace('"research_only": true', '"research_only": 1')):
                path.write_text(broken)
                with self.assertRaises(ValueError):
                    read_freeze(raw, directory)
                with self.assertRaises(FileExistsError):
                    freeze(bars, digest, directory, end)
                self.assertEqual(path.read_text(), broken)
