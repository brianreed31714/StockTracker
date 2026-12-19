"""Offline, long-only STOCK-24 comparison. Never constructs bars from sampled prices."""
from datetime import timedelta
from hashlib import sha256
import json
from math import isfinite

from research.shadow_opportunity_audit import FIXED_STOP_PCT, FIXED_TAKE_PCT, ONE_WAY_COST_BPS

MINUTE = timedelta(minutes=1)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def positive(x):
    return type(x) in (int, float) and isfinite(x) and x > 0


def validate(bar, symbol, source, at):
    require((bar["symbol"], bar["source"], bar["start"]) == (symbol, source, at),
            "wrong instrument, source or minute")
    require(bar["complete"] is True and bar["received"] >= at + MINUTE,
            "missing or premature receipt")
    o, h, low, c = (bar[k] for k in ("open", "high", "low", "close"))
    require(all(positive(x) for x in (o, h, low, c)) and
            low <= min(o, c) <= max(o, c) <= h, "invalid OHLC")


def thresholds(history, symbol, source, decision, entry_at, opened):
    require(len(history) == 15 and entry_at - MINUTE <= decision < entry_at,
            "need preceding close and fourteen completed minutes")
    end = entry_at - MINUTE
    require(end - 15*MINUTE >= opened, "insufficient regular history")
    ranges = []
    for i, bar in enumerate(history):
        validate(bar, symbol, source, end - (15-i)*MINUTE)
        require(bar["received"] <= decision, "late history")
        if i:
            previous = history[i-1]["close"]
            ranges.append(max(bar["high"], previous) - min(bar["low"], previous))
    atr = sum(ranges)/14
    require(positive(atr), "unusable ATR")
    return atr


def path(bars, price, stop, target, bps):
    """Bar-open gap priority, otherwise adverse ordering when both levels trade."""
    high = low = price
    for i, bar in enumerate(bars):
        o, h, l = bar["open"], bar["high"], bar["low"]
        ambiguous = False
        if o <= stop:
            reason, fill = "stop_gap", o
        elif o >= target:
            reason, fill = "target_gap", target
        elif l <= stop:
            reason, fill = "stop", stop
            ambiguous = h >= target
        elif h >= target:
            reason, fill = "target", target
        elif i == 59:
            high, low = max(high,h), min(low,l)
            reason, fill = "horizon", bar["close"]
        else:
            high, low = max(high,h), min(low,l)
            continue
        # Do not use post-exit extremes in the trigger bar. These are bounds.
        high, low = max(high,fill), min(low,fill)
        gross = 100*(fill/price-1)
        cost = bps/10000
        return dict(reason=reason, ambiguous=ambiguous, fill=fill,
                    minutes_lower=i if reason!="horizon" else 60,
                    minutes_upper=i if reason.endswith("gap") else i+1,
                    mfe_lower_pct=100*(high/price-1), mae_observed_pct=100*(low/price-1),
                    gross_pct=gross, modeled_net_pct=100*(fill*(1-cost)/(price*(1+cost))-1))
    raise ValueError("unresolved exit")


def receipt_digest(bars):
    """Compare with an independently retained first-receipt manifest, never a re-fetch."""
    rows = []
    for bar in bars:
        require(bar.get("revision") == 0 and type(bar["revision"]) is int,
                "unknown or revised bar")
        require(isinstance(bar.get("receipt_id"),str) and bar["receipt_id"].strip(),
                "missing receipt")
        rows.append([bar["receipt_id"],bar["revision"],bar["symbol"],bar["source"],
                     bar["start"].isoformat(),bar["received"].isoformat(),bar["complete"],
                     bar["open"],bar["high"],bar["low"],bar["close"]])
    require(len({r[0] for r in rows}) == len(rows), "duplicate receipt")
    return sha256(json.dumps(rows,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def compare(*, episode, symbol, source, opened, closed, decision, entry_at,
            history, future, outcome_cutoff, pinned_digest, one_way_bps=ONE_WAY_COST_BPS):
    """Require a complete common 60-minute observation window and no imputation."""
    require(all(isinstance(s,str) and s.strip() for s in (episode,symbol,source)), "missing identity")
    require(all(t.utcoffset() is not None for t in (opened,closed,decision,entry_at,outcome_cutoff)),
            "naive session")
    require(entry_at.second == entry_at.microsecond == 0 and len(future)==60 and
            entry_at+60*MINUTE <= closed, "incomplete horizon")
    require(positive(one_way_bps) and ONE_WAY_COST_BPS <= one_way_bps < 10000, "invalid friction")
    atr = thresholds(history, symbol, source, decision, entry_at, opened)
    for i, bar in enumerate(future):
        validate(bar, symbol, source, entry_at+i*MINUTE)
        require(bar["received"] <= outcome_cutoff, "late outcome")
    require(receipt_digest([*history,*future]) == pinned_digest, "receipt manifest mismatch")
    entry = future[0]["open"]
    ratio = atr/entry
    require(entry > 2*atr, "invalid stop")
    fixed = path(future, entry, entry*(1-FIXED_STOP_PCT/100), entry*(1+FIXED_TAKE_PCT/100), one_way_bps)
    adaptive = path(future, entry, entry-2*atr, entry+3*atr, one_way_bps)
    return dict(episode=episode, symbol=symbol, source=source, entry_at=entry_at,
                entry=entry, atr=atr, bucket="low" if ratio<.0025 else "mid" if ratio<.005 else "high",
                fixed=fixed, adaptive=adaptive, one_way_bps=one_way_bps,
                outcome_cutoff=outcome_cutoff, receipt_sha256=pinned_digest,
                ambiguous=fixed["ambiguous"] or adaptive["ambiguous"])


def cohort(rows):
    """Reject mixed or overlapping samples. Only a sample-size check, never promotion."""
    seen, prior_end, key = set(), None, None
    for row in sorted(rows, key=lambda r:r["entry_at"]):
        group = (row["symbol"],row["bucket"],row["source"],row["one_way_bps"])
        require(group == (key or group) and row["episode"] not in seen, "mixed or repeated cohort")
        require(not row["ambiguous"] and (prior_end is None or row["entry_at"]>prior_end),
                "ambiguous or overlapping pair")
        seen.add(row["episode"])
        key, prior_end = group, row["entry_at"]+60*MINUTE
    return dict(pairs=len(seen), minimum_met=len(seen)>=12)
