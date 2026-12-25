"""Read-only EMA shadow study. Run separately from the paper engine."""
import argparse
import json
import math
import sqlite3
from collections import defaultdict, deque
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def stamp(value):
    dt = datetime.fromisoformat(value)
    # Naive lab timestamps share one local wall clock. Do not use host TZ.
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def number(value):
    x = float(value)
    if not math.isfinite(x):
        raise ValueError("Non-finite input")
    return x


class Trend:
    def __init__(self, minutes):
        self.seconds = minutes * 60
        self.bucket = self.price = self.spread = None
        self.ema = []
        self.count = 0
        self.last_sample = None
        self.signs = deque(maxlen=10)
        self.metrics = None

    def observe(self, when, price=None):
        bucket = int(when // self.seconds)
        if self.last_sample is not None and (bucket - self.last_sample) * self.seconds > MAX_GAP * 60:
            self.__init__(self.seconds // 60)
        if self.bucket is not None and bucket > self.bucket:
            self.close()
            self.bucket = None
        if price is not None and price > 0:
            self.bucket, self.price = bucket, price
            self.last_sample = bucket
        return self.metrics

    def close(self):
        old = self.ema or [self.price] * 3
        self.ema = [v + 2 * (self.price - v) / (n + 1)
                    for v, n in zip(old, PERIODS)]
        fast, slow, long = self.ema
        spread = 100 * (fast / slow - 1)
        self.signs.append(int(fast > slow))
        self.count += 1
        if self.count >= PERIODS[-1]:
            self.metrics = dict(fast=fast, slow=slow, long=long,
                                direction=int(fast > slow) - int(fast < slow),
                                spread_pct=spread, expansion_pp=spread - self.spread,
                                persistence=sum(self.signs) / len(self.signs))
        self.spread = spread


def verdict(trends):
    if any(t is None for t in trends):
        return "UNKNOWN"
    return "KEEP" if all(t["direction"] > 0 for t in trends) else "SKIP"


def summarize(trades):
    result = {}
    for group in ("ALL", "KEEP", "SKIP", "UNKNOWN", "FILTERED"):
        values = [p for label, p in trades if group in ("ALL", label)
                  or (group == "FILTERED" and label != "SKIP")]
        equity = peak = drawdown = 0
        for p in values:
            equity += p
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
        wins = sum(p > 0 for p in values)
        result[group] = dict(count=len(values), wins=wins, losses=sum(p < 0 for p in values),
                             win_rate=wins / len(values) if values else None,
                             pnl_usd=equity, closed_drawdown_usd=drawdown)
    return result


def replay(events, output):
    books = {}
    outcomes = defaultdict(list)
    counts = defaultdict(int)
    for when, asset, price, model, action, key, pnl in events:
        if asset not in books:
            books[asset] = [Trend(m) for m in MINUTES]
        trends = [t.observe(when, price) for t in books[asset]]
        if not action:
            continue
        label = verdict(trends)
        counts[action + "/" + label] += 1
        if pnl is not None:
            closed, amount = pnl
            outcomes[model].append((closed, label, amount))
        print(json.dumps(dict(time=when, asset=asset, model=model, action=action,
                              reference=key, primary=trends[0], confirmation=trends[1],
                              entry_filter=label, outcome=pnl), allow_nan=False), file=output)
    return dict(minutes=MINUTES, periods=PERIODS, coverage=dict(counts),
                closed={model: summarize([(label, p) for _, label, p in sorted(rows)])
                        for model, rows in outcomes.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, help="New private directory")
    args = parser.parse_args()
    args.output.mkdir(mode=0o700)
    with (args.output / "events.jsonl").open("x", encoding="utf8") as output:
        report = replay(read_events(args.source), output)
    with (args.output / "summary.json").open("x", encoding="utf8") as out:
        json.dump(report, out, indent=2, allow_nan=False)
    print(json.dumps(report, indent=2))


PERIODS = (9, 21, 50)
MINUTES = (5, 15)
# Carry observed bars across weekends and holidays, never synthesize closes.
MAX_GAP = 4 * 24 * 60


def round_trips(db):
    inventory = {}
    for ts, symbol, side, qty, price, order_id, submitted, signal_price in db.execute("""
            SELECT f.ts,f.symbol,lower(f.side),f.qty,f.price,f.alpaca_order_id,o.ts,o.price
            FROM fills f LEFT JOIN orders o ON f.alpaca_order_id=o.alpaca_order_id
            ORDER BY f.ts, f.rowid"""):
        qty, price = number(qty), number(price)
        if qty <= 0 or price <= 0 or side not in ("buy", "sell"):
            raise ValueError("Invalid fill")
        if side == "buy":
            if symbol not in inventory:
                matched = None
                if submitted:
                    matched = db.execute("""
                        SELECT id,ts FROM decisions WHERE symbol=? AND decision='BUY'
                        AND ts<=? AND price=? ORDER BY ts DESC LIMIT 1""",
                        (symbol, submitted, signal_price)).fetchone()
                    if matched and not (0 <= stamp(submitted) - stamp(matched[1]) <= 120
                                        and stamp(matched[1]) <= stamp(ts)):
                        matched = None
                inventory[symbol] = [0, 0, matched, order_id]
            else:
                inventory[symbol][2] = None  # Multi-entry position
        if symbol not in inventory:
            raise ValueError("Missing opening fill. Supply complete history.")
        pos = inventory[symbol]
        delta = qty if side == "buy" else -qty
        pos[0] += delta
        pos[1] -= delta * price
        if pos[0] < -1e-8:
            raise ValueError("Oversold inventory")
        if abs(pos[0]) < 1e-8:
            yield symbol, pos[2], pos[3], (stamp(ts), pos[1])
            del inventory[symbol]


def read_events(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        closed = {}
        for asset, matched, ref, outcome in round_trips(db):
            if matched:
                closed[matched[0]] = outcome
            else:
                yield outcome[0], "unknown:" + asset, None, "stocks", "UNMATCHED", ref, outcome
        stream = db.execute("""
            SELECT ts,symbol,price,decision,id FROM decisions
            UNION ALL
            SELECT ts,symbol,NULL,'GATE_' || final_disposition,event_id
            FROM decision_funnel WHERE side='BUY'
            ORDER BY ts""")
        for ts, asset, price, action, key in stream:
            sample = None if price is None else number(price)
            yield stamp(ts), asset, sample, "stocks", action, key, closed.get(key)


if __name__ == "__main__":
    main()
