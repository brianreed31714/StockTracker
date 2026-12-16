"""Prospective paper ingestion candidate. No runtime call site or migration.

The trusted adapter must supply the original filled order before SDK coercion.
Store its timestamp verbatim alongside the existing six-column compatibility
row. A later observation must never be used to populate an older fill.
"""
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation


def instant_ns(raw):
    """UTC epoch nanoseconds, with no float or datetime fraction conversion."""
    match = isinstance(raw, str) and re.fullmatch(
        r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})"
        r"(?:\.([0-9]{1,9}))?(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", raw)
    if not match or match[3] == "-00:00":
        raise ValueError("Unknown or malformed broker time")
    seconds = datetime.fromisoformat(match[1] + match[3].replace("Z", "+00:00"))
    delta = seconds - datetime(1970, 1, 1, tzinfo=timezone.utc)
    ns = (delta.days * 86400 + delta.seconds) * 10**9 + int((match[2] or "").ljust(9, "0"))
    if not -(2**63) <= ns < 2**63:
        raise ValueError("Timestamp outside SQLite integer range")
    return ns


def _values(order):
    oid = order["id"]
    if (not isinstance(oid, str) or not oid.strip() or order["status"] != "filled"
            or order["asset_class"] != "us_equity" or order["side"] not in ("buy", "sell")
            or not isinstance(order["symbol"], str) or not order["symbol"].strip()):
        raise ValueError("Invalid filled order")
    try:
        nums = tuple(Decimal(str(order[k])) for k in ("filled_qty", "filled_avg_price"))
    except InvalidOperation as exc:
        raise ValueError("Invalid quantity or price") from exc
    if not all(n.is_finite() and n > 0 and Decimal(str(float(n))) == n for n in nums):
        raise ValueError("Inexact legacy numeric representation")
    return oid, order["symbol"], order["side"], *map(float, nums)


def compare(db, order):
    """Diagnostic only. Never grants authority to send or replace a fill."""
    oid, *financial = _values(order)
    stamp = instant_ns(order["filled_at"])
    row = db.execute("SELECT ts,symbol,side,qty,price FROM fills WHERE alpaca_order_id=?",
                     (oid,)).fetchone()
    if row is None:
        return "ABSENT"
    if list(row)[1:] != financial:
        raise ValueError("Conflicting fill fields")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                      "AND name='fill_wire_time'").fetchone():
        return "UNKNOWN_LEGACY"
    evidence = db.execute("SELECT raw_ts,utc_ns,legacy_ts FROM fill_wire_time WHERE oid=?",
                          (oid,)).fetchone()
    if evidence is None:
        return "UNKNOWN_LEGACY"
    raw, original, legacy = evidence
    if (instant_ns(raw) != original or legacy != row[0]
            or instant_ns(legacy) != original // 1000 * 1000):
        raise ValueError("Inconsistent stored timestamp evidence")
    return "EXACT" if original == stamp else "MISMATCH"


def ingest(db, order):
    """Caller owns the transaction including any inventory and P&L changes."""
    if not db.in_transaction:
        raise ValueError("Outer transaction required")
    oid, *financial = _values(order)
    raw = order["filled_at"]
    ns = instant_ns(raw)
    # Compatibility projection only. Never use this field for exact comparison.
    legacy = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
    db.execute("SAVEPOINT wire_insert")
    try:
        status = compare(db, order)
        if status == "ABSENT":
            db.execute("CREATE TABLE IF NOT EXISTS fill_wire_time (oid TEXT PRIMARY KEY NOT NULL "
                       "REFERENCES fills(alpaca_order_id), raw_ts TEXT NOT NULL, "
                       "utc_ns INTEGER NOT NULL, legacy_ts TEXT NOT NULL)")
            db.execute("INSERT INTO fills(alpaca_order_id,ts,symbol,side,qty,price) "
                       "VALUES(?,?,?,?,?,?)", (oid, legacy, *financial))
            db.execute("INSERT INTO fill_wire_time(oid,raw_ts,utc_ns,legacy_ts) "
                       "VALUES(?,?,?,?)", (oid, raw, ns, legacy))
            if compare(db, order) != "EXACT":
                raise ValueError("Capture failed")
            status = "INSERTED"
        elif status == "MISMATCH":
            raise ValueError("Conflicting wire timestamp")
    except BaseException:
        db.execute("ROLLBACK TO wire_insert")
        raise
    finally:
        db.execute("RELEASE wire_insert")
    return status


def ingest_response(db, expected_id, body):
    """Decode one trusted paper order detail response before SDK conversion.

    The caller must establish origin, successful transport and first-observation
    timing. A byte payload alone cannot attest to any of these.
    """
    def unique(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError("Duplicate broker field")
            obj[k] = v
        return obj

    def invalid(value):
        raise ValueError("Invalid JSON number")

    if type(body) is not bytes:
        raise ValueError("Expected original response bytes")
    order = json.loads(body.decode("utf-8"), object_pairs_hook=unique,
                       parse_float=Decimal, parse_constant=invalid)
    if not isinstance(order, dict) or order.get("id") != expected_id:
        raise ValueError("Unexpected broker order")
    try:
        return ingest(db, order)
    except KeyError as exc:
        raise ValueError("Missing order field") from exc
