"""Synthetic only. Never open installed registry data or the installed lock."""
from contextlib import closing
import hmac
import multiprocessing as mp
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from analysis import offline_proposal_chain as c

PUB, REV = b"P" * 32, b"R" * 32
A = dict(title="One", target="paper", proposed="first")
B = dict(title="Two", target="paper", proposed="second")


def signed(body, role="manifest", key=PUB):
    return c.encode(dict(body=body, mac=hmac.digest(key, c.frame(role, body), "sha256").hex()))


def proposal(prior, items, decisions=()):
    ids = {d["member"]: c.digest("decision", d) for d in decisions}
    return signed(dict(parent=prior["head"], day="2026-12-17", attempt=prior["attempt"] + 1,
                       proposals=items, decisions=ids))


def worker(path, head, packet, barrier=None):
    c.guard.LOCK_PATH = path.with_suffix(".lock")
    if barrier is None:
        class Crash(sqlite3.Connection):
            def execute(self, query, *args):
                result = super().execute(query, *args)
                if query.startswith("INSERT"):
                    os._exit(31)
                return result
        connect = sqlite3.connect
        sqlite3.connect = lambda p: connect(p, factory=Crash)
    else:
        barrier.wait(15)
    try:
        c.transition(path, head, PUB, REV, packet)
    except ValueError:
        raise SystemExit(32)


class ChainTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "test.db"
        self.enterContext(patch.object(c.guard, "LOCK_PATH", self.path.with_suffix(".lock")))
        first = proposal(dict(head=c.EMPTY, attempt=0), [A, B])
        self.old = c.transition(self.path, c.EMPTY, PUB, REV, first)
        self.head = self.old["head"]
        self.a, self.b = self.old["members"]
        self.decision = dict(previous=self.head, manifest=self.old["manifest"],
                             member=self.a, action="APPROVE")

    def apply(self, items, *decisions):
        return c.transition(self.path, self.head, PUB, REV, proposal(self.old, items, decisions),
                            tuple(signed(d, "decision", REV) for d in decisions))

    def test_parser(self):
        for raw in (br'{"a":{"x":1,"\u0078":2}}', b'{"x":1,"x":2}', b'NaN',
                    b'Infinity', b'-Infinity', b'1e9999', b'0.0', b'"\xff"', br'"\ud800"'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                c.decode(raw)

    def test_encoding(self):
        self.assertEqual(c.frame("x", c.decode(b'{"z":1, "a":"abc"}')),
                         b'["stock-offline-v1","x",{"a":"abc","z":1}]')

    def test_reorder(self):
        new = self.apply([B, A], self.decision)
        self.assertEqual(new["pending"], [self.b, self.a])
        self.assertEqual(new["prior_evidence"], {self.a: c.digest("decision", self.decision)})
        self.assertEqual(c.transition(self.path, new["head"], PUB, REV), new)

    def test_bad_receipt(self):
        for change in (dict(previous=c.EMPTY), dict(manifest="other"),
                       dict(action="DEPLOY"), dict(member="P-STOCK-01")):
            with self.assertRaises(ValueError):
                self.apply([A], dict(self.decision, **change))
        with self.assertRaises(ValueError):
            self.apply([A], self.decision, self.decision)

    def test_authentication(self):
        packet = proposal(self.old, [A], [self.decision])
        for raw, receipts in ((packet, ()), (packet, (signed(self.decision, "decision", PUB),)),
                              (proposal(self.old, [A]), (signed(self.decision, "decision", REV),)),
                              (proposal(self.old, [A]).replace(b'first', b'forged'), ())):
            with self.assertRaises(ValueError):
                c.transition(self.path, self.head, PUB, REV, raw, receipts)

    def test_replaced_and_removed(self):
        changed = dict(A, proposed="different")
        for items in ([changed], [B], [], [A, A], [dict(A, status="APPROVED")]):
            with self.assertRaises(ValueError):
                self.apply(items, self.decision)
        mid = self.apply([changed])
        self.assertNotIn(self.a, mid["members"])
        new = c.transition(self.path, mid["head"], PUB, REV, proposal(mid, [A]))
        self.assertEqual(new["prior_evidence"], {})
        self.assertEqual(new["pending"], [self.a])

    def test_tampered_projection(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE chain SET projection = X'00'")
        with self.assertRaises(ValueError):
            self.apply([A])

    def test_rollback_requires_independent_pin(self):
        new = self.apply([A])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM chain WHERE attempt = 2")
        with self.assertRaises(ValueError):
            c.transition(self.path, new["head"], PUB, REV)

    def test_invalid_manifest_bytes_at_boundary(self):
        raw = proposal(self.old, [A])
        for forged in (raw.replace(b'"title":', b'"title":"duplicate","title":'),
                       raw.replace(b'"first"', b'NaN')):
            with self.assertRaises(ValueError):
                c.transition(self.path, self.head, PUB, REV, forged)
        self.assertEqual(c.transition(self.path, self.head, PUB, REV), self.old)

    def test_stale_pin(self):
        self.apply([A])
        with self.assertRaises(ValueError):
            self.apply([B])

    def test_process_death_before_commit(self):
        p = mp.get_context("spawn").Process(target=worker, args=(
            self.path, self.head, proposal(self.old, [A])))
        p.start()
        p.join(25)
        self.assertEqual(p.exitcode, 31)
        self.assertEqual(c.transition(self.path, self.head, PUB, REV), self.old)
        self.assertEqual(self.apply([A])["attempt"], 2)

    def test_two_processes_one_winner(self):
        ctx = mp.get_context("spawn")
        barrier = ctx.Barrier(2)
        writers = [ctx.Process(target=worker, args=(
            self.path, self.head, proposal(self.old, [item]), barrier)) for item in (A, B)]
        for p in writers:
            p.start()
        for p in writers:
            p.join(25)
        self.assertEqual(sorted(p.exitcode for p in writers), [0, 32])
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT projection FROM chain ORDER BY attempt").fetchall()
        self.assertEqual(len(rows), 2)
        winner = c.decode(rows[1][0])
        self.assertIn(winner["members"], [[self.a], [self.b]])
        self.assertEqual(c.transition(self.path, winner["head"], PUB, REV), winner)


if __name__ == "__main__":
    unittest.main()
