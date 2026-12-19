"""Aggregate only dated local sleeve evidence. No provider or delivery calls."""
from collections import Counter
import json


def summarize(db, start, end):
    def select(sql):
        return list(db.execute(sql, (start, end)))

    decisions = select("SELECT action,inputs,reason FROM nvdl_decisions WHERE slot>=? AND slot<?")
    counts, gaps = Counter(), Counter()
    for action, inputs, reason in decisions:
        counts[action or "incomplete"] += 1
        gaps.update((json.loads(inputs or "{}").get("gaps") or {}).keys())
        if not inputs or reason == "assessment unavailable":
            gaps["assessment" if inputs else "inputs"] += 1
    marks = select("SELECT ts,qty,unrealized FROM nvdl_marks WHERE ts>=? AND ts<? ORDER BY ts")
    if not marks:
        return {"status": "no dated marks", "decisions": dict(counts), "gaps": dict(gaps)}
    ts, qty, unrealized = marks[-1]
    fills = select("""SELECT alpaca_order_id,side,qty,price,ts FROM fills
                     WHERE symbol='NVDL' AND ts>=? AND ts<? ORDER BY ts""")
    routed = set()
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='nvdl_routes'").fetchone():
        routed = {r[0] for r in select("SELECT order_id FROM nvdl_routes WHERE ts>=? AND ts<?")}
    net = 0
    buys = sells = 0
    cost = gross = 0.0
    for order, side, size, price, filled in fills:
        if order not in routed or side not in ("buy", "sell") or size <= 0 or price <= 0:
            return {"status": "unverified fill ownership"}
        if side == "buy":
            buys += 1
            net += size
            cost += size * price
        else:
            if size > net:
                return {"status": "opening basis unavailable"}
            sells += 1
            gross += size * (price - cost/net)
            cost -= size * (cost/net)
            net -= size
    matched = (net == qty and unrealized is not None and (not fills or fills[-1][-1] <= ts)
               and routed == {r[0] for r in fills})
    return dict(status="observed" if matched and decisions else "incomplete",
                decisions=dict(counts), gaps=dict(gaps), mark=ts, buys=buys, sells=sells,
                gross_realized=round(gross, 4) if matched else None,
                unrealized=unrealized if matched else None)


def lines(summary):
    def money(value):
        return "N/A" if value is None else f"${value:+.2f}"
    result = ["", "### NVDL News + Quant (NVDA signal, paper)",
              f"- Evidence: {summary['status']}"]
    if "decisions" in summary:
        result += [f"- Decisions: {summary['decisions']}. Input gaps: {summary['gaps']}."]
    if "mark" in summary:
        result += [f"- Filled orders B/S: {summary['buys']}/{summary['sells']}. "
                   f"Gross realized {money(summary['gross_realized'])}, "
                   f"unrealized {money(summary['unrealized'])} at {summary['mark']}.",
                   "- Net return and drawdown unavailable pending attributable costs and marks."]
    return result
