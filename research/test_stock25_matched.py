from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from unittest import TestCase
from stock25_matched import paired


def sample(i, minutes=5):
    start = datetime(2026,12,18,15,tzinfo=timezone.utc)+timedelta(minutes=i*10)
    def receipt(t, price):
        return dict(episode_id=str(i), symbol="SYN", decision=t, received=t, observed=t,
                    fresh=True, capacity=100, price=price, one_way_bps=5)
    second = start+timedelta(minutes=1)
    return dict(symbol="SYN", cohort="cross", method="fixture", budget=D(100),
                episode_id=str(i), first=start, second=second, confirmation_count=2,
                opened=start-timedelta(minutes=5), closed=start+timedelta(hours=2),
                eligible=True, immediate=receipt(start,100),confirmed=receipt(second,101),
                exit=receipt(start+timedelta(minutes=minutes),102))


class Matched(TestCase):
    def test_floor_and_direction(self):
        rows=[sample(i) for i in range(12)]
        self.assertEqual(paired(rows[:11],5),(11,None))
        self.assertGreater(paired(rows,5)[1],0)
        for r in rows:
            r["confirmed"]["price"]=100
        self.assertEqual(paired(rows,5)[1],0)

    def test_no_interpolation(self):
        for h in (5,15,30,60):
            row=sample(0,h)
            self.assertEqual(paired([row],h),(1,None))
            row["exit"]["received"]+=timedelta(microseconds=1)
            with self.assertRaises(ValueError):
                paired([row],h)

    def test_no_reuse(self):
        with self.assertRaises(ValueError):
            paired([sample(0),sample(0)],5)
        with self.assertRaises(ValueError):
            paired([sample(0,15),sample(1,15)],15)

    def test_reject_mismatch(self):
        for change in (dict(capacity=99),dict(fresh=False),dict(symbol="OTHER"),
                       dict(episode_id="unknown"),dict(one_way_bps="NaN")):
            row=sample(0)
            row["immediate"].update(change)
            with self.assertRaises(ValueError):
                paired([row],5)

    def test_no_blocked_entry(self):
        row=sample(0)
        row["eligible"]=False
        with self.assertRaises(ValueError):
            paired([row],5)
