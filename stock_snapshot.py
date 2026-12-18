"""Read StockTracker paper rows only. The caller owns the read-only DB snapshot."""
from datetime import datetime
import sqlite3
import re
from decimal import Decimal

from stock_close import REGISTRY, UNIVERSE, instant, require


def coverage(ok, reason):
    if not ok:
        raise ValueError("Coverage unavailable: " + reason)


def strict_time(raw):
    """Check precision before conversion so no two distinct instants collapse."""
    coverage(isinstance(raw, str) and re.fullmatch(
        r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d{1,6}0{0,3})?(?:Z|[+-]\d\d:\d\d)", raw),
        "unsupported timestamp precision or format")
    return instant(datetime.fromisoformat(raw.replace("Z", "+00:00")))


def match_aggregate(broker_row, ledger_row):
    coverage(broker_row is not None, "missing broker aggregate")
    coverage(broker_row[0] == ledger_row[0], "aggregate timestamp mismatch")
    coverage(broker_row[1:] == ledger_row[1:], "aggregate fields mismatch")


def check_executions(broker, executions, start, close):
    """Exactly one uncapped, complete session page of paper FILL activities."""
    coverage(type(executions) in (list, tuple) and len(executions) < 100,
             "missing or possibly truncated execution page")
    totals = {}
    spans = {}
    seen = set()
    for row in executions:
        key = row["id"]
        coverage(type(key) is str and key and key not in seen, "duplicate execution")
        seen.add(key)
        oid = row["order_id"]
        coverage(row["activity_type"] == "FILL" and oid in broker, "unmatched execution")
        _, symbol, side, _, _ = broker[oid]
        coverage((row["symbol"], row["side"]) == (symbol, side), "execution identity mismatch")
        stamp = strict_time(row["transaction_time"])
        coverage(start <= stamp <= close, "cross-session execution")
        qty, price = Decimal(str(row["qty"])), Decimal(str(row["price"]))
        coverage(qty.is_finite() and price.is_finite() and qty > 0 and price > 0,
                 "invalid execution quantity or price")
        first, last = spans.get(oid, (stamp, stamp))
        spans[oid] = min(first, stamp), max(last, stamp)
        units, cash = totals.get(oid, (Decimal(0), Decimal(0)))
        totals[oid] = units + qty, cash + qty*price
    coverage(totals.keys() == broker.keys(), "missing execution group")
    for oid, (units, cash) in totals.items():
        _, _, _, qty, avg = broker[oid]
        coverage(units == qty, "incomplete or cross-session quantity")
        # The broker order average is rounded to six places. The ledger must
        # still match that aggregate exactly, including its final order time.
        coverage(avg.is_finite() and abs(cash/units-avg) <= Decimal("0.0000005"),
                 "execution average mismatch")
    return spans


def check_chronology(broker, spans):
    """An aggregate is safe only if no other order can interrupt its fills."""
    prior = {}
    for oid in sorted(broker, key=lambda k: broker[k][0]):
        final, symbol, *_ = broker[oid]
        first, last = spans[oid]
        # Activity and order clocks can differ. Require strictly disjoint
        # execution intervals in exactly the renderer's per-symbol order.
        if symbol in prior:
            prev_final, prev_last = prior[symbol]
            coverage(prev_final < final and prev_last < first,
                     "ambiguous or interleaved execution chronology")
        prior[symbol] = final, last


def collect(db, config, session, observed, positions, orders, *, executions=None):
    try:
        return _collect(db, config, session, observed, positions, orders, executions)
    except sqlite3.Error as exc:
        raise ValueError("Coverage unavailable: missing or unreadable ledger table") from exc
    except (KeyError, TypeError, ArithmeticError) as exc:
        raise ValueError("Coverage unavailable: incomplete broker evidence") from exc


def _collect(db, config, session, observed, positions, orders, executions):
    """session is an aware (open, close) pair from the paper broker calendar.

    positions and orders are direct responses from the paper API, never
    consolidated reports. No broker or database identifiers are rendered.
    """
    start, close = map(instant, session)
    require(start < close <= instant(observed))
    require(db.in_transaction)
    require(all(config.get(key) == "1" for key in
                ("REGIME_SHADOW_ENABLED", "FIN_LEVERAGE_SHADOW_ENABLED", "ZPTA_SHADOW_ENABLED")))
    require(config.get("PUSHOVER_STOCK_EOD_ENABLED") == "0")
    symbols = config["TRADE_SYMBOLS"].split(",")
    require(set(symbols) == UNIVERSE)
    activity = {}
    # These names are literals, never taken from provider or user input.
    for strategy, table, stamp, column in (
        ("Momentum", "decisions", "ts", "symbol"),
        ("Regime", "regime_decision_shadow", "ts", "symbol"),
        ("Financial leverage", "financial_leverage_signals", "ts", "candidate"),
        ("ZPTA", "zpta_shadow_trades", "entry_ts", "'ZPTA'"),
    ):
        # SQLite julianday rounds near boundaries and drops malformed values as NULL.
        # Parse the raw value first, even when it ultimately falls outside the session.
        times = []
        for symbol, ts in db.execute(f"SELECT {column}, {stamp} FROM {table}"):
            t = strict_time(ts)
            if start <= t <= close:
                require(symbol in REGISTRY[strategy])
                times.append(t)
        activity[strategy] = dict(source="StockTracker", symbols=sorted(REGISTRY[strategy]),
                                  count=len(times), latest=max(times, default=None))

    observations = {}
    for strategy, table in (("Financial leverage", "financial_leverage_shadow"),
                            ("ZPTA", "zpta_observations")):
        observations[strategy] = sum(
            start <= strict_time(ts) <= close
            for (ts,) in db.execute(f"SELECT ts FROM {table}"))
    require(type(orders) in (list, tuple) and len(orders) < 500)
    require(type(positions) in (list, tuple))
    broker = {}
    # When a caller expects capture, a missing table must never downgrade
    # verification. Existing tables also opt in even without a caller flag.
    from stock_wire_time import compare
    capture = config.get("REQUIRE_FILL_WIRE_TIME", "0")
    coverage(capture in ("0", "1"), "invalid wire evidence setting")
    has_wire = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='fill_wire_time'").fetchone() is not None
    coverage(capture != "1" or has_wire, "missing wire evidence table")
    seen_orders = set()
    for order in orders:
        require(order["asset_class"] == "us_equity" and order["symbol"] in UNIVERSE)
        oid = order["id"]
        require(type(oid) is str and oid and oid not in seen_orders)
        seen_orders.add(oid)
        quantity = Decimal(order["filled_qty"])
        require(quantity.is_finite() and quantity >= 0)
        if quantity:
            coverage(order.get("status") == "filled" and order.get("filled_at"),
                     "partial, canceled or unconfirmed order")
            stamp = strict_time(order["filled_at"])
            coverage(start <= stamp <= close, "cross-session order")
            if has_wire:
                coverage(compare(db, order) == "EXACT", "missing or conflicting wire evidence")
            broker[oid] = (stamp, order["symbol"], order["side"],
                           quantity, Decimal(order["filled_avg_price"]))
        else:
            require(order.get("filled_at") is None)
    spans = check_executions(broker, executions, start, close)
    evidence = broker.copy()
    fills = []
    ledger_ids = set()
    for oid, ts, symbol, side, qty, price in db.execute(
            "SELECT alpaca_order_id,ts,symbol,side,qty,price FROM fills ORDER BY ts,rowid"):
        coverage(oid not in ledger_ids, "duplicate aggregate ledger order")
        ledger_ids.add(oid)
        stamp = strict_time(ts)
        require(stamp <= close)
        if stamp >= start:
            match_aggregate(broker.pop(oid, None),
                            (stamp, symbol, side, Decimal(str(qty)), Decimal(str(price))))
        fills.append(dict(source="StockTracker", strategy="Momentum", symbol=symbol, id=oid,
                          ts=stamp, side=side, qty=qty, price=price))
    coverage(not broker, "broker order missing from ledger")
    check_chronology(evidence, spans)
    holdings = []
    for position in positions:
        require(position["asset_class"] == "us_equity" and position["symbol"] in UNIVERSE)
        holdings.append(dict(source="StockTracker", strategy="Momentum", symbol=position["symbol"],
                             qty=Decimal(position["qty"]), unrealized=Decimal(position["unrealized_pl"])))
    return dict(source="StockTracker", paper=True, symbols=symbols, open=start, close=close,
                observed=observed, activity=activity, fills=fills, positions=holdings,
                observations=observations)


def precision_audit(listed, details, ledger, executions, start, close):
    """Read-only diagnostic. Never substitutes for match_aggregate or authorizes delivery.

    Inputs are raw filled orders from list/detail, ledger tuples in fills column
    order and an independently paginated FILL set. No temporal nearest matching.
    """
    from datetime import timedelta

    def index(rows, key):
        result = {}
        for row in rows:
            oid = key(row)
            coverage(type(oid) is str and oid.strip() and oid not in result,
                     "missing or duplicate order identity")
            result[oid] = row
        return result

    def fields(symbol, side, quantity, price):
        coverage(symbol in UNIVERSE and side in ("buy", "sell"), "invalid order identity")
        numbers = (Decimal(str(quantity)), Decimal(str(price)))
        coverage(all(x.is_finite() and x > 0 for x in numbers), "invalid order values")
        return (symbol, side, *numbers)

    def financial(order):
        coverage(order["status"] == "filled" and order["asset_class"] == "us_equity",
                 "unconfirmed order")
        return fields(order["symbol"], order["side"], order["filled_qty"], order["filled_avg_price"])

    def parse(raw):
        match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(?:Z|\+00:00)", raw)
        coverage(match, "unexpected UTC timestamp")
        fraction = match[2] or ""
        stamp = instant(datetime.fromisoformat(raw.replace("Z", "+00:00")))
        tail = int(fraction.ljust(9, "0")[6:])
        coverage(start <= stamp <= close and not (stamp == close and tail), "outside session")
        return stamp, tail, len(fraction)

    try:
        coverage(start < close, "invalid session")
        orders = index(listed, lambda r: r["id"])
        stored = index(ledger, lambda r: r[0])
        individual = index(details, lambda r: r["id"])
        coverage(orders.keys() == stored.keys() == individual.keys(), "order sets differ")
        broker, result = {}, {}
        for oid, order in orders.items():
            detail = individual[oid]
            _, raw, symbol, side, qty, price = stored[oid]
            exact = financial(order)
            coverage(exact == financial(detail) == fields(symbol, side, qty, price),
                     "order fields differ")
            a, a_tail, a_digits = parse(order["filled_at"])
            b, b_tail, b_digits = parse(raw)
            d, tail, digits = parse(detail["filled_at"])
            broker[oid] = (a, *exact)
            if (a, a_tail) == (b, b_tail) == (d, tail):
                result[oid] = "exact"
            elif (a_digits <= 6 and b_digits <= 6 and digits > 6 and tail != 500
                  and a == b == d + timedelta(microseconds=int(tail > 500))):
                result[oid] = "list_ledger_agree_detail_rounds_to_both"
            elif (a_digits <= 6 and b_digits <= 6 and digits > 6 and tail > 500
                  and d == b and a == d + timedelta(microseconds=1)):
                result[oid] = "consistent_with_truncation_and_rounding_only"
            else:
                result[oid] = "unresolved"
        check_executions(broker, executions, start, close)
        for execution in executions:
            parse(execution["transaction_time"])
        return result
    except (KeyError, TypeError, IndexError, ArithmeticError, OverflowError) as exc:
        raise ValueError("Coverage unavailable: malformed precision evidence") from exc



def captured_report(ledger_path, config, session, observed, positions, orders, *, executions):
    """Non-dispatching entry point for prospective captured paper sessions.

    The capture policy is fixed by this caller, never inferred from database
    contents. Only committed rows are visible. No fallback to a legacy read,
    retry, migration, reservation or send on failure.
    """
    from contextlib import closing
    from pathlib import Path
    from stock_close import render

    policy = dict(config)
    policy["REQUIRE_FILL_WIRE_TIME"] = "1"
    uri = Path(ledger_path).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        snapshot = collect(db, policy, session, observed, positions, orders,
                           executions=executions)
        return render(snapshot)
