"""Offline StockTracker shadow replay. No broker, order or delivery interfaces."""
from dataclasses import dataclass
from datetime import timedelta
from math import isfinite
from statistics import mean, median
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
STEP = timedelta(minutes=30)
NAMES = ("baseline", "01", "02", "03", "04-single", "04", "05")


@dataclass(frozen=True)
class Config:
    version: str = "intraday-v1"
    max_spread: float = .02
    slippage: float = .01
    participation: float = .01
    min_turnover: float = 25000
    max_dollars: float = 25
    relative_volume: float = 1.5
    momentum: float = .03
    trail: float = .03
    targets: tuple = (.03, .05, .10)
    weights: tuple = (.4, .3, .3)
    training: int = 20

    def __post_init__(self):
        if not (self.targets and len(self.targets) == len(self.weights)
                and tuple(sorted(self.targets)) == self.targets
                and all(isfinite(v) and v > 0 for v in (
                    *self.weights, *self.targets, self.max_spread, self.min_turnover,
                    self.max_dollars, self.relative_volume, self.momentum, self.trail))
                and abs(sum(self.weights)-1) < 1e-9 and self.training > 0
                and 0 < self.participation <= 1 and 0 <= self.slippage < 1):
            raise ValueError("invalid research assumptions")


def slots(start, end):
    if any(t.utcoffset() is None for t in (start, end)):
        raise ValueError("timezone required")
    a, b = (t.astimezone(NY) for t in (start, end))
    if (a.date() != b.date() or a.weekday() >= 5 or a.strftime("%H:%M:%S") != "09:30:00"
            or (b.hour,b.minute) > (16,0) or b <= a or (b-a) % STEP or a.microsecond):
        raise ValueError("expected one verified regular broker session")
    return [start + STEP*i for i in range(1, (end-start)//STEP+1)]


def usable(row, t, cfg):
    # A completed bar and a separately timestamped, executable-side reference.
    if row is None:
        return False
    try:
        o, h, l, c, v, bid, ask = [row[k] for k in
                                    ("open", "high", "low", "close", "volume", "bid", "ask")]
        return (row["ticker"] == "ZPTA" and row["verified"] is True
                and row["end"] == t and row["start"] == t-STEP
                and t-timedelta(seconds=60) <= row["quote_time"] <= t
                and t <= row["received"] <= t+timedelta(seconds=60)
                and all(type(x) in (int, float) and isfinite(x) and x > 0
                        for x in (o, h, l, c, v, bid, ask))
                and l <= min(o,c) <= max(o,c) <= h and bid <= ask
                and ask/bid-1 <= cfg.max_spread and c*v >= cfg.min_turnover)
    except (TypeError, KeyError, OverflowError):
        return False


def interval_features(sample):
    return {"direction": mean(r["close"]/r["open"]-1 for r in sample),
            "volume": median(r["volume"] for r in sample),
            "range": median((r["high"]-r["low"])/r["open"] for r in sample)}


def replay(calendar, bars, cfg=Config()):
    """Chronological broker sessions, keyed by aware completed-bar end.
    Signals queue for the next observation. Price extremes never fill a trade.
    """
    history, output, last = {}, [], None
    for start, end in calendar:
        times = slots(start, end)
        if last and start.astimezone(NY).date() <= last:
            raise ValueError("unordered or repeated broker date")
        last = start.astimezone(NY).date()
        rows = [bars.get(t) if usable(bars.get(t), t, cfg) else None for t in times]
        trained = {i: interval_features(sample)
                   for i, sample in history.items() if len(sample) >= cfg.training}
        for name in NAMES:
            entry = pending = None
            gross = net = peak = size = left = next_target = 0
            stop = None
            event = dict(version=cfg.version, session=str(last), variant=name,
                         valid=sum(bool(r) for r in rows), expected=len(rows),
                         status="insufficient" if not all(rows) else "no signal",
                         gross=None, net=None, exposure_minutes=None,
                         assumptions="quote proxy; depth and queue unknown")
            output.append(event)
            if name == "05" and not trained:
                event["status"] = "training"
                continue
            for i, r in enumerate(rows):
                if not r:
                    if entry or pending:
                        event["status"] = "unresolved gap"
                        break
                    continue
                cap = int(r["volume"]*cfg.participation)
                if entry is not None:
                    # Only previous decisions may exit now, except scheduled final liquidation.
                    if i == len(rows)-1:
                        pending = left
                    if pending:
                        q = min(cap, pending, left)
                        gross += q*(r["bid"]-entry["ask"])
                        net += q*(r["bid"]*(1-cfg.slippage)-entry["ask"]*(1+cfg.slippage))
                        left -= q
                        pending -= q
                        event["remaining"] = left
                        if not left:
                            base = size*entry["ask"]
                            event.update(status="closed", gross=gross/base, net=net/base,
                                         exit=times[i].isoformat(), exposure_minutes=30*(i-entered))
                            break
                    peak = max(peak, r["close"])
                    if r["close"] <= max(stop, peak*(1-cfg.trail) if name=="02" else 0):
                        pending = left
                    elif name in ("04", "04-single") and not pending:
                        while next_target < len(cfg.targets) and r["close"] >= entry["ask"]*(1+cfg.targets[next_target]):
                            next_target += 1
                            due = round(size*sum(cfg.weights[:next_target])) if name=="04" else size
                            pending = max(0, due-(size-left))
                    continue
                if pending:
                    requested = int(cfg.max_dollars/(r["ask"]*(1+cfg.slippage)))
                    size = left = min(requested, cap)
                    if not size:
                        event["status"] = "no capacity"
                        break
                    entry, entered, peak, pending = r, i, r["ask"], None
                    stop = max(stop, peak*(1-cfg.trail))
                    event.update(entry=times[i].isoformat(), shares=size, partial=size<requested,
                                 status="unresolved exit", remaining=left)
                    continue
                if i < 1 or i >= len(rows)-2 or not all(rows[:i]):
                    continue
                prev = rows[i-1]
                active = r["volume"] >= cfg.relative_volume*median(x["volume"] for x in rows[:i])
                breakout = active and r["close"] > rows[0]["high"]
                support = min(x["low"] for x in rows[:i])
                if name == "baseline":
                    signal = r["close"] > rows[0]["high"]
                elif name == "02":
                    signal = active and r["close"]/prev["close"]-1 >= cfg.momentum
                elif name == "03":
                    signal = r["low"] <= support and r["close"] > max(support, prev["close"])
                elif name == "05":
                    signal = breakout and trained.get(i+2, {}).get("direction", 0) > 0
                    if i+2 in trained:
                        event["filter"] = trained[i+2]
                        signal = signal and trained[i+2]["range"] > 2*cfg.slippage and r["volume"] >= trained[i+2]["volume"]
                else:
                    signal = breakout
                if signal:
                    event["signal"] = times[i].isoformat()
                    pending, stop = True, support if name=="03" else 0
        for i, row in enumerate(rows):
            if row:
                history.setdefault(i, []).append(row)
    return output


def summarize(events):
    result = {}
    for name in NAMES:
        rows = [r for r in events if r["variant"] == name]
        done = [r for r in rows if r["status"]=="closed"]
        gross = equity = high = 1
        dd = 0
        for r in done:
            gross *= 1+r["gross"]
            equity *= 1+r["net"]
            high = max(high,equity)
            dd = min(dd,equity/high-1)
        result[name] = dict(sessions=len(rows), valid=sum(r["valid"] for r in rows),
                            expected=sum(r["expected"] for r in rows), trades=len(done),
                            unresolved=sum(r["status"].startswith("unresolved") for r in rows),
                            gross=gross-1 if done else None, net=equity-1 if done else None,
                            drawdown=dd if done else None,
                            win_rate=mean(r["net"]>0 for r in done) if done else None,
                            expectancy=mean(r["net"] for r in done) if done else None,
                            exposure_minutes=sum(r["exposure_minutes"] for r in done),
                            small_sample=len(done)<30)
    return result


def stock_eod(day, events, capture=None, rebound=None, overlay=None):
    """Return only allowlisted fields. Never send, lock, or estimate missing data."""
    key = str(day)
    rows = [r for r in events if r["session"] == key]
    if len({r["variant"] for r in rows}) != len(rows):
        raise ValueError("duplicate shadow attribution")
    if any(r["variant"] not in NAMES for r in rows):
        raise ValueError("unknown research variant")
    report = {"session": key, "scope": "StockTracker ZPTA shadow only",
              "existing_sleeve": "separate control, excluded",
              "capture": None, "intraday": summarize(rows), "06": None}
    if capture is not None:
        evidence = capture(day)
        report["capture"] = {k:evidence.get(k) for k in
                             ("expected", "valid", "gaps", "missed", "artifact", "error")}
    if rebound and rebound.get("date")==key and rebound.get("research_only") is True:
        report["06"] = {v:v in rebound["variants"] for v in
                        ("A","B","C","D","E20","E30","reference")}
    report["07_08"] = None
    if overlay:
        data = overlay(day)
        if data.get("symbol") != "ZPTA" or data.get("paper_only") is not True:
            raise ValueError("invalid overlay scope")
        report["07_08"] = {k:data.get(k) for k in (
            "expected_slots", "logged_slots", "ready_slots", "neutral_slots",
            "price_signals", "combined_4h_confirmations", "calls",
            "incremental_net_return", "drawdown")}
    return report
