from collections import Counter
from hashlib import sha256
from pathlib import Path
import sqlite3
import unittest

from analysis.resolver_audit import MINUTE as M, pages


def fixture():
    text = Path(__file__).with_name("resolver_10516.txt").read_text(encoding="ascii")
    assert sha256(text.encode()).hexdigest() == "e30ec114b8d01f087c7322392c78baa44ff536fa884c344fb810ef176cc58ae1"
    groups, bars = text.strip().split("\nb,r\n")
    rows = []
    for line in groups.splitlines()[1:]:
        d, c, b, h, aliases = line.split(",")
        rows.extend((int(d), int(i), int(c), int(b), int(h)) for i in aliases.split())
    receipts = {}
    for line in bars.splitlines():
        b, r = line.split(",")
        receipts[int(b)] = None if r == "-" else int(r)
    return rows, receipts


def digest(ids):
    return sha256(",".join(map(str, ids)).encode()).hexdigest()


class Selection(unittest.TestCase):
    def test_frozen_page_membership_and_replay(self):
        rows, receipts = fixture()
        opening = (16 * 1440 + 870) * M
        close = opening + 390 * M
        opts = dict(opening=opening, close=close, cutoff=1456826000000, asof=close)
        self.assertEqual(len(rows), 932)
        self.assertEqual(digest(r[1] for r in rows[:500]),
                         "1aaa8094ed27ff8ea80b9b71f6e63f1ce25a80087c9ec1266056af49227ea06b")
        a, b = pages(rows, receipts, **opts)
        self.assertEqual((len(a), len(b)), (500, 416))
        self.assertEqual((a[-1].due, a[-1].alias), (1442355448390, 912))
        self.assertEqual(digest(r.alias for r in a),
                         "3309e2a84529538b1e6eac87108d85892919715d7c1a77034206ee55030d8271")
        self.assertEqual(digest(r.alias for r in b),
                         "7397857096d08350c15e80d0d95622edb2e5931e7a0b0775191271cc4a70cded")
        self.assertEqual(Counter(x.reason for x in a), dict(
            CREATED_AT_OR_AFTER_DUE=12, OLDER_SESSION=452,
            PRIOR_REFERENCE=8, MISSING_AT_DEADLINE=28))
        self.assertEqual(Counter(x.reason for x in b), dict(
            PRIOR_REFERENCE=12, MISSING_AT_DEADLINE=332, LATE_ONLY=72))
        self.assertEqual(sum(d > close and bar >= opening for d, _, _, bar, _ in rows), 12)
        self.assertEqual(len({x.alias for x in a+b}), 916)
        self.assertTrue(all(x.terminal for x in a+b))
        again = pages(reversed(rows), receipts, size=17, **opts)
        self.assertEqual(tuple(x for page in again for x in page), a+b)

    def test_same_due_across_invalid_page(self):
        rows = [(2*M, i, 2*M, 0, 1) for i in range(500)]
        rows.append((2*M, 500, M, 0, 1))
        first, last = pages(rows, {0:M, M:2*M}, opening=0, close=4*M, cutoff=2*M, asof=3*M)
        self.assertEqual(len(first), 500)
        self.assertEqual(last[0].reason, "ON_TIME_UNVERIFIED")

    def test_receipts_and_no_future_leakage(self):
        def one(received, asof, entry=M):
            batch, = pages([(2*M, 1, M, 0, 1)], {0:entry, M:received},
                           opening=0, close=4*M, cutoff=2*M, asof=asof)
            return batch[0].reason, batch[0].terminal
        self.assertEqual(one(3*M, 3*M), ("ON_TIME_UNVERIFIED", True))
        self.assertEqual(one(3*M+1, 3*M-1), ("WINDOW_OPEN", False))
        self.assertEqual(one(3*M+1, 3*M), ("MISSING_AT_DEADLINE", True))
        self.assertEqual(one(3*M+1, 3*M+1), ("LATE_ONLY", True))
        self.assertEqual(one(None, 4*M), ("MISSING_AT_DEADLINE", True))
        self.assertEqual(one(2*M, 4*M, M+1), ("REFERENCE_UNAVAILABLE_AT_CREATION", True))

    def test_duplicate_ids_and_limits(self):
        opts = dict(opening=0, close=4*M, cutoff=2*M, asof=3*M)
        with self.assertRaises(sqlite3.IntegrityError):
            list(pages([(M, 1, 0, 0, 1), (2*M, 1, M, 0, 1)], {}, **opts))
        for size in [0, -1, 501, True]:
            with self.assertRaises(ValueError):
                list(pages([], {}, size=size, **opts))
        self.assertEqual(list(pages([], {}, **opts)), [])

    def test_completed_minute_boundaries(self):
        def check(bar=0, reference=M, outcome=2*M, now=3*M):
            page, = pages([(2*M, 1, M, bar, 1)], {bar:reference, M:outcome},
                          opening=0, close=4*M, cutoff=2*M, asof=now)
            return page[0].reason, page[0].terminal

        absent = ("REFERENCE_UNAVAILABLE_AT_CREATION", True)
        self.assertEqual(check(), ("ON_TIME_UNVERIFIED", True))
        self.assertEqual(check(reference=M-1), absent)
        self.assertEqual(check(bar=1, reference=M), absent)
        self.assertEqual(check(bar=M-1, reference=M-1), absent)
        self.assertEqual(check(reference=None), absent)
        self.assertEqual(check(outcome=2*M-1, now=2*M), ("WINDOW_OPEN", False))
        self.assertEqual(check(outcome=2*M-1), ("MISSING_AT_DEADLINE", True))
