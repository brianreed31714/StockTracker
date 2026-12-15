"""Read StockTracker paper rows only. The caller owns the read-only DB snapshot."""
from datetime import datetime
from decimal import Decimal

from stock_close import REGISTRY, UNIVERSE, instant, require


def collect(db, config, session, observed, positions, orders):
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
    require(len(orders) < 500)
    broker = {}
    for order in orders:
        require(order["asset_class"] == "us_equity" and order["symbol"] in UNIVERSE)
        if Decimal(order["filled_qty"]) > 0:
            require(order["id"] not in broker and order["filled_at"])
            require(start <= instant(datetime.fromisoformat(order["filled_at"])) <= close)
            broker[order["id"]] = (order["symbol"], order["side"],
                                   Decimal(order["filled_qty"]), Decimal(order["filled_avg_price"]))
    fills = []
    for oid, ts, symbol, side, qty, price in db.execute(
            "SELECT alpaca_order_id,ts,symbol,side,qty,price FROM fills ORDER BY ts,rowid"):
        stamp = instant(datetime.fromisoformat(ts))
        require(stamp <= close)
        if stamp >= start:
            require(broker.pop(oid, None) == (symbol, side, Decimal(str(qty)), Decimal(str(price))))
        fills.append(dict(source="StockTracker", strategy="Momentum", symbol=symbol, id=oid,
                          ts=stamp, side=side, qty=qty, price=price))
    require(not broker)
    holdings = []
    for position in positions:
        require(position["asset_class"] == "us_equity" and position["symbol"] in UNIVERSE)
        holdings.append(dict(source="StockTracker", strategy="Momentum", symbol=position["symbol"],
                             qty=Decimal(position["qty"]), unrealized=Decimal(position["unrealized_pl"])))
    return dict(source="StockTracker", paper=True, symbols=symbols, open=start, close=close,
                observed=observed, activity=activity, fills=fills, positions=holdings,
                observations=observations)
