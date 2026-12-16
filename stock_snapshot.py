"""Read StockTracker paper rows only. The caller owns the read-only DB snapshot."""
from datetime import datetime
import sqlite3
from decimal import Decimal

from stock_close import REGISTRY, UNIVERSE, instant, require


def coverage(ok, reason):
    if not ok:
        raise ValueError("Coverage unavailable: " + reason)


def match_aggregate(broker_row, ledger_row):
    coverage(broker_row is not None, "missing broker aggregate")
    coverage(broker_row[0] == ledger_row[0], "aggregate timestamp mismatch")
    coverage(broker_row[1:] == ledger_row[1:], "aggregate fields mismatch")


def check_executions(broker, executions, start, close):
    """Exactly one uncapped, complete session page of paper FILL activities."""
    coverage(type(executions) in (list, tuple) and len(executions) < 100,
             "missing or possibly truncated execution page")
    totals = {}
    seen = set()
    for row in executions:
        key = row["id"]
        coverage(type(key) is str and key and key not in seen, "duplicate execution")
        seen.add(key)
        oid = row["order_id"]
        coverage(row["activity_type"] == "FILL" and oid in broker, "unmatched execution")
        _, symbol, side, _, _ = broker[oid]
        coverage((row["symbol"], row["side"]) == (symbol, side), "execution identity mismatch")
        stamp = instant(datetime.fromisoformat(row["transaction_time"]))
        coverage(start <= stamp <= close, "cross-session execution")
        qty, price = Decimal(str(row["qty"])), Decimal(str(row["price"]))
        coverage(qty.is_finite() and price.is_finite() and qty > 0 and price > 0,
                 "invalid execution quantity or price")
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
        sql = (f"SELECT {column}, {stamp} FROM {table} "
               f"WHERE julianday({stamp}) BETWEEN julianday(?) AND julianday(?)")
        times = []
        for symbol, ts in db.execute(sql, (start.isoformat(), close.isoformat())):
            require(symbol in REGISTRY[strategy])
            t = instant(datetime.fromisoformat(ts))
            require(start <= t <= close)
            times.append(t)
        activity[strategy] = dict(source="StockTracker", symbols=sorted(REGISTRY[strategy]),
                                  count=len(times), latest=max(times, default=None))

    observations = {}
    for strategy, table in (("Financial leverage", "financial_leverage_shadow"),
                            ("ZPTA", "zpta_observations")):
        observations[strategy] = db.execute(
            f"SELECT COUNT(*) FROM {table} WHERE julianday(ts) BETWEEN julianday(?) AND julianday(?)",
            (start.isoformat(), close.isoformat())).fetchone()[0]
    require(type(orders) in (list, tuple) and len(orders) < 500)
    require(type(positions) in (list, tuple))
    broker = {}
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
            stamp = instant(datetime.fromisoformat(order["filled_at"]))
            coverage(start <= stamp <= close, "cross-session order")
            broker[oid] = (stamp, order["symbol"], order["side"],
                           quantity, Decimal(order["filled_avg_price"]))
        else:
            require(order.get("filled_at") is None)
    check_executions(broker, executions, start, close)
    fills = []
    ledger_ids = set()
    for oid, ts, symbol, side, qty, price in db.execute(
            "SELECT alpaca_order_id,ts,symbol,side,qty,price FROM fills ORDER BY ts,rowid"):
        coverage(oid not in ledger_ids, "duplicate aggregate ledger order")
        ledger_ids.add(oid)
        stamp = instant(datetime.fromisoformat(ts))
        require(stamp <= close)
        if stamp >= start:
            match_aggregate(broker.pop(oid, None),
                            (stamp, symbol, side, Decimal(str(qty)), Decimal(str(price))))
        fills.append(dict(source="StockTracker", strategy="Momentum", symbol=symbol, id=oid,
                          ts=stamp, side=side, qty=qty, price=price))
    coverage(not broker, "broker order missing from ledger")
    holdings = []
    for position in positions:
        require(position["asset_class"] == "us_equity" and position["symbol"] in UNIVERSE)
        holdings.append(dict(source="StockTracker", strategy="Momentum", symbol=position["symbol"],
                             qty=Decimal(position["qty"]), unrealized=Decimal(position["unrealized_pl"])))
    return dict(source="StockTracker", paper=True, symbols=symbols, open=start, close=close,
                observed=observed, activity=activity, fills=fills, positions=holdings,
                observations=observations)
