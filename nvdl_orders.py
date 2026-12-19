"""NVDL only. Submit through the engine's paper client and shared order ledger."""
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_CEILING

from alpaca.common.enums import BaseURL
from alpaca.trading.requests import GetOrdersRequest, LimitOrderRequest, MarketOrderRequest

from nvdl_catalyst import EXECUTION, STRATEGY, fresh, number


def ownership_window(db):
    """Each new entry requires a verified flat book. Keep its full exit chain."""
    return db.execute("""SELECT claim,ts,side,order_id FROM nvdl_routes
        WHERE ts >= coalesce((SELECT max(ts) FROM nvdl_routes WHERE side='BUY'),'')
        ORDER BY ts,claim""").fetchall()


def exposure_confirmed(db, client, positions, day):
    """Do not reuse capital while a sleeve order is unresolved."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nvdl_routes'").fetchone():
        return EXECUTION not in positions
    net = Decimal(0)
    for claim, ts, side, order_id in ownership_window(db):
        if not order_id or ts[:10] > day:
            return False
        order = client.get_order_by_id(order_id)
        if (str(order.id) != order_id or order.client_order_id != claim or order.side != side.lower()
                or order.symbol != EXECUTION or order.status not in ("filled", "canceled", "expired", "rejected")):
            return False
        filled = Decimal(str(order.filled_qty or 0))
        if not filled.is_finite() or filled < 0:
            return False
        net += filled if side == "BUY" else -filled
    return net >= 0 and net == Decimal(str(positions.get(EXECUTION, {}).get("qty", 0)))


def route(db, *, client, paper, action, reason, opened, close, clock, quote,
          limits, trades, realized, record):
    if (paper is not True or getattr(client, "_sandbox", None) is not True
            or getattr(client, "_base_url", None) != BaseURL.TRADING_PAPER
            or action not in ("BUY", "SELL")):
        return "route denied"
    now = clock()
    if not opened <= now < close:
        return "closed"
    day = opened.date().isoformat()
    prefix = "nvdl1-" + day + "-"
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS nvdl_routes(
                   claim TEXT PRIMARY KEY, ts TEXT, side TEXT, reason TEXT, order_id TEXT)""")
    pending = client.get_orders(filter=GetOrdersRequest(status="open", limit=500))
    buying = action == "BUY"
    if len(pending) >= 500 or any(o.symbol == EXECUTION for o in pending) or (buying and pending):
        return "pending order"
    positions = list(client.get_all_positions())
    position = next((p for p in positions if p.symbol == EXECUTION), None)
    window = ownership_window(db)
    if buying:
        if position or len(positions) >= limits["positions"]:
            return "position limit"
        if any(c == prefix + "buy" for c, *_ in window):
            return "already claimed"
        if not exposure_confirmed(db, client, {}, day):
            return "prior exposure unresolved"
        if trades() + 2 > limits["trades"] or realized() <= -limits["loss"]:
            return "daily limit"
        if any(not number(x) or x <= 0 for x in limits.values()):
            return "invalid limits"
        account = client.get_account()
        exposure = sum(abs(float(p.market_value)) for p in positions)
        cash = float(account.cash)
        if (account.trading_blocked or account.account_blocked or not number(cash)
                or not number(exposure) or now >= close - timedelta(minutes=30)):
            return "entry restricted"
        budget = min(500, limits["trade"], limits["exposure"]-exposure, cash-1)
        q = quote()
        if (not q or q.get("symbol") != EXECUTION or not fresh(q.get("timestamp"), clock(), 5)
                or not all(number(q.get(k)) for k in ("ask", "bid", "ask_size"))
                or not 0 < q["bid"] <= q["ask"] <= q["bid"] * 1.002):
            return "invalid quote"
        # Pay at most five bps above the displayed offer, rounded to cents.
        price = float((Decimal(str(q["ask"])) * Decimal("1.0005")).quantize(
            Decimal(".01"), rounding=ROUND_CEILING))
        qty = min(int(budget // price), int(q["ask_size"]))
        if qty < 1 or qty * price < 10:
            return "insufficient size"
        claim = prefix + "buy"
        request = LimitOrderRequest(symbol=EXECUTION, side="buy", qty=qty, limit_price=price,
                                    time_in_force="ioc", client_order_id=claim)
    else:
        if position is None or not float(position.qty) > 0:
            return "no long position"
        # An empty open-order response cannot disprove an ambiguous submission.
        # Require every previous sell to be terminal before selling any residual.
        if not window or window[0][2] != "BUY" or not window[0][3]:
            return "unverified quantity"
        since = datetime.fromisoformat(window[0][1])
        if since.utcoffset() is None or since > now:
            return "ownership mismatch"
        exits = [(c, oid) for c, _, side, oid in window if side == "SELL"]
        for prior, oid in exits:
            if not oid:
                return "unresolved exit"
            status = client.get_order_by_id(oid)
            if (status.client_order_id != prior or status.symbol != EXECUTION or
                    status.status not in ("filled", "canceled", "expired", "rejected")):
                return "unresolved exit"
        # Never sell an unrelated position. Check actual cumulative broker fills
        # rather than assuming that a submission filled.
        orders = client.get_orders(filter=GetOrdersRequest(
            status="closed", symbols=[EXECUTION], after=since-timedelta(seconds=1), limit=500))
        if len(orders) >= 500:
            return "incomplete history"
        if not {oid for _, oid in exits}.issubset({str(o.id) for o in orders if hasattr(o, "id")}):
            return "exit history pending"
        if len({str(o.id) for o in orders}) != len(orders):
            return "duplicate history"
        claims = {(c, side.lower(), oid) for c, _, side, oid in window}
        net = Decimal(0)
        for order in orders:
            filled = Decimal(str(order.filled_qty or 0))
            if not filled.is_finite() or filled < 0:
                return "invalid fill"
            if not filled:
                continue
            if (order.symbol != EXECUTION or order.status not in ("filled", "canceled", "expired")
                    or (order.client_order_id, order.side, str(order.id)) not in claims):
                return "ownership mismatch"
            net += filled if order.side == "buy" else -filled
        if net <= 0 or net != Decimal(str(position.qty)) or net != Decimal(str(position.qty_available)):
            return "unverified quantity"
        qty, price = float(net), float(position.current_price)
        claim = prefix + now.strftime("sell-%H%M")
        request = MarketOrderRequest(symbol=EXECUTION, side="sell", qty=qty, time_in_force="day",
                                     client_order_id=claim)
    broker = client.get_clock()
    at = clock()
    if (not broker.is_open or broker.next_close != close or not opened <= at < close
            or (buying and (not fresh(q["timestamp"], at, 5)
                            or at >= close - timedelta(minutes=30)))):
        return "session or quote changed"
    with db:
        db.execute("BEGIN IMMEDIATE")
        if ownership_window(db) != window:
            return "ownership history changed"
        if not db.execute("INSERT OR IGNORE INTO nvdl_routes VALUES (?,?,?,?,NULL)",
                          (claim, at.isoformat(), action, reason)).rowcount:
            return "already claimed"
    order = client.submit_order(order_data=request)
    row = dict(id=claim, ts=at.isoformat(), symbol=EXECUTION, side=action.lower(),
               qty=qty, price=price, notional=qty*price, reason=STRATEGY + " " + reason,
               alpaca_order_id=str(order.id))
    with db:
        db.execute("INSERT INTO orders VALUES(:id,:ts,:symbol,:side,:qty,:price,:notional,:reason,:alpaca_order_id)", row)
        db.execute("UPDATE nvdl_routes SET order_id=? WHERE claim=?", (str(order.id), claim))
    record(row)
    return "submitted"
