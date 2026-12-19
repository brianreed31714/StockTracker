"""Offline STOCK-28 check for complete paper sessions, never a historical backfill.

Use a dedicated scratch SQLite connection. Only the caller can establish broker
snapshot completeness and authenticate opening basis. No fee or ROI inference.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
import json
import sqlite3
from zoneinfo import ZoneInfo


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def amount(value, *, zero=False):
    require(isinstance(value, (str, Decimal)) or type(value) is int, "invalid decimal")
    x = Decimal(value)
    require(x.is_finite() and (x >= 0 if zero else x > 0), "invalid amount")
    return x


def identity(value):
    require(isinstance(value, str) and value and value == value.strip(), "missing identity")
    return value


def timestamp(value):
    dt = datetime.fromisoformat(identity(value))
    require(dt.utcoffset() is not None, "naive time")
    return dt.astimezone(timezone.utc)


def funnel_evidence(db, day, *, opened, closed, calendar_source):
    """Read the v1.10 schema in a caller-owned, read-only snapshot.

    IDs alone establish edges. A local pre-submit block can be labelled
    ORDER_REJECTED by the producer. Never count it as a broker rejection.
    """
    require(db.in_transaction and db.execute("PRAGMA query_only").fetchone()[0],
            "read-only snapshot required")
    require(datetime.fromisoformat(day).date().isoformat() == day, "invalid day")
    start, end = timestamp(opened), timestamp(closed)
    exchange = ZoneInfo("America/New_York")
    require(start < end and all(t.astimezone(exchange).date().isoformat() == day
                                for t in (start, end)), "invalid exchange session")
    identity(calendar_source)

    def records(table):
        # Exclude unrelated dates before parsing, without SQLite's UTC date
        # conversion. Include adjacent local dates for offset-bearing receipts.
        from datetime import timedelta
        bounds = [(start.date()-timedelta(days=1)).isoformat(),
                  (end.date()+timedelta(days=1)).isoformat()]
        cursor = db.execute(f"SELECT * FROM {table} WHERE substr(ts,1,10) BETWEEN ? AND ? "
                            "OR ts IS NULL OR julianday(ts) IS NULL", bounds)
        fields = [d[0] for d in cursor.description]
        return [dict(zip(fields, row)) for row in cursor
                if start <= timestamp(row[fields.index("ts")]) <= end]

    def index(rows, key):
        result = {identity(row[key]): row for row in rows}
        require(len(result) == len(rows), "duplicate " + key)
        return result

    decisions = index(records("decisions"), "id")
    events = index(records("decision_funnel"), "event_id")
    attempts = records("order_attempts")
    index(attempts, "attempt_id")
    links = index(attempts, "decision_event_id")
    orders = index(records("orders"), "alpaca_order_id")
    fills = index(records("fills"), "alpaca_order_id")
    realized = records("realized")
    require(decisions, "missing decision coverage")
    require(events and links.keys() <= events.keys(), "empty or orphaned funnel")
    counts, accepted = Counter(), set()
    for event_id, event in events.items():
        side, symbol = event["side"], identity(event["symbol"])
        raw, decision = event["raw_threshold_cross"], event["model_decision"]
        require(side in ("BUY","SELL") and raw in (0,1), "invalid observation")
        counts["raw_cross_observations"] += raw
        counts["decision_id_matches"] += int(event_id in decisions)
        if decision == "HOLD":
            require(raw and event_id not in links and event["final_disposition"] == "AWAITING_CONFIRMATION",
                    "invalid confirmation")
            counts["awaiting"] += 1
            continue
        require(decision == side and event_id in links, "missing terminal attempt")
        attempt = links[event_id]
        require((symbol, side, event["gate_reason"]) ==
                (attempt["symbol"], attempt["side"], attempt["gate_reason"]), "attempt mismatch")
        submitted, ok, oid = attempt["attempted"], attempt["accepted"], attempt["alpaca_order_id"]
        require(submitted in (0,1) and ok in (0,1) and ok <= submitted, "impossible attempt")
        if not ok:
            require(not oid, "unresolved broker identity")
            counts["submission_unconfirmed" if submitted else "pre_submit_block"] += 1
            continue
        require(oid in orders and oid not in accepted and event["final_disposition"] == "ORDER_SUBMITTED",
                "unlinked accepted order")
        accepted.add(oid)
        for row in [orders[oid]] + ([fills[oid]] if oid in fills else []):
            require((row["symbol"], row["side"].upper()) == (symbol, side), "order mismatch")
        counts[side.lower()+"_accepted"] += 1
    require(accepted == set(orders) and fills.keys() <= accepted, "unexplained order or fill")
    return dict(day=day, timezone=exchange.key, calendar_source=calendar_source,
                opened_utc=start.isoformat(), closed_utc=end.isoformat(),
                completeness="UNVERIFIED_OBSERVED_ROWS_ONLY",
                decisions=len(decisions), events=len(events), attempts=len(links),
                filled_orders=len(fills), realized_rows=len(realized), **counts,
                unique_episodes=None, attribution="BLOCKED",
                gaps=["episode identity", "decision to funnel provenance", "method identity",
                      "realized to execution identity", "dashboard decision linkage"])


def quantity_chain(parts):
    """Cumulative quantities can establish additivity, never causal timestamps."""
    ordered = sorted(parts, key=lambda x: x[1])
    qty = value = Decimal(0)
    for i, (_, cumulative, size, price, row) in enumerate(ordered):
        require(row["type"] == ("fill" if i == len(ordered)-1 else "partial_fill"),
                "invalid fill sequence")
        qty += size
        value += size * price
        require(cumulative == qty, "execution gap")
    return ordered, qty, value


def quantity_diagnostic(executions, orders):
    """Read-only order totals only. No inventory, realized result or ledger rows."""
    groups, result, seen = defaultdict(list), {}, set()
    for row in executions:
        eid = identity(row["id"])
        require(eid not in seen and row["activity_type"] == "FILL", "invalid execution")
        seen.add(eid)
        groups[identity(row["order_id"])].append(
            (timestamp(row["transaction_time"]), amount(row["cum_qty"]),
             amount(row["qty"]), amount(row["price"]), row))
    for order in orders:
        oid = identity(order["id"])
        require(oid in groups and oid not in result and order["status"] == "filled",
                "order mismatch")
        parts, qty, value = quantity_chain(groups[oid])
        require(all((p[-1]["symbol"], p[-1]["side"]) == (order["symbol"], order["side"])
                    for p in parts), "identity mismatch")
        require(qty == amount(order["filled_qty"]), "quantity mismatch")
        require(abs(value/qty - amount(order["filled_avg_price"])) <= Decimal("0.0000005"),
                "price mismatch")
        times = [p[0] for p in parts]
        result[oid] = dict(qty=qty, notional=value, first=min(times), last=max(times),
                           inverted=times != sorted(times), tied=len(times) != len(set(times)))
    require(groups and set(groups) == set(result), "incomplete orders")
    return result


def reconcile(db, *, opened, closed, executions, orders, opening, closing):
    """Validate execution-level quantities against complete terminal orders.

    opening maps symbol to (quantity, total weighted-average cost). closing maps
    symbol to quantity. Flat symbols must be explicit in both snapshots.
    """
    require(not db.in_transaction, "requires a dedicated idle connection")
    start, end = timestamp(opened), timestamp(closed)
    require(start < end and start.date() == end.date(), "invalid session")
    day = start.date().isoformat()
    db.execute("CREATE TABLE IF NOT EXISTS audit_sessions(day TEXT PRIMARY KEY, evidence TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS audit_executions(id TEXT PRIMARY KEY, day TEXT, payload TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS audit_rollups(oid TEXT PRIMARY KEY, day TEXT, payload TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS audit_quarantine(day TEXT, reason TEXT, UNIQUE(day,reason))")
    try:
        with db, localcontext() as ctx:
            ctx.prec = 50
            db.execute("BEGIN IMMEDIATE")
            require(not db.execute("SELECT 1 FROM audit_quarantine WHERE day=?", (day,)).fetchone(),
                    "session quarantined")
            seen, groups, terminal = {}, defaultdict(list), {}
            for row in executions:
                eid = identity(row["id"])
                payload = json.dumps(row, sort_keys=True, allow_nan=False)
                if eid in seen:
                    require(seen[eid] == payload, "conflicting execution")
                    continue
                seen[eid] = payload
                at = timestamp(row["transaction_time"])
                require(start <= at <= end and row["activity_type"] == "FILL", "invalid activity")
                groups[identity(row["order_id"])].append(
                    (at, amount(row["cum_qty"]), amount(row["qty"]), amount(row["price"]), row))
            for order in orders:
                oid = identity(order["id"])
                require(oid not in terminal, "duplicate order")
                terminal[oid] = order
            require(set(groups) == set(terminal) and groups, "incomplete filled orders")
            require(set(opening) == set(closing), "position scope mismatch")
            book = {}
            for symbol, (qty, basis) in opening.items():
                qty, basis = amount(qty, zero=True), amount(basis, zero=True)
                require((qty == 0) == (basis == 0), "unverified opening basis")
                book[identity(symbol)] = (qty, basis)
            result, last = [], {}
            for oid in sorted(groups, key=lambda key: (min(x[0] for x in groups[key]), key)):
                order = terminal[oid]
                symbol, side = identity(order["symbol"]), order["side"]
                require(symbol in book and side in ("buy", "sell"), "unknown position")
                require(order["status"] == "filled", "nonfinal order")
                parts, qty, value = quantity_chain(groups[oid])
                require(all(a[0] < b[0] for a,b in zip(parts, parts[1:])),
                        "ambiguous execution chronology")
                require(symbol not in last or parts[0][0] > last[symbol], "ambiguous ordering")
                last[symbol] = parts[-1][0]
                for _, _, _, _, row in parts:
                    require((symbol, side) == (row["symbol"], row["side"]), "identity mismatch")
                require(qty == amount(order["filled_qty"]), "quantity mismatch")
                average = value / qty
                # Same half-microdollar tolerance as the dated order-level check.
                require(abs(average - amount(order["filled_avg_price"])) <= Decimal("0.0000005"),
                        "price mismatch")
                held, cost = book[symbol]
                gross = None
                if side == "buy":
                    book[symbol] = (held + qty, cost + value)
                else:
                    require(held >= qty, "oversell")
                    removed = cost if held == qty else cost * qty / held
                    gross = str(value - removed)
                    book[symbol] = (held - qty, cost - removed)
                result.append(dict(alpaca_order_id=oid, symbol=symbol, side=side,
                                   ts=last[symbol].isoformat(), qty=str(qty), price=str(average),
                                   gross_realized=gross, execution_ids=[x[-1]["id"] for x in parts]))
            for symbol, (qty, _) in book.items():
                require(qty == amount(closing[symbol], zero=True), "closing quantity mismatch")
            evidence = json.dumps([opened, closed, opening, closing, terminal, seen],
                                  sort_keys=True, default=str, allow_nan=False)
            prior = db.execute("SELECT evidence FROM audit_sessions WHERE day=?", (day,)).fetchone()
            if prior:
                require(prior[0] == evidence, "changed session evidence")
            else:
                db.execute("INSERT INTO audit_sessions VALUES (?,?)", (day, evidence))
                db.executemany("INSERT INTO audit_executions VALUES (?,?,?)",
                               ((eid, day, payload) for eid, payload in seen.items()))
                db.executemany("INSERT INTO audit_rollups VALUES (?,?,?)",
                               ((r["alpaca_order_id"], day, json.dumps(r)) for r in result))
            return result
    except (ValueError, TypeError, KeyError, InvalidOperation, sqlite3.IntegrityError) as exc:
        with db:
            db.execute("INSERT OR IGNORE INTO audit_quarantine VALUES (?,?)",
                       (day, str(exc) if isinstance(exc, ValueError) else type(exc).__name__))
        raise
