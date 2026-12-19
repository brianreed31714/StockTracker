from copy import deepcopy
from sqlite3 import connect, IntegrityError
import unittest

from analysis.execution_reconciliation import reconcile, quantity_diagnostic, funnel_evidence


class FunnelAudit(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE decisions(ts,id);
            CREATE TABLE decision_funnel(ts,event_id,symbol,side,raw_threshold_cross,
                                         model_decision,final_disposition,gate_reason);
            CREATE TABLE order_attempts(ts,attempt_id,decision_event_id,symbol,side,
                                        attempted,accepted,gate_reason,alpaca_order_id);
            CREATE TABLE orders(ts,alpaca_order_id,symbol,side);
            CREATE TABLE fills(ts,alpaca_order_id,symbol,side);
            CREATE TABLE realized(ts,id);
            INSERT INTO decisions VALUES('2026-12-18','independent');
            INSERT INTO decision_funnel VALUES
             ('2026-12-18','a','SYN','BUY',1,'HOLD','AWAITING_CONFIRMATION','AWAITING_CONFIRMATION'),
             ('2026-12-18','b','SYN','BUY',1,'BUY','ORDER_REJECTED','MAX_OPEN_POSITIONS'),
             ('2026-12-18','c','ABC','SELL',0,'SELL','ORDER_SUBMITTED','ORDER_ACCEPTED');
            INSERT INTO order_attempts VALUES
             ('2026-12-18','1','b','SYN','BUY',0,0,'MAX_OPEN_POSITIONS',''),
             ('2026-12-18','2','c','ABC','SELL',1,1,'ORDER_ACCEPTED','broker');
            INSERT INTO orders VALUES('2026-12-18','broker','ABC','sell');
            INSERT INTO fills SELECT * FROM orders;
            INSERT INTO realized VALUES('2026-12-18',1);
        """)
        for table in ("decisions","decision_funnel","order_attempts","orders","fills","realized"):
            self.db.execute(f"UPDATE {table} SET ts='2026-12-18T14:30:00+00:00'")
        self.bounds=dict(opened="2026-12-18T09:30:00-05:00",
                         closed="2026-12-18T16:00:00-05:00", calendar_source="fixture")
        self.db.commit()

    def audit(self):
        self.db.commit()
        self.db.execute("PRAGMA query_only=ON")
        self.db.execute("BEGIN")
        return funnel_evidence(self.db, "2026-12-18", **self.bounds)

    def test_offset_and_close_boundary(self):
        self.db.execute("INSERT INTO decisions VALUES('2026-12-19T06:00:00+09:00','end')")
        self.db.execute("INSERT INTO decisions VALUES('2026-12-18T21:00:00.000001Z','after')")
        result=self.audit()
        self.assertEqual(result["decisions"],2)
        self.assertEqual(result["completeness"],"UNVERIFIED_OBSERVED_ROWS_ONLY")

    def test_empty_session(self):
        self.db.execute("DELETE FROM decisions")
        with self.assertRaisesRegex(ValueError, "missing decision coverage"):
            self.audit()

    def test_naive_event(self):
        self.db.execute("UPDATE decision_funnel SET ts='2026-12-18T14:31:00'")
        with self.assertRaisesRegex(ValueError,"naive time"):
            self.audit()

    def test_no_fabricated_links(self):
        result = self.audit()
        self.assertEqual(result["raw_cross_observations"], 2)
        self.assertEqual(result["pre_submit_block"], 1)
        self.assertEqual(result["sell_accepted"], 1)
        self.assertEqual(result["decision_id_matches"], 0)
        self.assertIsNone(result["unique_episodes"])
        self.assertEqual(result["attribution"], "BLOCKED")

    def test_duplicate_attempt(self):
        self.db.execute("INSERT INTO order_attempts SELECT * FROM order_attempts")
        with self.assertRaisesRegex(ValueError,"duplicate attempt_id"):
            self.audit()

    def test_missing_terminal(self):
        self.db.execute("DELETE FROM order_attempts WHERE attempt_id='1'")
        with self.assertRaisesRegex(ValueError,"missing terminal"):
            self.audit()

    def test_mismatched_fill(self):
        self.db.execute("UPDATE fills SET symbol='SYN'")
        with self.assertRaisesRegex(ValueError,"order mismatch"):
            self.audit()

    def test_no_writable_session(self):
        self.db.execute("BEGIN")
        with self.assertRaisesRegex(ValueError,"read-only"):
            funnel_evidence(self.db, "2026-12-18", **self.bounds)


class ExecutionAudit(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.day = "2026-12-18"
        def fill(eid, oid, qty, total, price, minute, side="buy", kind="fill"):
            return dict(activity_type="FILL", id=eid, order_id=oid, symbol="SYN", side=side,
                        transaction_time=f"{self.day}T15:{minute:02d}:00Z", qty=qty,
                        cum_qty=total, price=price, type=kind)
        self.rows = [fill("a","x",1,1,10,0,kind="partial_fill"), fill("b","x",2,3,13,1),
                     fill("c","y",2,2,16,2,"sell")]
        self.orders = [dict(id="x", symbol="SYN", side="buy", status="filled", filled_qty=3,
                            filled_avg_price=12),
                       dict(id="y", symbol="SYN", side="sell", status="filled", filled_qty=2,
                            filled_avg_price=16)]

    def audit(self, **changes):
        args = dict(opened=self.day+"T14:30:00Z", closed=self.day+"T21:00:00Z",
                    executions=self.rows, orders=self.orders, opening={"SYN": (1,4)}, closing={"SYN":2})
        return reconcile(self.db, **{**args, **changes})

    def counts(self):
        return [self.db.execute("SELECT count(*) FROM audit_"+name).fetchone()[0]
                for name in ("sessions","executions","rollups","quarantine")]

    def test_duplicate_sale_and_out_of_order_replay(self):
        result = self.audit(executions=self.rows[::-1]+[self.rows[-1]])
        self.assertEqual(result, self.audit())
        self.assertEqual(result[0]["execution_ids"], ["a","b"])
        self.assertEqual(result[0]["price"], "12")
        self.assertEqual(result[1]["gross_realized"], "12")
        self.assertEqual(self.counts(), [1,3,2,0])

    def test_conflicting_payload(self):
        with self.assertRaisesRegex(ValueError,"conflicting execution"):
            self.audit(executions=self.rows+[dict(self.rows[-1],price=15)])
        self.assertEqual(self.counts(), [0,0,0,1])
        with self.assertRaisesRegex(ValueError,"quarantined"):
            self.audit()

    def test_changed_replay(self):
        self.audit()
        with self.assertRaisesRegex(ValueError,"changed session"):
            self.audit(opening={"SYN":(1,5)})
        self.assertEqual(self.counts(), [1,3,2,1])

    def test_gap(self):
        with self.assertRaisesRegex(ValueError,"execution gap"):
            quantity_diagnostic(self.rows[1:], self.orders)
        with self.assertRaisesRegex(ValueError,"execution gap"):
            self.audit(executions=self.rows[1:])

    def test_fractional_timestamp_inversion(self):
        self.rows[0].update(transaction_time=self.day+"T15:01:00.001Z", qty="0.5", cum_qty="0.5")
        self.rows[1].update(qty="2.5")
        self.orders[0]["filled_avg_price"]="12.5"
        result=quantity_diagnostic(self.rows, self.orders)
        self.assertTrue(result["x"]["inverted"])
        self.assertEqual(result["x"]["notional"],37.5)
        with self.assertRaisesRegex(ValueError,"ambiguous execution chronology"):
            self.audit()
        self.assertEqual(self.counts(),[0,0,0,1])

    def test_tied_timestamps(self):
        self.rows[0]["transaction_time"]=self.rows[1]["transaction_time"]
        self.assertTrue(quantity_diagnostic(self.rows,self.orders)["x"]["tied"])
        with self.assertRaisesRegex(ValueError,"ambiguous execution chronology"):
            self.audit()

    def test_unverified_basis(self):
        with self.assertRaisesRegex(ValueError,"opening basis"):
            self.audit(opening={"SYN":(1,0)})

    def test_wrong_close(self):
        with self.assertRaisesRegex(ValueError,"closing quantity"):
            self.audit(closing={"SYN":3})

    def test_oversell(self):
        self.rows[-1].update(qty=5,cum_qty=5)
        self.orders[-1]["filled_qty"]=5
        with self.assertRaisesRegex(ValueError,"oversell"):
            self.audit()

    def test_interleaving(self):
        self.rows[-1]["transaction_time"]=self.rows[0]["transaction_time"]
        with self.assertRaisesRegex(ValueError,"ambiguous"):
            self.audit()

    def test_cross_session_collision_rolls_back(self):
        self.audit()
        rows = deepcopy(self.rows)
        self.day="2026-12-21"
        for row in rows:
            row["transaction_time"]=row["transaction_time"].replace("2026-12-18",self.day)
        rows[0]["id"]="new"
        with self.assertRaises(IntegrityError):
            self.audit(executions=rows)
        self.assertEqual(self.counts(), [1,3,2,1])
