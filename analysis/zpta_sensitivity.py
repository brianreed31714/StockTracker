"""Descriptive ZPTA-06 sensitivities. No trade simulation or candidate selection."""
from datetime import date, timedelta
from statistics import fmean

from analysis.zpta_rebound import BANDS, WINDOWS, load, score, stats


def support(bars, i, window):
    if window == "month":
        day = date.fromisoformat(bars[i]["date"])
        first = day.replace(day=1)
        previous = (first - timedelta(days=1)).replace(day=1).isoformat()
        # Require data before the whole previous calendar month.
        if bars[0]["date"] >= previous:
            return None
        prior = [x for x in bars[:i] if previous <= x["date"] < first.isoformat()]
    else:
        if i < window:
            return None
        prior = bars[i-window:i]
    return min((x["low"] for x in prior), default=None)


def observations(bars, window, band, field):
    if field not in ("low", "close") or window not in (*WINDOWS, "month") or band not in BANDS:
        raise ValueError("unknown comparison")
    streak = 0
    for i, bar in enumerate(bars):
        floor = support(bars, i, window)
        if floor is None:
            streak = 0
            continue
        value = bar[field]
        near = value * 100 <= floor * (100+band)
        streak = streak + 1 if near else 0
        yield dict(i=i, date=bar["date"], streak=streak,
                   state="outside" if not near else "below" if value < floor else "at_or_above")


def describe(events):
    if not events:
        return {"n": 0}
    return dict(stats(events),
                mean_high_from_open=fmean(e["high_from_open"] for e in events),
                mean_low_from_open=fmean(e["low_vs_open"] for e in events),
                high_hit_fraction={str(p): fmean(e["hits"][str(p)] for e in events)
                                   for p in (3, 5, 10)})


def study(bars, window, band, field):
    rows = []
    for event in observations(bars, window, band, field):
        i = event["i"]
        if i+1 == len(bars):
            continue
        nxt = bars[i+1]
        rows.append(dict(score(bars, event),
                         high_from_open=float((nxt["high"]/nxt["open"]-1)*100),
                         hits={str(p): nxt["high"]*100 >= nxt["open"]*(100+p)
                               for p in (3,5,10)}))
    groups = {"eligible":rows, "all":[r for r in rows if r["streak"]]}
    for key in ("below","at_or_above"):
        groups[key] = [r for r in rows if r["state"] == key]
    for n in (1,2,3):
        groups[str(n)] = [r for r in rows if r["streak"] == n]
    for n in (3,4):
        groups[f"{n}+"] = [r for r in rows if r["streak"] >= n]
    return {k:describe(v) for k,v in groups.items()}


def report(bars):
    return {f"{w}/{b}/{field}":study(bars,w,b,field)
            for w in (*WINDOWS,"month") for b in BANDS for field in ("low","close")}


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    args = parser.parse_args()
    print(json.dumps(report(load(args.csv.read_bytes())), indent=2))
