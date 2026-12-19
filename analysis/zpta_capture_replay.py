"""Read the frozen STOCK-8 capture database for offline replay, without polling."""
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

from analysis.zpta_intraday import Config, NY, STEP, replay, slots

ASSET = "66ed2a8d-cd25-4fc8-ba2f-c74d1c0abe8f"


def boundary_stamp(value, boundary):
    # fromisoformat truncates nanoseconds. Never round a later print onto a cutoff.
    match = re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.(\d{1,9}))?(?:Z|[+-]\d\d:\d\d)", value)
    if not match:
        raise ValueError("invalid event timestamp")
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t == boundary and (match[1] or "")[6:].strip("0"):
        raise ValueError("after boundary")
    return t


def stamp(value):
    # Producer metadata comes from datetime.isoformat, unlike provider event times.
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", value):
        raise ValueError("invalid capture timestamp or precision")
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("timezone missing")
    return t


def paired(row, end, asof):
    """A fresh last trade alone does not establish a usable spread or bar."""
    try:
        if (row["source"] != "alpaca_otc" or row["symbol"] != "ZPTA"
                or row["valid"] is not True or row["flags"] != []
                or row.get("delayed_bar") is not None):
            return None
        # The producer verifies active status before projecting it out of the payload.
        asset = row["asset"]
        if (asset["symbol"], asset["exchange"], asset["id"], asset.get("status", "active")) != (
                "ZPTA", "OTC", ASSET, "active"):
            return None
        received = stamp(row["received_utc"])
        trade = row["trade"]
        bar, quote = row["bar"], row["quote"]
        if not (stamp(row["slot_utc"]) == stamp(row["slot_et"]) == end
                and end <= stamp(row["started_utc"]) <= received <= asof
                and end-timedelta(minutes=5) <= boundary_stamp(trade["timestamp"], end) <= end
                and boundary_stamp(bar["timestamp"], end-STEP) == end-STEP
                and bar["low"] <= trade["price"] <= bar["high"] and trade["size"] > 0):
            return None
        return dict(ticker="ZPTA", verified=True, start=end-STEP, end=end,
                    received=received, quote_time=boundary_stamp(quote["timestamp"], end),
                    bid=quote["bid"], ask=quote["ask"],
                    **{k:bar[k] for k in ("open","high","low","close","volume")})
    except (TypeError, KeyError, ValueError, OverflowError):
        return None


def from_capture(path, calendar, asof, cfg=Config()):
    """Caller supplies ordered completed broker sessions; missing rows remain gaps."""
    if not isinstance(asof, datetime) or asof.utcoffset() is None:
        raise ValueError("timezone required")
    asof = stamp(asof.isoformat())
    sessions = list(calendar)
    bars = {}
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        for start, end in sessions:
            slots(start, end)
            start, end = start.astimezone(NY), end.astimezone(NY)
            if end > asof:
                raise ValueError("unfinished session")
            day = str(start.date())
            expected = [start, *slots(start,end)]
            frozen = db.execute("SELECT calendar FROM sessions WHERE day=?", (day,)).fetchone()
            if not frozen:
                continue
            if [stamp(t) for t in json.loads(frozen[0])] != expected:
                raise ValueError("capture calendar mismatch")
            for t in expected[1:]:
                found = db.execute("SELECT payload FROM snapshots WHERE slot_et=?",
                                   (t.isoformat(),)).fetchone()
                if found:
                    bars[t] = paired(json.loads(found[0]), t, asof)
    return replay(sessions, bars, cfg)
