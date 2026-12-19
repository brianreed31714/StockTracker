from copy import deepcopy
from sqlite3 import connect, IntegrityError
import unittest

from analysis.execution_reconciliation import reconcile, quantity_diagnostic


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
