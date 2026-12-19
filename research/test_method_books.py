import unittest
import ast
from pathlib import Path
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from research.method_books import METHODS, scorecard, coverage, fingerprint, shadow_section


class MethodBooks(unittest.TestCase):
    def setUp(self):
        start = datetime(2026,12,18,15,tzinfo=timezone.utc)
        second = timedelta(seconds=1)
        def frame(i, bid):
            t = start+i*timedelta(minutes=1)
            event = f"synthetic-{i}"
            return dict(id=event, decision=t, at=t+second,
                        quotes={"SYN":dict(observed=t+second,received=t+second,
                                           bid=bid,ask=bid+2,bid_qty=1,ask_qty=1)},
                        methods={m:dict(event=event,method=m,observed=t,received=t,
                                        targets=["SYN"] if m=="momentum" and i<2 else [])
                                 for m in METHODS})
        self.rows = [frame(0,98),frame(1,110),frame(2,105)]
        self.params = dict(capital=1000, universe=["SYN"],scheduled=[r["id"] for r in self.rows],
                           frames=self.rows,session_open=start,as_of=self.rows[-1]["at"],
                           cost_bps=10,max_age=second)
        self.versions = {m:"fixture-v1" for m in METHODS}
        for row in self.rows:
            for signal in row["methods"].values():
                signal["version"]="fixture-v1"

    def packet(self):
        config={k:v for k,v in self.params.items() if k!="frames"}
        slots={f["id"]:(f["decision"],f["at"]) for f in self.rows}
        return dict(inputs=self.params, versions=self.versions,slots=slots,
                    schedule_digest=fingerprint([config,self.versions,slots]),
                    observations_digest=fingerprint(self.rows))

    def test_scorecard_is_separate_and_optional(self):
        path=Path(__file__).resolve().parents[1]/"daily_model_review.py"
        tree=ast.parse(path.read_bytes())
        tree.body=[n for n in tree.body if isinstance(n,ast.FunctionDef)
                   and n.name=="performance_markdown"]
        namespace={}
        exec(compile(tree,str(path),"exec"),namespace)
        render=namespace["performance_markdown"]
        metrics={"review_date":"2026-12-18"}
        before=render(metrics,{})
        output=render(metrics,{},offline_shadows=self.packet())
        self.assertTrue(output.startswith(before))
        self.assertNotIn("Independent methodology shadows",before)
        self.assertEqual(metrics,{"review_date":"2026-12-18"})
        for method in METHODS:
            self.assertEqual(output.count(f"| {method} |"),1)

    def test_different_day(self):
        self.assertIn("Unavailable",shadow_section("2026-12-17",**self.packet()))

    def test_revised_capital(self):
        packet=self.packet()
        self.params["capital"]=500
        self.assertIn("Unavailable",shadow_section("2026-12-18",**packet))

    def test_revised_quote(self):
        packet=self.packet()
        self.rows[0]["quotes"]["SYN"]["bid"]=97
        self.assertIn("Unavailable",shadow_section("2026-12-18",**packet))

    def test_changed_method(self):
        self.rows[0]["methods"]["vix"]["version"]="changed"
        self.assertIn("Unavailable",shadow_section("2026-12-18",**self.packet()))

    def test_changed_schedule(self):
        packet=self.packet()
        self.rows[0]["decision"]+=timedelta(microseconds=1)
        packet["observations_digest"]=fingerprint(self.rows)
        self.assertIn("Unavailable",shadow_section("2026-12-18",**packet))

    def test_stale_last_mark(self):
        self.params["as_of"]+=timedelta(seconds=5)
        self.assertIsNone(coverage(**self.params)["books"])

    def test_isolation_and_bridge(self):
        result = scorecard(**self.params)
        self.assertEqual(len(result["books"]),8)
        self.assertEqual(result["cash_benchmark"],1000)
        for m in METHODS[1:]:
            self.assertEqual(result["books"][m]["last_observed_equity"],1000)
        b = result["books"]["momentum"]
        self.assertEqual(b["realized"],Decimal("4.795"))
        self.assertEqual(b["friction"],Decimal(".205"))
        self.assertEqual(b["spread_cost_vs_mid"],2)
        self.assertEqual(b["last_observed_equity"], Decimal("1004.795"))
        self.assertEqual((b["wins"],b["closed"],b["exposure"]),(1,1,0))
        self.assertEqual(b["cumulative_return"], b["time_weighted_return"])
        self.assertGreater(b["observed_drawdown"],0)

    def test_carry(self):
        self.params["session_open"]=self.rows[2]["decision"]
        self.rows[2]["methods"]["momentum"]["targets"]=["SYN"]
        book=scorecard(**self.params)["books"]["momentum"]
        self.assertEqual(book["reference_equity"],Decimal("1009.9"))
        self.assertEqual(book["reference_at"],self.rows[1]["at"])
        self.assertEqual(book["reference_kind"],"prior observation")
        self.assertIsNone(book["session_return"])
        self.assertEqual(book["unrealized"],Decimal("4.9"))
        self.assertEqual(book["closed"],0)

    def test_partial_day_does_not_claim_session_return(self):
        book=scorecard(**self.params)["books"]["momentum"]
        self.assertIsNone(book["reference_at"])
        self.assertEqual(book["reference_kind"],"initial capital")
        self.assertEqual(book["last_observed_at"],self.rows[-1]["at"])
        self.assertIsNone(book["session_return"])
        self.assertEqual(book["reference_return"],Decimal("0.004795"))
        text=shadow_section("2026-12-18",**self.packet())
        self.assertIn("Exchange-session return unavailable",text)
        self.assertIn("Last observed equity",text)
        self.assertNotIn("| Open | Close |",text)

    def test_no_synthetic_cash(self):
        del self.rows[1]["methods"]["zpta"]
        with self.assertRaisesRegex(ValueError,"missing or extra"):
            scorecard(**self.params)

    def test_sizing(self):
        self.params["capital"]=100
        with self.assertRaisesRegex(ValueError,"insufficient"):
            scorecard(**self.params)

    def test_duplicate_signal(self):
        self.rows[0]["methods"]["combined"]["targets"]=["SYN","SYN"]
        with self.assertRaisesRegex(ValueError,"overlapping"):
            scorecard(**self.params)

    def test_missing_quote(self):
        self.rows[-1]["quotes"].clear()
        with self.assertRaisesRegex(ValueError,"universe"):
            scorecard(**self.params)

    def test_future_input(self):
        self.rows[0]["methods"]["vix"]["received"]=self.rows[0]["at"]
        with self.assertRaisesRegex(ValueError,"unmatched"):
            scorecard(**self.params)

    def test_late_quote(self):
        self.rows[0]["quotes"]["SYN"]["received"]+=timedelta(microseconds=1)
        with self.assertRaisesRegex(ValueError,"unusable"):
            scorecard(**self.params)

    def test_missing_frame(self):
        self.rows.pop(1)
        with self.assertRaisesRegex(ValueError,"missing"):
            scorecard(**self.params)

    def test_coverage_mask(self):
        self.rows.pop()
        del self.rows[0]["methods"]["geo_oil"]
        mask=coverage(**self.params)
        self.assertIsNone(mask["books"])
        self.assertEqual(mask["missing"],1)
        self.assertEqual(mask["missing_method_rows"]["geo_oil"],1)
