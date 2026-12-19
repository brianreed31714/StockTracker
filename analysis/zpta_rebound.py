"""ZPTA-06. Offline daily print study only. No execution or network access."""
import argparse
import csv
import hashlib
import io
import json
import math
import random
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from statistics import fmean, median
from zoneinfo import ZoneInfo

WINDOWS = (5, 10, 20, 30)
BANDS = (0, 2, 5, 10)
COSTS = (.5, 1, 2, 3)
PRIMARY = {"A": (20, 2, 1), "B": (20, 5, 1), "C": (30, 5, 1),
           "D": (5, 10, 1), "E20": (20, 5, 3), "E30": (30, 5, 3),
           "reference": (20, 5, 1)}


def load(raw):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if reader.fieldnames != "date open high low close adjusted_close volume".split():
        raise ValueError("Unexpected input schema")
    bars = []
    for row in reader:
        day = date.fromisoformat(row["date"])
        if (None in row or day.isoformat() != row["date"] or day.weekday() >= 5
                or (bars and row["date"] <= bars[-1]["date"])):
            raise ValueError("Expected unique ascending weekday sessions")
        b = {k: Decimal(row[k]) for k in reader.fieldnames[1:]}
        if (not all(v.is_finite() and v > 0 for v in b.values())
                or not b["low"] <= b["close"] <= b["high"]
                or not b["low"] <= b["open"] <= b["high"]
                or b["volume"] != int(b["volume"]) or b["adjusted_close"] != b["close"]):
            raise ValueError("Invalid bar or unresolved adjustment")
        bars.append(dict(b, date=row["date"]))
    if len(bars) < 32:
        raise ValueError("Insufficient history")
    return bars


def signals(bars, window, band):
    """One row per eligible completed day. No outcome access here."""
    streak = 0
    for i in range(window, len(bars)):
        b = bars[i]
        floor = min(x["low"] for x in bars[i-window:i])
        streak = streak + 1 if b["low"] * 100 <= floor * (100 + band) else 0
        span = b["high"] - b["low"]
        loc = float((b["close"] - b["low"]) / span) if span else None
        state = ("proximity" if b["low"] > floor else "touch" if b["low"] == floor
                 else "reclaim" if b["close"] >= floor else "breakdown")
        yield dict(i=i, date=b["date"], window=window, band=band, streak=streak,
                   location=loc, state=state if streak else "outside",
                   volume_ok=b["volume"] >= median(x["volume"] for x in bars[i-5:i]))


def score(bars, s):
    i = s["i"]
    nxt = bars[i + 1]
    prior = bars[i]["close"]
    oc = float((nxt["close"] / nxt["open"] - 1) * 100)
    return dict(s, outcome=nxt["date"], cc=float((nxt["close"] / prior - 1) * 100),
                gap=float((nxt["open"] / prior - 1) * 100), oc=oc,
                low_vs_open=float((nxt["low"] / nxt["open"] - 1) * 100),
                net_pp={str(c): oc-c for c in COSTS}, spread="unknown", fill="unknown")


def stats(rows):
    if not rows:
        return {"n": 0}
    result = {"n": len(rows)}
    for k in ("cc", "oc", "gap"):
        values = sorted(r[k] for r in rows)
        result[k] = dict(mean=fmean(values), positive=sum(v > 0 for v in values)/len(values),
                         median=median(values), best=max(values), worst=min(values),
                         minus_best=fmean(values[:-1]) if len(values)>1 else None,
                         minus_two=fmean(values[:-2]) if len(values)>2 else None)
    result["net_oc"] = {str(c): result["oc"]["mean"] - c for c in COSTS}
    return result


def intervals(rows, k, block, draws=50000):
    """Circular event-block resampling, retaining consecutive observations."""
    if len(rows) < block * 2:
        return None
    rng = random.Random(20261215)
    values = [r[k] for r in rows]
    n = len(values)
    means = []
    for _ in range(draws):
        sample = []
        while len(sample) < n:
            start = rng.randrange(n)
            sample.extend(values[(start+j) % n] for j in range(block))
        means.append(sum(sample[:n])/n)
    means.sort()
    return [means[int(p*draws)] for p in (.05,.5,.95)]


def sign_p(rows):
    """One-sided positive net median screen. Zero net counts as a failure."""
    n = len(rows)
    wins = sum(r["oc"] > 2 for r in rows)
    return sum(math.comb(n, k) for k in range(wins, n+1))/2**n


def selected(s, name):
    w, b, n = PRIMARY[name]
    return ((s["window"], s["band"], s["streak"]) == (w, b, n)
            and (name != "B" or (s["location"] is not None and s["location"] >= .75)))


def report(bars):
    groups, grid, tests, baseline, overlap = {}, {}, {}, {}, {}
    split = int(len(bars)*.7)
    for w in WINDOWS:
        for b in BANDS:
            rows = [score(bars, s) for s in signals(bars, w, b) if s["i"]+1 < len(bars)]
            baseline[str(w)] = stats(rows)
            groups[w,b] = [r for r in rows if r["streak"]]
            for n in range(1, 5):
                events = [r for r in groups[w,b] if min(4, r["streak"]) == n]
                key = f"{w}/{b}/{n if n<4 else '4+'}"
                grid[key] = stats(events)
                tests[key] = sign_p(events)
                if n == 1:
                    for loc in (.5, .75, .9):
                        subset = [r for r in events if r["location"] is not None and r["location"] >= loc]
                        subkey = f"{key}/location>={loc}"
                        grid[subkey] = stats(subset)
                        tests[subkey] = sign_p(subset)
    for b in BANDS:
        a, c = [{r["date"]:r for r in groups[w,b] if r["streak"]==1 and r["i"]>=30}
                for w in (20,30)]
        overlap[b] = {k:stats([(a|c)[d] for d in sorted(days)]) for k,days in
                      (("20_only",a.keys()-c.keys()),("30_only",c.keys()-a.keys()),
                       ("both",a.keys()&c.keys()),("union",a.keys()|c.keys()))}
    variants, unique = {}, {}
    for name,(w,b,_) in PRIMARY.items():
        rows = [r for r in groups[w,b] if selected(r,name)]
        for r in rows:
            unique.setdefault(r["date"], []).append(name)
        controls = [r for r in groups[w,b] if r["streak"]==1 and not selected(r,name)]
        variants[name] = dict(
            events=rows, total=stats(rows), early=stats([r for r in rows if r["i"]+1 < split]),
            late=stats([r for r in rows if r["i"] >= split]),
            by_state={k:stats([r for r in rows if r["state"]==k])
                      for k in ("proximity","touch","breakdown","reclaim")},
            leave_one_out={r["date"]:stats(rows[:i]+rows[i+1:]) for i,r in enumerate(rows)})
        # Nearest earlier non-event with the same weekday. Control outcome
        # must already be known before this signal date. No reuse per rule.
        candidates = [s for s in signals(bars,w,b) if not s["streak"]]
        matches = {}
        for event in rows:
            for control in reversed(candidates):
                if (control["i"]+1 < event["i"] and date.fromisoformat(control["date"]).weekday()
                        == date.fromisoformat(event["date"]).weekday()):
                    matches[event["date"]] = score(bars, control)
                    candidates.remove(control)
                    break
        variants[name]["weekday_matches"] = matches
        variants[name]["matched_controls"] = stats(list(matches.values()))
        variants[name]["matched_events"] = stats([r for r in rows if r["date"] in matches])
        if name == "B":
            variants[name]["rejected_first_touches"] = stats(controls)
        if name == "D":
            for key, fn in (("volume",lambda r:r["volume_ok"]),
                            ("rejection",lambda r:(r["location"] or 0)>=.5),
                            ("gap_diagnostic_only",lambda r:abs(r["gap"])<=5)):
                variants[name][key] = dict(accepted=stats([r for r in rows if fn(r)]),
                                           rejected=[r["date"] for r in rows if not fn(r)])
    ref = variants["reference"]["events"]
    return dict(variants=variants, grid=grid, unconditional=baseline, overlap=overlap,
                first_late_date=bars[split]["date"], unique_signal_dates=unique,
                bootstrap={f"{k}_block_{block}":intervals(ref,k,block)
                           for k in ("cc","oc") for block in (1,3)},
                bonferroni_net_sign_p={k:min(1, p*len(tests)) for k,p in tests.items()},
                promotion_allowed=False, source_verified=False, fills_verified=False)


def _record(bars, digest, now):
    local = now.astimezone(ZoneInfo("America/New_York"))
    day = bars[-1]["date"]
    if (now.utcoffset() is None or day != local.date().isoformat() or local.time() < time(17)):
        raise ValueError("Need same-day completed input after 17:00 Eastern")
    hits = [name for name,(w,b,_) in PRIMARY.items()
            if selected(list(signals(bars,w,b))[-1], name)]
    return dict(date=day, logged_at=local.isoformat(), input_sha256=digest, variants=hits,
                  research_only=True, outcome=None, promotion_allowed=False, version="ZPTA-06-v1")


def freeze(bars, digest, directory, now):
    record = _record(bars, digest, now)
    day = record["date"]
    with (directory / f"zpta-06-{day}.json").open("x", encoding="utf-8") as f:
        json.dump(record, f, indent=2)


def read_freeze(raw, directory):
    """Validate only complete writer output against the original daily input.

    Missing files raise FileNotFoundError. Partial or inconsistent files raise
    ValueError. Never repair or replace the original, or infer a negative flag.
    """
    bars = load(raw)
    day = bars[-1]["date"]
    text = (directory / f"zpta-06-{day}.json").read_text(encoding="utf-8")
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("logged_at"), str):
        raise ValueError("missing snapshot timestamp")
    logged = datetime.fromisoformat(data["logged_at"])
    expected = _record(bars, hashlib.sha256(raw).hexdigest(), logged)
    if text != json.dumps(expected, indent=2):
        raise ValueError("incomplete or inconsistent snapshot")
    return expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--freeze-directory", type=Path)
    args = parser.parse_args()
    raw = args.csv.read_bytes()
    bars = load(raw)
    digest = hashlib.sha256(raw).hexdigest()
    if args.freeze_directory:
        freeze(bars, digest, args.freeze_directory, datetime.now().astimezone())
    else:
        print(json.dumps(dict(report(bars), sha256=digest, sessions=len(bars)), indent=2))
