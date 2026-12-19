from datetime import datetime, timedelta, timezone
import unittest

from research.atr_comparison import compare, cohort, receipt_digest


class Comparison(unittest.TestCase):
    def setUp(self):
        start = datetime(2026,12,18,16,tzinfo=timezone.utc)
        minute = timedelta(minutes=1)
        def bar(i):
            return dict(start=start+i*minute, received=start+(i+1)*minute, complete=True,
                        receipt_id=f"fixture-{i}", revision=0,
                        symbol="SYN", source="fixture", open=100, high=100.25, low=99.75, close=100)
        self.p = dict(episode="fixture", symbol="SYN", source="fixture", opened=start-90*minute,
                      closed=start+300*minute, decision=start-minute+timedelta(seconds=5),
                      entry_at=start, history=[bar(i) for i in range(-16,-1)],
                      future=[bar(i) for i in range(60)])
        self.future = self.p["future"]
        self.p["outcome_cutoff"]=start+60*minute
        self.pin_fixture()

    def pin_fixture(self):
        self.p["pinned_digest"]=receipt_digest(self.p["history"]+self.future)

    def test_cutoff(self):
        self.future[-1]["received"]+=timedelta(microseconds=1)
        self.pin_fixture()
        with self.assertRaisesRegex(ValueError,"late outcome"):
            compare(**self.p)

    def test_revised(self):
        self.future[3]["revision"]=1
        with self.assertRaisesRegex(ValueError,"revised"):
            compare(**self.p)

    def test_replaced(self):
        self.future[1]["high"]=104
        with self.assertRaisesRegex(ValueError,"manifest mismatch"):
            compare(**self.p)

    def test_duplicate_receipt(self):
        self.future[1]["receipt_id"]=self.future[0]["receipt_id"]
        with self.assertRaisesRegex(ValueError,"duplicate receipt"):
            compare(**self.p)

    def test_full_horizon(self):
        r = compare(**self.p)
        self.assertEqual((r["atr"],r["bucket"]),(.5,"high"))
        self.assertEqual(r["fixed"]["minutes_lower"],60)
        self.assertEqual(r["fixed"]["gross_pct"],0)
        self.assertLess(r["fixed"]["modeled_net_pct"],0)

    def test_true_range_and_no_lookahead(self):
        self.p["history"][0].update(close=98,low=98)
        self.pin_fixture()
        result = compare(**self.p)
        self.assertAlmostEqual(result["atr"],(13*.5+2.25)/14)
        self.future[-1].update(high=200)
        self.pin_fixture()
        self.assertEqual(compare(**self.p)["atr"],result["atr"])

    def test_gap(self):
        self.future[2].update(open=96,low=95,high=110)
        self.pin_fixture()
        r = compare(**self.p)
        for leg in ("fixed","adaptive"):
            self.assertEqual(r[leg]["fill"],96)
            self.assertEqual(r[leg]["minutes_upper"],2)
            self.assertLess(r[leg]["mfe_lower_pct"],1)

    def test_both_hit(self):
        self.future[1].update(low=97,high=104)
        self.pin_fixture()
        r = compare(**self.p)
        self.assertTrue(r["ambiguous"])
        self.assertEqual(r["fixed"]["fill"],98)
        self.assertEqual(r["adaptive"]["fill"],99)
        with self.assertRaises(ValueError):
            cohort([r])

    def test_late_history(self):
        self.p["history"][-1]["received"]=self.p["decision"]+timedelta(microseconds=1)
        with self.assertRaisesRegex(ValueError,"late history"):
            compare(**self.p)

    def test_no_interpolation(self):
        self.future[5]=self.future[6]
        with self.assertRaises(ValueError):
            compare(**self.p)

    def test_source_mismatch(self):
        self.future[3]["source"]="other"
        with self.assertRaises(ValueError):
            compare(**self.p)

    def test_early_close(self):
        self.p["closed"]=self.future[-1]["start"]
        with self.assertRaises(ValueError):
            compare(**self.p)

    def test_friction_floor(self):
        with self.assertRaises(ValueError):
            compare(**self.p,one_way_bps=4)

    def test_sample_floor(self):
        base=compare(**self.p)
        rows=[dict(base,episode=str(i),entry_at=base["entry_at"]+timedelta(days=i)) for i in range(12)]
        self.assertFalse(cohort(rows[:-1])["minimum_met"])
        self.assertTrue(cohort(rows)["minimum_met"])
        with self.assertRaises(ValueError):
            cohort(rows+[rows[-1]])
