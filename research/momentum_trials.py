"""Local-only prospective momentum comparisons. No broker clients or routes."""
from collections import defaultdict
from datetime import datetime, timedelta, time
from math import isfinite
from statistics import mean
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
MINUTE = timedelta(minutes=1)
# Predefined overlap proxy, not an estimated correlation matrix.
GROWTH = frozenset("SPY QQQ NVDA AAPL TSLA AMZN NBIS NVDL".split())


def atr_fraction(bars):
    """Simple mean of 14 true ranges using consecutive, completed session bars."""
    window = bars[-15:]
    if len(window) != 15 or window[0].timestamp.astimezone(ET).time() < time(9, 30):
        return None
    ranges = []
    for prev, bar in zip(window, window[1:]):
        if bar.timestamp - prev.timestamp != MINUTE:
            return None
        high, low, close, prior = map(float, (bar.high, bar.low, bar.close, prev.close))
        if not all(isfinite(v) and v > 0 for v in (high, low, close, prior)) or not low <= close <= high:
            return None
        ranges.append(max(high, prior) - min(low, prior))
    return mean(ranges) / close


def record(db, *, now, close, samples, positions, limits, warmup=False):
    """Retain the first observed version of each minute and freeze entry inputs."""
    db.execute("""CREATE TABLE IF NOT EXISTS momentum_trials_v1(
        day TEXT, symbol TEXT, bar INTEGER, received INTEGER, price REAL, phase TEXT,
        signal INTEGER, trend INTEGER, atr REAL, budget REAL, overlap REAL,
        entry_id TEXT, basis REAL, peak REAL, PRIMARY KEY(symbol,bar))""")
    db.execute("CREATE INDEX IF NOT EXISTS momentum_trials_by_day ON momentum_trials_v1(day)")
    day = now.astimezone(ET).date().isoformat()
    if not now < close or close.astimezone(ET).date().isoformat() != day:
        return
    spy = next((s for s in samples if s["symbol"] == "SPY"), None)
    exposure = sum(p["market_value"] for p in positions.values())
    group = sum(p["market_value"] for name, p in positions.items() if name in GROWTH)
    room = min(limits["trade"], limits["total"] - exposure)
    if len(positions) >= limits["positions"] or room < 10:
        room = 0
    for sample in samples:
        symbol = sample["symbol"]
        bar = datetime.fromisoformat(sample["bar_time"])
        if (not MINUTE <= now - bar < 3 * MINUTE or bar.astimezone(ET).date().isoformat() != day
                or bar.astimezone(ET).time() < time(9, 30)
                or not isfinite(sample["price"]) or sample["price"] <= 0):
            continue
        phase = "open" if warmup else "close" if close - now <= 5 * MINUTE else "regular"
        signal = not warmup and sample.get("decision") == "BUY" and symbol not in positions
        trend = None
        if signal and spy and spy["bar_time"] == sample["bar_time"] and spy.get("atr") is not None:
            trend = int(spy["momentum_15m"] > 0 and sample["momentum_5m"] > 0
                        and (symbol == "SPY" or sample["momentum_15m"] > spy["momentum_15m"]))
        cap = max(0, limits["total"] * .5 - group) if symbol in GROWTH else room
        position = positions.get(symbol, {})
        db.execute("""INSERT OR IGNORE INTO momentum_trials_v1
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                day, symbol, int(bar.timestamp()), int(now.timestamp()), sample["price"], phase,
                int(signal), trend, sample.get("atr"), room, min(room, cap),
                sample.get("_holding"), position.get("avg_entry_price"), sample.get("_peak")))


def compare_entries(rows):
    """One confirmed candidate per symbol/date. Enter on the next observed bar."""
    marks = {(r["symbol"], r["bar"]): r for r in rows}
    seen, pairs = set(), []
    for signal in sorted(rows, key=lambda r: r["bar"]):
        symbol = signal["symbol"]
        if not signal["signal"] or symbol in seen:
            continue
        seen.add(symbol)
        start = signal["bar"] + 60
        entry, end, spy, bench = [marks.get(key) for key in (
            (symbol, start), (symbol, start+1800), ("SPY", start), ("SPY", start+1800))]
        if (not all((entry, end, spy, bench)) or signal["trend"] is None
                or not signal["atr"] or signal["budget"] < 10
                or signal["received"] >= start+60
                or min(entry["received"], spy["received"]) <= signal["received"]
                or max(entry["received"], spy["received"]) >= min(end["received"], bench["received"])):
            continue
        # Cap risk at 1% of the available allocation for a two-ATR move.
        size = min(1, .01 / (2 * signal["atr"]))
        overlap = signal["overlap"] / signal["budget"] if signal["overlap"] >= 10 else 0
        if size * signal["budget"] < 10:
            size = 0
        weights = dict(baseline=1, trend=signal["trend"], volatility=size,
                       overlap=overlap, cash=0, spy=1)
        pairs.append((end["price"]/entry["price"] - 1, bench["price"]/spy["price"] - 1, weights))
    results = {}
    for cost in (0, 5, 10):
        grouped = defaultdict(list)
        for move, market, weights in pairs:
            for name, weight in weights.items():
                grouped[name].append(weight * ((market if name == "spy" else move) - 2*cost/10000))
        results[str(cost)] = {name: round(100 * mean(values), 5) for name, values in grouped.items()}
    return {"candidates": len(seen), "matched": len(pairs), "unresolved": len(seen)-len(pairs),
            "mean_pct_by_one_way_bps": results}


def overnight(prior, today, limits):
    """Compare pre-close cash, early protection and the first regular mark."""
    comparisons = []
    for symbol in {r["symbol"] for r in prior if r["entry_id"]}:
        previous = max((r for r in prior if r["symbol"] == symbol), key=lambda r: r["bar"])
        path = sorted((r for r in today if r["symbol"] == symbol), key=lambda r: r["bar"])
        anchor = next((r for r in path if r["phase"] == "regular"), None)
        if not (previous["entry_id"] and previous["peak"] and previous["basis"] and anchor):
            continue
        morning = [r for r in path if r["bar"] < anchor["bar"]]
        if not morning or any(r["entry_id"] != previous["entry_id"] for r in morning+[anchor]):
            continue
        first = datetime.fromtimestamp(morning[0]["bar"], ET)
        if (first.hour, first.minute) != (9, 30) or any(
                b["bar"]-a["bar"] != 60 for a, b in zip(morning, morning[1:]+[anchor])):
            continue
        high, basis = previous["peak"], previous["basis"]
        exit_price = anchor["price"]
        for bar, following in zip(morning, morning[1:]+[anchor]):
            price = bar["price"]
            high = max(price, high)
            move = price/basis-1
            if bar["received"] >= following["bar"] + 60:
                exit_price = None
                break
            if (move <= -limits["stop"] or move >= limits["take"] or
                    (high/basis-1 >= limits["activation"] and price/high-1 <= -limits["trail"])):
                exit_price = following["price"]
                break
        if exit_price is None:
            continue
        comparisons.append((anchor["price"]/previous["price"]-1, exit_price/previous["price"]-1))
    # All three policies liquidate once. Use the same assumed sell cost.
    return {"matched": len(comparisons), "mean_pct_at_5bps_sell": {
        name: round(100 * mean(pair[i] for pair in comparisons) - .05, 5)
        for i, name in enumerate(("warmup", "early"))} | {"preclose": -.05}
        if comparisons else {}}


def summary(db, day, limits):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='momentum_trials_v1'").fetchone():
        return {"status": "NO_OBSERVATIONS"}
    rows = [dict(r) for r in db.execute("SELECT * FROM momentum_trials_v1 WHERE day=?", (day,))]
    if not rows:
        return {"status": "NO_OBSERVATIONS"}
    # Adjacent calendar days only. Never assume a weekend or holiday was a session.
    before = (datetime.fromisoformat(day) - timedelta(days=1)).date().isoformat()
    prior = [dict(r) for r in db.execute(
        "SELECT * FROM momentum_trials_v1 WHERE day=? AND phase='close'", (before,))]
    return {"status": "SHADOW_ONLY", "observations": len(rows), "validation": validation(db, day),
            "opening_marks": sum(r["phase"] == "open" for r in rows),
            "entry_30m": compare_entries(rows), "overnight": overnight(prior, rows, limits)}


def validation(db, through):
    """Fixed rules, expanding forward windows, last block withheld until complete."""
    days = [r[0] for r in db.execute(
        "SELECT DISTINCT day FROM momentum_trials_v1 WHERE day<=? ORDER BY day LIMIT 40", (through,))]
    # No parameter refitting. Only future days after a 20-session collection period count.
    result = {"observed_dates": len(days), "windows": [], "holdout": None,
              "status": "COLLECTING", "promotion": "DISABLED"}
    for start, stop in ((20, 25), (25, 30), (30, 40)):
        if len(days) < stop:
            break
        counts, returns = 0, defaultdict(float)
        missing = 0
        for day in days[start:stop]:
            rows = [dict(r) for r in db.execute("SELECT * FROM momentum_trials_v1 WHERE day=?", (day,))]
            matched = compare_entries(rows)
            counts += matched["matched"]
            missing += matched["unresolved"]
            for cost in ("5", "10"):
                for name, value in matched["mean_pct_by_one_way_bps"][cost].items():
                    returns[f"{name}_{cost}bps"] += value * matched["matched"]
        block = {"from": days[start], "through": days[stop-1], "matched": counts,
                 "unresolved": missing, "mean_pct": {
                     k: round(total/counts, 5) for k, total in returns.items() if counts}}
        if stop == 40:
            result["holdout"] = block
            result["status"] = "REVIEW_COVERAGE_AND_COSTS"
        else:
            result["windows"].append(block)
    return result
