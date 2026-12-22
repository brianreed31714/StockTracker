"""STOCK-8 offline resolver audit. No live database, network, prices or scoring.

Input is an immutable projection of pending predictions. Integer microseconds
share a UTC epoch. IDs are unique order-preserving integer aliases. Each run
uses a private SQLite snapshot. Resume only within that snapshot. Outcomes are
audit classifications, never written back to prediction records.
"""
from bisect import bisect_left, bisect_right
from contextlib import closing
from dataclasses import dataclass
import sqlite3

MINUTE = 60_000_000


@dataclass(frozen=True)
class Finding:
    due: int
    alias: int
    reason: str
    terminal: bool


def pages(rows, receipts, *, opening, close, cutoff, asof, size=500):
    """Yield bounded batches ordered by (due, alias), including invalid rows.

    rows: (due, alias, created, reference bar start, horizon minutes)
    receipts: one earliest receipt per minute start. Supply None when
    provider timestamp semantics cannot establish bar completion.
    cutoff is the resolver's latest bar start, distinct from receipt time.
    Terminal means no further outcome search for this session. A late receipt
    may explain a gap retrospectively but cannot qualify as on-time.
    """
    if type(size) is not int or not 1 <= size <= 500:
        raise ValueError("page size must be 1..500")
    if not all(type(t) is int for t in (opening, close, cutoff, asof)):
        raise ValueError("integer times required")
    if not opening < close or not opening <= cutoff <= min(close, asof):
        raise ValueError("invalid session or future cutoff")
    receipts = dict(receipts)
    if any(type(t) is not int or (r is not None and
           (type(r) is not int or r < t)) for t, r in receipts.items()):
        raise ValueError("invalid bar or receipt")
    # Exclude future knowledge before looking for a matching outcome.
    starts = sorted(t for t, r in receipts.items() if r is not None and t + MINUTE <= r <= asof
                    and opening <= t <= cutoff and t + MINUTE <= min(close, asof))

    def classify(due, created, bar, horizon):
        if created >= due:
            return "CREATED_AT_OR_AFTER_DUE", True
        if created < opening:
            return "OLDER_SESSION", True
        if created > close or bar > created or horizon <= 0 or due != created + horizon * MINUTE:
            return "INVALID_TIMING", True
        if bar < opening:
            return "PRIOR_REFERENCE", True
        if receipts.get(bar) is None or not bar + MINUTE <= receipts[bar] <= created:
            return "REFERENCE_UNAVAILABLE_AT_CREATION", True
        deadline = min(due + MINUTE, close)
        # Original rule: due <= bar end <= due + 60s.
        matches = starts[bisect_left(starts, due - MINUTE):bisect_right(starts, due)]
        if any(receipts[t] <= deadline for t in matches):
            return "ON_TIME_UNVERIFIED", True
        if asof < deadline:
            return "WINDOW_OPEN", False
        return ("LATE_ONLY" if matches else "MISSING_AT_DEADLINE"), True

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE pending(d INTEGER NOT NULL,i INTEGER UNIQUE NOT NULL,"
                   "c INTEGER NOT NULL,b INTEGER NOT NULL,h INTEGER NOT NULL,PRIMARY KEY(d,i))")
        for row in rows:
            if len(row) != 5 or not all(type(x) is int for x in row):
                raise ValueError("invalid projection")
            db.execute("INSERT INTO pending VALUES (?,?,?,?,?)", row)
        db.commit()
        db.execute("PRAGMA query_only=ON")
        cursor = None
        while True:
            sql = "SELECT d,i,c,b,h FROM pending WHERE d<=?"
            args = [cutoff]
            if cursor is not None:
                sql += " AND (d,i)>(?,?)"
                args.extend(cursor)
            batch = db.execute(sql + " ORDER BY d,i LIMIT ?", (*args, size)).fetchall()
            if not batch:
                return
            # Always advance past the last examined row, even for an entire
            # page of invalid or unresolved predictions.
            cursor = batch[-1][:2]
            yield tuple(Finding(d, i, *classify(d, c, b, h)) for d, i, c, b, h in batch)
