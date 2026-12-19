"""Offline equal-capital comparison. Inputs are precommitted method decisions only.

No order client, account records, file I/O or strategy selection. Each frame
contains the same candidate set, clock and executable observations for all
eight independent shadows. Cash earns zero. No deposits or withdrawals.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

METHODS = ("momentum", "geo_oil", "vix", "regime", "premarket",
           "xlf_fas_faz", "zpta", "combined")
ZERO = Decimal(0)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def amount(n, *, zero=False):
    require(type(n) in (int, str, Decimal), "exact decimal required")
    x = Decimal(n)
    require(x.is_finite() and (x >= 0 if zero else x > 0), "invalid amount")
    return x


def stamp(t):
    require(isinstance(t, datetime) and t.utcoffset() is not None, "offset required")
    return t


@dataclass
class Book:
    cash: Decimal
    holdings: dict = field(default_factory=dict)
    realized: Decimal = ZERO
    friction: Decimal = ZERO
    slippage: Decimal = ZERO
    wins: int = 0
    losses: int = 0
    flat: int = 0
    path: list = field(default_factory=list)

    def apply(self, targets, quotes, rate, at):
        # A repeated target cannot add exposure. Sell before buying, with no
        # reuse of cash or positions from a different methodology.
        for s in sorted(self.holdings.keys() - targets.keys()):
            qty, basis = self.holdings.pop(s)
            bid, ask, size = quotes[s]
            require(size >= qty, "insufficient exit depth")
            proceeds = bid*qty*(1-rate)
            self.cash += proceeds
            self.friction += bid*qty*rate
            self.slippage += (ask-bid)*qty/2
            pnl = proceeds-basis
            self.realized += pnl
            self.wins += int(pnl > 0)
            self.losses += int(pnl < 0)
            self.flat += int(pnl == 0)
        for s in sorted(targets - self.holdings.keys()):
            bid, ask, size = quotes[s]
            qty = targets[s]
            basis = qty*ask*(1+rate)
            require(size >= qty and basis <= self.cash, "insufficient cash or depth")
            self.cash -= basis
            self.friction += qty*ask*rate
            self.slippage += (ask-bid)*qty/2
            self.holdings[s] = qty,basis
        exposure = sum((q*quotes[s][0] for s,(q,_) in self.holdings.items()), ZERO)
        self.path.append((at,self.cash+exposure,exposure))

    def report(self, initial, session):
        peak = initial
        max_dd = ZERO
        opening = initial
        prior_mark = None
        for at, equity, exposure in self.path:
            if at < session:
                opening = equity
                prior_mark = at
            peak = max(peak,equity)
            max_dd = max(max_dd,(peak-equity)/peak)
        unrealized = exposure-sum((cost for _,cost in self.holdings.values()), ZERO)
        require(equity == initial+self.realized+unrealized, "equity bridge")
        # Without flows, linked time-weighted return telescopes to equity ratio.
        return dict(reference_equity=opening, last_observed_equity=equity,
                    reference_at=prior_mark, last_observed_at=at,
                    reference_kind="prior observation" if prior_mark else "initial capital",
                    cash=self.cash, exposure=exposure,
                    realized=self.realized, unrealized=unrealized, friction=self.friction,
                    spread_cost_vs_mid=self.slippage, wins=self.wins, losses=self.losses,
                    breakeven=self.flat, closed=self.wins+self.losses+self.flat,
                    session_return=None, reference_return=equity/opening-1 if opening else None,
                    cumulative_return=equity/initial-1, time_weighted_return=equity/initial-1,
                    cash_excess_return=equity/initial-1, observed_drawdown=max_dd,
                    confidence="descriptive only")


def scorecard(*, capital, universe, scheduled, frames, session_open, as_of, cost_bps, max_age):
    """Replay from a flat baseline. Missing data yields no partial rankings.

    targets maps each method to its desired set of long symbols. Empty means
    explicit cash. Decisions must be locked before the common execution quote.
    """
    initial = amount(capital)
    fee = amount(cost_bps, zero=True)/10000
    require(Decimal("0.0005") <= fee < 1 and isinstance(max_age,timedelta)
            and max_age>timedelta(0), "invalid policy")
    require(universe and len(set(universe)) == len(universe)
            and all(isinstance(s,str) and s.strip()==s and s for s in universe), "invalid universe")
    require(stamp(session_open) <= stamp(as_of), "invalid session")
    require(scheduled and len(scheduled)==len(set(scheduled))
            and all(isinstance(k,str) and k.strip() for k in scheduled), "invalid schedule")
    require([f["id"] for f in frames]==list(scheduled), "missing, reordered or duplicate frame")
    books = {m:Book(initial) for m in METHODS}
    previous = None
    with localcontext() as ctx:
        ctx.prec = 50
        for frame in frames:
            decision, at = stamp(frame["decision"]), stamp(frame["at"])
            require((previous is None or previous < decision) and decision < at <= as_of, "clock mismatch")
            previous = at
            require(set(frame["quotes"])==set(universe), "incomplete common universe")
            require(set(frame["methods"])==set(METHODS), "missing or extra method")
            quotes = {}
            for s, q in frame["quotes"].items():
                require(decision < stamp(q["observed"]) <= stamp(q["received"]) <= at
                        and at-q["observed"] <= max_age, "unusable execution quote")
                bid, ask = amount(q["bid"]), amount(q["ask"])
                require(bid<=ask, "crossed market")
                quotes[s] = bid,ask,min(amount(q["bid_qty"]),amount(q["ask_qty"]))
            for method, book in books.items():
                signal = frame["methods"][method]
                require(signal["event"]==frame["id"] and signal["method"]==method
                        and stamp(signal["observed"])<=stamp(signal["received"])<=decision
                        and decision-signal["observed"]<=max_age, "unmatched method")
                symbols = signal["targets"]
                require(isinstance(symbols,(tuple,list)) and len(set(symbols))==len(symbols)
                        and set(symbols)<=set(universe), "invalid or overlapping targets")
                # One common share per symbol, no pyramiding or leverage.
                book.apply({s:Decimal(1) for s in symbols},quotes,fee,at)
        require(previous >= session_open and as_of-previous <= max_age, "missing final mark")
        return dict(scope="offline shadow only", baseline=initial, cash_benchmark=initial,
                    observed=len(frames), expected=len(scheduled), missing=0, last_observed=previous,
                    books={m:b.report(initial,session_open) for m,b in books.items()})


def coverage(**inputs):
    """Keep missing method coverage visible instead of ranking a partial cohort."""
    try:
        return scorecard(**inputs)
    except (KeyError, TypeError, ValueError, InvalidOperation):
        frames = inputs.get("frames") or []
        scheduled = inputs.get("scheduled") or []
        present = {f["id"] for f in frames if isinstance(f,dict) and isinstance(f.get("id"),str)}
        return dict(scope="offline shadow only", status="INCOMPLETE", books=None,
                    expected=len(scheduled), observed=len(present),
                    missing=len(set(scheduled)-present),
                    missing_method_rows={m:sum(not isinstance(f,dict)
                        or not isinstance(f.get("methods"),dict) or m not in f["methods"]
                        for f in frames) for m in METHODS})


def fingerprint(value):
    """Canonical digest for comparison with independently retained inputs."""
    def encode(x):
        if isinstance(x,datetime):
            return {"timestamp":stamp(x).isoformat()}
        if isinstance(x,timedelta):
            return {"microseconds":x//timedelta(microseconds=1)}
        if isinstance(x,Decimal):
            return {"decimal":str(x)}
        raise TypeError("unsupported value")
    raw = json.dumps(value,default=encode,sort_keys=True,separators=(",",":"),allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def shadow_section(day, *, inputs, versions, slots, schedule_digest, observations_digest):
    """Append only to an offline scorecard. The caller must verify source custody.

    Freeze the schedule, method versions and policy before the first observation.
    Retain the observed frame digest separately at the audit cutoff. Digest
    agreement alone cannot prove the origin or completeness of observations.
    """
    title = "### Independent methodology shadows"
    unavailable = title+"\n\nUnavailable. No verified matched coverage for this session."
    try:
        config = {k:v for k,v in inputs.items() if k!="frames"}
        require(set(versions)==set(METHODS) and all(isinstance(v,str) and v.strip()
                for v in versions.values()),"missing method version")
        require(fingerprint([config,versions,slots])==schedule_digest and
                fingerprint(inputs["frames"])==observations_digest, "revised evidence")
        require(set(slots)==set(inputs["scheduled"]), "incomplete frozen schedule")
        eastern = ZoneInfo("America/New_York")
        for t in (inputs["session_open"],inputs["as_of"]):
            require(stamp(t).astimezone(eastern).date().isoformat()==day,"wrong scorecard date")
        for frame in inputs["frames"]:
            require(slots[frame["id"]]==(frame["decision"],frame["at"]), "slot drift")
            for method,signal in frame["methods"].items():
                require(signal["version"]==versions[method],"method drift")
        summary = scorecard(**inputs)
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
        return unavailable
    first = summary["books"][METHODS[0]]
    reference = first["reference_at"].isoformat() if first["reference_at"] else "initial capital"
    lines = [title,"",
             "Offline only. Each row has its own capital and is excluded from paper account totals.",
             f"Initial capital per book and flat cash benchmark: {summary['baseline']}. "
             f"Matched frames: {summary['observed']}/{summary['expected']}. "
             f"Last mark: {summary['last_observed'].isoformat()}.",
             f"Reference: {reference}. Exchange-session return unavailable. "
             "The change below runs from that reference to the last observation.",
             "One share per selected symbol. Longs marked at bid. "
             "Costs use the observed spread and a common per-side friction assumption. "
             "Drawdown uses observed marks only. Results are descriptive.",
             "", "| Method | Reference equity | Last observed equity | Realized | Unrealized | Change from reference | Cumulative TWR vs cash | Drawdown | Exposure | Friction | Spread vs mid | W/L/Flat |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for method,b in summary["books"].items():
        change = "N/A" if b["reference_return"] is None else f"{b['reference_return']:+.3%}"
        lines.append(f"| {method} | {b['reference_equity']:.2f} | {b['last_observed_equity']:.2f} | "
                     f"{b['realized']:+.2f} | {b['unrealized']:+.2f} | {change} | "
                     f"{b['cash_excess_return']:+.3%} | {b['observed_drawdown']:.3%} | "
                     f"{b['exposure']:.2f} | {b['friction']:.4f} | {b['spread_cost_vs_mid']:.4f} | "
                     f"{b['wins']}/{b['losses']}/{b['breakeven']} |")
    return "\n".join(lines)
