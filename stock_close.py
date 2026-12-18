"""Stock-only paper close. No network, trader imports, or scheduled activation."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
PT = ZoneInfo("America/Los_Angeles")
UNIVERSE = frozenset("XOM WMT AMZN AAPL NVDA TSLA NBIS SPY QQQ GLD".split())
REGISTRY = {
    "Momentum": UNIVERSE,
    "Regime": UNIVERSE,
    "Financial leverage": frozenset({"XLF", "FAS", "FAZ"}),
    "ZPTA": frozenset({"ZPTA"}),
}
ZERO = Decimal(0)


def require(ok):
    if not ok:
        raise ValueError("Invalid, stale or out-of-scope paper evidence")


def instant(value):
    require(isinstance(value, datetime) and value.utcoffset() is not None)
    return value.astimezone(timezone.utc)


def number(value):
    require(type(value) in (int, float, Decimal))
    result = Decimal(str(value))
    require(result.is_finite())
    return result


def exact(row, keys):
    require(type(row) is dict and set(row) == set(keys.split()))


def render(snapshot):
    """Validate the entire source before computing any totals. No arbitrary prose."""
    exact(snapshot, "source paper open close observed symbols fills positions activity observations")
    require(snapshot["source"] == "StockTracker" and snapshot["paper"] is True)
    symbols = snapshot["symbols"]
    require(len(symbols) == len(UNIVERSE) and set(symbols) == UNIVERSE)
    start, close, observed = map(instant, (snapshot["open"], snapshot["close"], snapshot["observed"]))
    day = close.astimezone(NY).date()
    require(start.astimezone(NY).date() == day and start < close <= observed)
    require(observed <= close + timedelta(minutes=10))
    activity = snapshot["activity"]
    observations = snapshot["observations"]
    require(type(observations) is dict and observations.keys() == {"Financial leverage", "ZPTA"})
    require(all(type(v) is int and v >= 0 for v in observations.values()))
    require(type(activity) is dict and activity.keys() == REGISTRY.keys())
    for name, row in activity.items():
        exact(row, "source symbols count latest")
        require(row["source"] == "StockTracker" and set(row["symbols"]) == REGISTRY[name])
        count = row["count"]
        require(count is None or (type(count) is int and count >= 0))
        if count:
            require(start <= instant(row["latest"]) <= close)
        else:
            require(row["latest"] is None)

    # Validation and accounting traverse fills separately. An exhausted
    # iterator could otherwise hide an entire round trip from the totals.
    require(type(snapshot["fills"]) in (list, tuple))
    require(type(snapshot["positions"]) in (list, tuple))
    seen = set()
    times = set()
    for fill in snapshot["fills"]:
        exact(fill, "source strategy symbol id ts side qty price")
        require(fill["source"] == "StockTracker" and fill["strategy"] == "Momentum")
        require(fill["symbol"] in UNIVERSE and fill["side"] in ("buy", "sell"))
        require(type(fill["id"]) is str and fill["id"] and fill["id"] not in seen)
        seen.add(fill["id"])
        require(instant(fill["ts"]) <= close)
        key = fill["symbol"], instant(fill["ts"])
        if key in times:
            raise ValueError("Ambiguous same-symbol aggregate time")
        times.add(key)
        require(number(fill["qty"]) > 0 and number(fill["price"]) > 0)
    positions = {}
    for pos in snapshot["positions"]:
        exact(pos, "source strategy symbol qty unrealized")
        require(pos["source"] == "StockTracker" and pos["strategy"] == "Momentum")
        symbol = pos["symbol"]
        require(symbol in UNIVERSE and symbol not in positions and number(pos["qty"]) > 0)
        positions[symbol] = number(pos["qty"]), number(pos["unrealized"])

    inventory = defaultdict(lambda: (ZERO, ZERO))
    trades = []
    realized = cost = ZERO
    exits = 0
    historical_sales = set()
    for fill in sorted(snapshot["fills"], key=lambda f: instant(f["ts"])):
        symbol, side = fill["symbol"], fill["side"]
        qty, price = number(fill["qty"]), number(fill["price"])
        held, basis = inventory[symbol]
        today = instant(fill["ts"]) >= start
        # Historical order summaries alone cannot establish the cost of
        # remaining inventory after sales. A flat opening resets that risk.
        if today and symbol in historical_sales:
            if held:
                raise ValueError("Unverified opening basis after historical sales")
            historical_sales.remove(symbol)
        if not today and side == "sell":
            historical_sales.add(symbol)
        if side == "buy":
            inventory[symbol] = held + qty, basis + qty * price
        else:
            require(held >= qty)
            used = basis * qty / held
            inventory[symbol] = held - qty, basis - used
            if today:
                exits += 1
                cost += used
                realized += qty * price - used
        if today:
            trades.append(f"{symbol} {side} {qty} @ {price}")
    for symbol in UNIVERSE:
        require(inventory[symbol][0] == positions.get(symbol, (ZERO, ZERO))[0])

    def local(t):
        return t.astimezone(PT).strftime("%H:%M:%S")

    lines = [f"StockTracker paper close | {day} | {local(close)} PT",
             f"Observed {local(observed)} PT. Equities and ETFs only.",
             f"Momentum | {len(trades)} filled orders, {exits} sells",
             "Trades | " + (", ".join(trades) or "none recorded"),
             "Positions | " + (", ".join(f"{s} {q} (USD {u:+.2f} unrealized)"
                                         for s, (q, u) in sorted(positions.items())) or "none")]
    if cost:
        lines.append(f"Modeled gross realized USD {realized:+.2f} on closed cost USD {cost:.2f}"
                     f" | closed-lot return {100 * realized / cost:+.4f}%")
    else:
        lines.append("No recorded exits. Closed-lot P&L and return unavailable.")
    lines.append("Fees unverified. Net P&L and net return unavailable.")
    lines.append("Counts reflect recorded rows only. Missing rows cannot confirm inactivity.")
    lines.append("Portfolio return unavailable. Cash flows and close marks unreconciled.")
    for name, unit in zip(REGISTRY, ("decisions", "shadow decisions", "shadow signals", "shadow entries")):
        row = activity[name]
        n = row["count"]
        stamp = local(row["latest"]) + " PT" if n else "unavailable"
        lines.append(f"{name} | {n if n is not None else 'unknown'} {unit}, latest {stamp}")
        if not n and name not in observations:
            lines.append(f"{name} | DATA GAP, activity coverage unknown.")
        if name in observations:
            rows = observations[name]
            lines.append(f"{name} | {rows} observations" if rows else
                         f"{name} | DATA GAP, no observations. Signal coverage unknown.")
    last = activity["Momentum"]["latest"]
    health = "recent" if last and close - instant(last) <= timedelta(minutes=5) else "missing or stale"
    lines += [f"Decision heartbeat {health}. Full feed continuity unverified.",
              "Shadow rows excluded from paper totals. Shadow P&L and returns unverified."]
    return "\n".join(lines)


def reserve(snapshot, output, directory, now):
    """Call once immediately before an approved handoff. Retain uncertain locks."""
    require(type(output) is str and output == render(snapshot))
    close = instant(snapshot["close"])
    require(instant(snapshot["observed"]) <= instant(now) <= close + timedelta(minutes=10))
    day = close.astimezone(NY).date()
    path = Path(directory) / f"stock-close-{day}.lock"
    with path.open("x", encoding="ascii") as stream:
        stream.write(sha256(output.encode()).hexdigest())
    return path
