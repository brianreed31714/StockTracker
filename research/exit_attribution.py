"""Aggregate paper closes locally. Never infer the exit rule from P&L alone."""
from collections import Counter, defaultdict
from math import isfinite


def summarize_exits(realized, fills, orders):
    # The realized table has no order ID. Only accept unique symbol/time matches
    # to sell fills, then require a unique sell order with that exact broker ID.
    def key(r):
        return r.get("symbol"), r.get("ts")

    counts = Counter(map(key, realized))
    sales, requests = defaultdict(list), defaultdict(list)
    for fill in fills:
        if fill.get("side") == "sell":
            sales[key(fill)].append(fill)
    for order in orders:
        if order.get("alpaca_order_id"):
            requests[order["alpaca_order_id"]].append(order)

    def reason(row):
        k = key(row)
        if not all(k) or counts[k] != 1 or len(sales[k]) != 1:
            return "UNMATCHED"
        matches = requests[sales[k][0].get("alpaca_order_id")]
        if len(matches) != 1 or matches[0].get("symbol") != k[0] or matches[0].get("side") != "sell":
            return "UNMATCHED"
        text = str(matches[0].get("reason") or "").lower()
        for prefix in ("hard stop", "trailing stop", "take profit", "score "):
            if text.startswith(prefix):
                return prefix.strip().replace(" ", "_").upper()
        return "OTHER"

    grouped = defaultdict(list)
    for row in realized:
        value = float(row["pnl"])
        if not isfinite(value):
            raise ValueError("Invalid realized P&L")
        grouped[reason(row)].append(value)
    return {
        rule: {"closes": len(values), "wins": sum(v > 0 for v in values),
               "realized_usd": round(sum(values), 2), "worst_usd": round(min(values), 2),
               "usd_per_close": round(sum(values) / len(values), 2)}
        for rule, values in sorted(grouped.items())
    }
