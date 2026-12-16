import unittest
from decimal import Decimal as D

from analysis.zpta_sensitivity import observations, study, support


class Sensitivity(unittest.TestCase):
    def setUp(self):
        self.bars = [dict(date="2026-06-%02d" % day, low=D(10), high=D(11),
                          open=D(10), close=D(11)) for day in (1,2,3,4,5,8,9,10,11,12)]

    def test_touch_not_close(self):
        for field, counts in (("low",[1,2,3,4,5]),("close",[0]*5)):
            rows = list(observations(self.bars,5,5,field))
            self.assertEqual([x["streak"] for x in rows],counts)
            self.assertEqual(rows[:3],list(observations(self.bars[:8],5,5,field)))

    def test_exact_third_and_censored_end(self):
        s = study(self.bars,5,5,"low")
        self.assertEqual([s[k]["n"] for k in ("all","3","3+","4+")],[4,1,2,1])
        self.assertEqual(s["3"]["high_hit_fraction"]["10"],1)
        self.assertEqual(s["3"]["mean_low_from_open"],0)

    def test_month_excludes_current_and_partial(self):
        bars = [dict(low=D(x),date=d) for x,d in
                [(4,"2025-11-28"),(6,"2025-12-01"),(5,"2025-12-31"),
                 (3,"2026-01-02"),(2,"2026-01-05")]]
        self.assertEqual(support(bars,4,"month"),5)
        self.assertIsNone(support(bars[1:],3,"month"))

    def test_break_and_reset(self):
        self.bars[5]["close"] = D(9)
        self.bars[5]["low"] = D(9)
        rows = list(observations(self.bars,5,0,"close"))
        self.assertEqual(rows[0]["state"],"below")
        self.assertEqual(rows[1]["streak"],0)
