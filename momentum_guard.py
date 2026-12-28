"""Shared safety checks for the generic long-only paper engines. No submissions."""
from datetime import timedelta
from math import isfinite

# Stable gate labels. These are preflight blocks, not broker rejections.
PREFLIGHT_BLOCKS = {
    "invalid long position": "INVALID_LONG_POSITION",
    "orders pending": "ORDERS_PENDING",
    "exposure unverified": "EXPOSURE_UNVERIFIED",
    "position already open": "POSITION_ALREADY_OPEN",
    "fills unavailable": "FILLS_UNAVAILABLE",
    "nvdl exposure pending": "NVDL_EXPOSURE_PENDING",
    "nvdl exposure unavailable": "NVDL_EXPOSURE_UNAVAILABLE",
}


def completed_bars(bars, now):
    """Alpaca timestamps label the start of each minute."""
    minute = now.replace(second=0, microsecond=0)
    closed = [bar for bar in bars if bar.timestamp < minute]
    if not closed or closed[-1].timestamp < minute - timedelta(minutes=2):
        raise ValueError("No recent completed minute")
    return closed


def advance_confirmation(symbol, bar_time, last_bar, buys, sells):
    """A repeated bar is not confirmation. A gap starts a new sequence."""
    previous = last_bar.get(symbol)
    if previous is not None and bar_time <= previous:
        return False
    if previous is None or bar_time - previous != timedelta(minutes=1):
        buys[symbol] = sells[symbol] = 0
    last_bar[symbol] = bar_time
    return True


def entry_blocker(db, client, symbol, positions, universe, day):
    """Require settled local submissions and a matching broker position snapshot.

    A submitted DAY order can be absent from both the open-order response and
    positions during a transition. Check the local journal as well.
    """
    if symbol in positions:
        return "position already open"
    outstanding = db.execute("""
        SELECT o.alpaca_order_id FROM orders o
        LEFT JOIN fills f ON f.alpaca_order_id = o.alpaca_order_id
        WHERE o.ts >= ? AND f.alpaca_order_id IS NULL
    """, (day,))
    for (order_id,) in outstanding:
        order = client.get_order_by_id(order_id)
        if (str(order.id) != order_id or order.status not in ("canceled", "expired", "rejected")
                or float(order.filled_qty) != 0):
            return "orders pending"

    quantities = dict(db.execute("""
        SELECT symbol, SUM(CASE side WHEN 'buy' THEN qty WHEN 'sell' THEN -qty END)
        FROM fills GROUP BY symbol
    """))
    for name in universe:
        position = positions.get(name)
        qty = position["qty"] if position else 0
        if position and (not isfinite(position["market_value"]) or position["market_value"] <= 0
                         or not isfinite(qty) or qty <= 0):
            return "exposure unverified"
        difference = quantities.get(name, 0) - qty
        if not isfinite(difference) or abs(difference) > 1e-7:
            return "exposure unverified"
    return None


def checked_positions(*, client, request, sync, positions, connect, symbol, universe, now):
    """Return a fresh book or an explicit preflight block, never an assumed flat book."""
    pending = client.get_orders(filter=request)
    if not isinstance(pending, list) or pending:
        return None, "orders pending"
    if not sync():
        return None, "fills unavailable"
    current = positions(strict=True)
    with connect() as db:
        block = entry_blocker(db, client, symbol, current, universe, now().date().isoformat())
    return current, block


def position_peak(db, symbol, position, price, *, observe_only=False):
    """Bind a peak to a reconciled holding. A flat book invalidates the old peak."""
    db.execute("""CREATE TABLE IF NOT EXISTS momentum_peaks (
        symbol TEXT PRIMARY KEY, entry_id TEXT NOT NULL, peak REAL NOT NULL)""")
    if not position:
        db.execute("DELETE FROM momentum_peaks WHERE symbol=?", (symbol,))
        return None, None
    qty = position["qty"]
    if not all(isfinite(x) and x > 0 for x in (qty, price, position["avg_entry_price"])):
        return None, None
    row = db.execute("""SELECT alpaca_order_id, ts, qty FROM fills
        WHERE symbol=? AND side='buy' ORDER BY ts DESC, rowid DESC LIMIT 1""",
        (symbol,)).fetchone()
    if not row or not row[0]:
        return None, None
    # The generic strategy never pyramids. A partial exit retains its peak.
    sold = db.execute("""SELECT COALESCE(SUM(qty), 0) FROM fills
        WHERE symbol=? AND side='sell' AND ts>=?""", (symbol, row[1])).fetchone()[0]
    if not abs(row[2] - sold - qty) <= 1e-7:
        return None, None
    if observe_only:
        return row[0], None
    db.execute("""INSERT INTO momentum_peaks VALUES(?,?,?)
        ON CONFLICT(symbol) DO UPDATE SET entry_id=excluded.entry_id,
        peak=CASE WHEN entry_id=excluded.entry_id THEN max(peak,excluded.peak)
                  ELSE excluded.peak END""", (symbol, row[0], price))
    peak = db.execute("SELECT peak FROM momentum_peaks WHERE symbol=?", (symbol,)).fetchone()[0]
    return row[0], peak


def exit_blocker(db, client, symbol, qty, request):
    """Require a current, fully available long and no unaccounted sale."""
    pending = client.get_orders(filter=request)
    if not isinstance(pending, list) or pending:
        return "orders pending"
    last = db.execute("""SELECT o.alpaca_order_id FROM orders o
        LEFT JOIN fills f ON f.alpaca_order_id=o.alpaca_order_id
        WHERE o.symbol=? AND o.side='sell' AND f.alpaca_order_id IS NULL
        ORDER BY o.ts DESC LIMIT 1""", (symbol,)).fetchone()
    if last:
        status = client.get_order_by_id(last[0])
        if (str(status.id) != last[0] or status.symbol != symbol
                or status.status not in ("canceled", "expired", "rejected")
                or float(status.filled_qty) != 0):
            return "orders pending"
    current = client.get_open_position(symbol)
    if (current.symbol != symbol or float(current.qty) != qty
            or float(current.qty_available) != qty):
        return "exposure unverified"
    if not client.get_clock().is_open:
        return "market closed"
    return None
