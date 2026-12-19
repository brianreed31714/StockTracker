import unittest
from datetime import datetime, timedelta
from analysis.zpta_intraday import Config, NY, replay, slots, stock_eod, summarize


def fixture(day=16, early=False):
    a = datetime(2026,12,day,9,30,tzinfo=NY)
    b = a.replace(hour=13 if early else 16,minute=0)
    bars = {}
    for i,t in enumerate(slots(a,b)):
        p = (1,1.1,1.1,1.16,1.23,1.25,1.2)[min(i,6)]
        bars[t] = dict(ticker="ZPTA", verified=True, start=t-timedelta(minutes=30),
                       end=t, quote_time=t, received=t, open=p-.01,high=p+.01,low=p-.02,
                       close=p,bid=p-.001,ask=p+.001,volume=50000 if not i else 100000)
    return (a,b),bars


class ShadowTests(unittest.TestCase):
    def test_calendar(self):
        regular,bars = fixture()
        early,_ = fixture(early=True)
        self.assertEqual([len(slots(*d)) for d in (regular,early)], [13,7])
        self.assertEqual(replay([],bars),[])
        with self.assertRaises(ValueError):
            replay([regular,regular],bars)

    def test_timing_and_tranches(self):
        session,bars = fixture()
        events = replay([session],bars)
        by = {r["variant"]:r for r in events}
        self.assertEqual(by["04"]["entry"],by["04-single"]["entry"])
        self.assertGreater(by["04"]["entry"],by["04"]["signal"])
        self.assertNotEqual(by["04"]["exit"],by["04-single"]["exit"])
        self.assertLess(by["01"]["net"], by["01"]["gross"])
        self.assertEqual(by["05"]["status"],"training")
        self.assertEqual(events,replay([session],bars))
        for row in bars.values():
            row["high"] *= 10
        self.assertEqual(replay([session],bars)[1]["status"],"no signal")

    def test_missing_stale_and_future(self):
        session,bars = fixture()
        for k,v in (("verified",False),("bid",.5),("volume",0),("quote_time",session[1]+timedelta(minutes=1)),
                    ("received",session[0]),("ask",float("nan")),("ticker","OTHER")):
            bad = {t:dict(r,**{k:v}) for t,r in bars.items()}
            self.assertTrue(all(not r["valid"] for r in replay([session],bad)))
        del bars[list(bars)[3]]
        r = replay([session],bars)[1]
        self.assertEqual(r["status"],"unresolved gap")
        self.assertIsNone(r["net"])

    def test_volume_capacity(self):
        session,bars = fixture()
        events = replay([session],bars,Config(participation=.0001))
        self.assertTrue(events[1]["partial"])
        self.assertEqual(events[1]["shares"],10)
        with self.assertRaises(ValueError):
            Config(weights=(1,))

    def test_filter_and_eod(self):
        a,x = fixture()
        b,y = fixture(17)
        events = replay([a,b],x|y,Config(training=1, slippage=.001))
        self.assertEqual(summarize(events)["05"]["trades"],1)
        report = stock_eod(a[0].date(),events,lambda day:dict(valid=0, expected=14, other=123))
        self.assertNotIn("other",report["capture"])
        self.assertEqual(report["intraday"]["05"]["trades"],0)
        self.assertIsNone(report["06"])
        with self.assertRaises(ValueError):
            stock_eod(a[0].date(),events*2)

    def test_reversal_and_scope(self):
        a,x = fixture()
        x[list(x)[1]]["low"] = .97
        self.assertEqual(replay([a],x)[3]["status"], "closed")
        with self.assertRaises(ValueError):
            stock_eod(a[0].date(), [], overlay=lambda d:dict(symbol="other"))
        r = stock_eod(a[0].date(), [], rebound=dict(date=str(a[0].date()),
                      research_only=True,variants=["A"]), overlay=lambda d:dict(
                      symbol="ZPTA",paper_only=True,calls=0))
        self.assertTrue(r["06"]["A"])
        self.assertEqual(r["07_08"]["calls"],0)
