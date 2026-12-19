"""Offline paired shadow check. No price search, episode inference or execution."""
from datetime import timedelta
from decimal import Decimal as D


def check(condition):
    if not condition:
        raise ValueError("unverified pair")


def paired(rows, horizon):
    """Two long entries share a dollar budget and the same episode-relative exit.

    Input must be a frozen, independently linked cohort. Missing outcomes and
    overlapping episodes are never replaced. Five bps per side is a sensitivity
    floor from shadow_opportunity_audit.py, not evidence of actual costs.
    """
    check(horizon in (5, 15, 30, 60))
    seen = set()
    last = None
    deltas = []
    cohort = None
    for row in rows:
        identity = row["episode_id"]
        check(identity and identity not in seen)
        seen.add(identity)
        group = row["symbol"], row["cohort"], row["method"], row["budget"]
        check(all(group) and row["budget"] > 0 and group == (cohort or group))
        cohort = group
        start = row["first"]
        end = start + timedelta(minutes=horizon)
        check(start.utcoffset() is not None and (last is None or start > last))
        check(row["opened"] <= start < row["second"] < end <= row["closed"])
        check(row["eligible"] is True and row["confirmation_count"] == 2)
        last = end
        def price(key, at):
            receipt = row[key]
            check(receipt["episode_id"] == identity and receipt["symbol"] == row["symbol"])
            check(receipt["observed"] <= receipt["received"] <= at == receipt["decision"])
            check(receipt["fresh"] is True and receipt["capacity"] >= row["budget"])
            px = D(receipt["price"])
            cost = D(receipt["one_way_bps"])
            check(px.is_finite() and px > 0 and cost.is_finite() and 0 <= cost < 10000)
            return px, max(D(5),cost) / 10000
        exit_price, exit_cost = price("exit",end)
        def outcome(key, at):
            entry, cost = price(key,at)
            return (exit_price*(1-exit_cost)/(entry*(1+cost))-1)*row["budget"]
        deltas.append(outcome("immediate",start)-outcome("confirmed",row["second"]))
    return len(deltas), sum(deltas, D(0)) / len(deltas) if len(deltas) >= 12 else None
