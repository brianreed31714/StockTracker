"""Offline equal-capital comparison. Inputs are precommitted method decisions only.

No order client, account records, file I/O or strategy selection. Each frame
contains the same candidate set, clock and executable observations for all
eight independent shadows. Cash earns zero. No deposits or withdrawals.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext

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
        for at, equity, exposure in self.path:
            if at < session:
                opening = equity
            peak = max(peak,equity)
            max_dd = max(max_dd,(peak-equity)/peak)
        unrealized = exposure-sum((cost for _,cost in self.holdings.values()), ZERO)
        require(equity == initial+self.realized+unrealized, "equity bridge")
        # Without flows, linked time-weighted return telescopes to equity ratio.
        return dict(opening=opening, closing=equity, cash=self.cash, exposure=exposure,
                    realized=self.realized, unrealized=unrealized, friction=self.friction,
                    spread_cost_vs_mid=self.slippage, wins=self.wins, losses=self.losses,
                    breakeven=self.flat, closed=self.wins+self.losses+self.flat,
                    session_return=equity/opening-1 if opening else None,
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
    require(fee < 1 and isinstance(max_age,timedelta) and max_age>timedelta(0), "invalid policy")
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
        require(previous >= session_open, "no current session observations")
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
