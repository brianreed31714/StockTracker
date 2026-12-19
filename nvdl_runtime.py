"""One optional sleeve inside the existing paper loop. No independent scheduler."""
from datetime import timedelta
from math import isfinite

from nvdl_catalyst import EXECUTION, due_slot, evaluate_slot


def wake_target(now, opened, target):
    """During engine warmup visit each quarter, and check risk every minute."""
    interval = timedelta(minutes=15)
    return min(target, now + timedelta(minutes=1), now + interval - (now-opened) % interval)


def risk_reason(position, close, now, high, *, stop, take, activation, trail):
    if position is None:
        return None
    if not isfinite(position["qty"]) or position["qty"] <= 0:
        raise ValueError("not a long position")
    if close - now <= timedelta(minutes=15):
        return "session exit"
    entry, price = position["avg_entry_price"], position["current_price"]
    if not all(isfinite(x) and x > 0 for x in (entry, price, high)):
        raise ValueError("invalid position mark")
    if price <= entry * (1 - min(stop, .02)):
        return "hard stop"
    if price >= entry * (1 + take):
        return "take profit"
    if high >= entry * (1 + activation) and price <= high * (1 - trail):
        return "trailing stop"
    return None


def tick(db, *, now, opened, close, paper, positions, limits, entry_allowed,
         collect, classify, clock, route, drain=False):
    if paper is not True or not opened <= now < close:
        return
    pos = positions.get(EXECUTION)
    reason = None
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS nvdl_marks(
            ts TEXT PRIMARY KEY, qty REAL, unrealized REAL)""")
        db.execute("INSERT OR IGNORE INTO nvdl_marks VALUES (?,?,?)",
                   (now.isoformat(), pos["qty"] if pos else 0, pos.get("unrealized_pl") if pos else 0))
    if pos:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS nvdl_peak(day TEXT PRIMARY KEY, high REAL)")
            db.execute("""INSERT INTO nvdl_peak VALUES (?,?) ON CONFLICT(day)
                          DO UPDATE SET high=max(high,excluded.high)""",
                       (opened.isoformat(), pos["current_price"]))
            high = db.execute("SELECT high FROM nvdl_peak WHERE day=?",
                              (opened.isoformat(),)).fetchone()[0]
        reason = risk_reason(pos, close, now, high, **limits)
        if drain:
            reason = "rollback exit"
    if reason:
        # Do not wait for a news fetch or an inference to flatten.
        route("SELL", reason, now)
    if not due_slot(now, opened, close):
        return
    result = evaluate_slot(db, now=now, opened=opened, close=close, paper=paper,
                           held=bool(pos), risk_exit=bool(reason), entry_allowed=entry_allowed and not drain,
                           collect=(lambda: (None, None, None, {"risk": reason})) if reason else collect,
                           classify=classify, clock=clock)
    if result and not reason and result[1] in ("BUY", "SELL"):
        route(result[1], result[2], now)
    return result
