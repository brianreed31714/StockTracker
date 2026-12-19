"""STOCK-31. Pure paper decision for the existing momentum loop. No order access."""
from datetime import datetime, timedelta, timezone
import json
from math import isfinite
import re

STRATEGY = "nvdl_news_quant_v1"
SIGNAL = "NVDA"
EXECUTION = "NVDL"


def completed_quant(bars, opened, now, snapshot, technical_score):
    """Reuse engine arithmetic on 21 contiguous, completed regular minutes."""
    minute = timedelta(minutes=1)
    rows = [b for b in bars if opened <= b.timestamp <= now - minute][-21:]
    if len(rows) != 21 or not fresh(rows[-1].timestamp + minute, now, 90):
        return None
    for i, bar in enumerate(rows):
        if (bar.symbol != SIGNAL or bar.timestamp.second or bar.timestamp.microsecond
                or (i and bar.timestamp - rows[i-1].timestamp != minute)
                or not number(bar.close) or bar.close <= 0
                or not number(bar.volume) or bar.volume <= 0):
            return None
    snap = snapshot(SIGNAL, rows)
    return dict(snap, end=rows[-1].timestamp + minute,
                score=technical_score(snap), vwap=getattr(rows[-1], "vwap", None))


def due_slot(now, opened, close):
    """Only the first minute of each regular quarter. Never replay missed slots."""
    if not all(isinstance(t, datetime) and t.utcoffset() is not None
               for t in (now, opened, close)) or not opened <= now < close:
        return None
    elapsed = (now - opened) % timedelta(minutes=15)
    if elapsed < timedelta(minutes=1):
        return (now - elapsed).astimezone(timezone.utc).isoformat()
    return None


def _encode(value):
    def stamp(t):
        if isinstance(t, datetime) and t.utcoffset() is not None:
            return t.isoformat()
        raise ValueError("invalid input")
    return json.dumps(value, default=stamp, allow_nan=False, sort_keys=True)


def evaluate_slot(db, *, now, opened, close, paper, collect, classify, clock,
                  held, risk_exit, entry_allowed):
    """Use a dedicated connection to the engine SQLite ledger.

    Commit claims before external work. A crash leaves a visible incomplete
    evaluation and never enables a second inference or order for that slot.
    The caller must independently service position risk every cycle.
    """
    slot = due_slot(now, opened, close)
    if paper is not True or slot is None:
        return None
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS nvdl_decisions(
            slot TEXT PRIMARY KEY, started TEXT NOT NULL, evaluated TEXT,
            inputs TEXT, assessment TEXT, action TEXT, reason TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS nvdl_events(
            event TEXT PRIMARY KEY, first_slot TEXT NOT NULL, headline TEXT NOT NULL)""")
        if not db.execute("INSERT OR IGNORE INTO nvdl_decisions(slot,started) VALUES (?,?)",
                          (slot, now.isoformat())).rowcount:
            return None
    assessment = None
    inputs = None

    def once(news, quant):
        nonlocal assessment
        key = event_key(news["title"], news["source"])
        with db:
            claimed = db.execute("INSERT OR IGNORE INTO nvdl_events VALUES (?,?,?)",
                                 (key, slot, _encode(news))).rowcount
        if not claimed:
            return None
        assessment = classify(news, quant)
        return assessment

    try:
        news, quant, quote, gaps = collect()
        at = clock()
        inputs = _encode(dict(news=news, quant=quant, quote=quote, gaps=gaps, as_of=at,
                              held=held, entry_allowed=entry_allowed, risk_exit=risk_exit))
        if at < now or due_slot(at, opened, close) != slot:
            action, reason = "HOLD", "collection outside slot"
        else:
            seen = {r[0] for r in db.execute("SELECT event FROM nvdl_events")}
            action, reason = decide(now=at, opened=opened, close=close, paper=paper,
                                    held=held, risk_exit=risk_exit, entry_allowed=entry_allowed,
                                    news=news, quant=quant, quote=quote, seen=seen, classify=once)
        finished = clock()
        if action == "BUY" and (finished < at or due_slot(finished, opened, close) != slot
                                or not fresh(quote["timestamp"], finished, 5)
                                or not fresh(quant["end"], finished, 90)
                                or not fresh(news["published"], finished, 900)):
            action, reason = "HOLD", "inputs expired during assessment"
        result = _encode(assessment)
    except Exception as exc:
        action, reason = "HOLD", "input failure " + type(exc).__name__
        finished, result = clock(), None
    with db:
        db.execute("""UPDATE nvdl_decisions SET evaluated=?, inputs=?, assessment=?,
                   action=?, reason=? WHERE slot=?""",
                   (finished.isoformat(), inputs, result, action, reason, slot))
    return slot, action, reason


def event_key(title, source):
    """Collapse publisher suffixes, spelling, punctuation and word order."""
    title = title.casefold().removesuffix(" - " + source.casefold())
    words = re.findall(r"[a-z0-9]+", title.replace("nvidia", "nvda"))
    if "nvda" not in words or len(words) < 4:
        return None
    return " ".join(sorted(set(words) - {"the", "a", "an", "corp", "shares"}))


def fresh(stamp, now, seconds):
    try:
        return (stamp.utcoffset() is not None and now.utcoffset() is not None
                and timedelta(0) <= now - stamp <= timedelta(seconds=seconds))
    except (AttributeError, TypeError, ValueError):
        return False


def number(x):
    return type(x) in (int, float) and isfinite(x)


def decide(*, now, opened, close, paper, held, risk_exit, quant, news,
           quote, seen, classify, entry_allowed):
    """Caller owns durable slot/event claims, order checks and risk sizing.

    classify is a bounded Luna assessment, never a trade instruction.
    quant includes the engine technical score and last completed bar end.
    """
    if paper is not True or not opened <= now < close:
        return "HOLD", "outside paper session"
    remaining = close - now
    if held and (risk_exit or remaining <= timedelta(minutes=15)):
        return "SELL", "risk or session exit"
    if not held and (not entry_allowed or remaining <= timedelta(minutes=30)):
        return "HOLD", "entry restricted"
    if (not quant or quant.get("symbol") != SIGNAL or not fresh(quant.get("end"), now, 90)
            or quant["end"] <= opened
            or not all(number(quant.get(k)) for k in
                       ("score", "momentum_5m", "momentum_15m", "volume_ratio", "price"))
            or not 0 <= quant["score"] <= 100 or quant["price"] <= 0
            or quant["volume_ratio"] <= 0):
        return "HOLD", "quant unavailable"
    if held and (quant["score"] < 50 or quant["momentum_15m"] < 0):
        return "SELL", "weakening quant"
    if (not news or not fresh(news.get("published"), now, 900)
            or not fresh(news.get("first_seen"), now, 900)
            or news["first_seen"] < news["published"]
            or not all(isinstance(news.get(k), str) and news[k].strip()
                       for k in ("source", "title"))):
        return "HOLD", "news unavailable"
    key = event_key(news["title"], news["source"])
    if not key or key in seen:
        return "HOLD", "duplicate or irrelevant"
    if not held:
        if (not quote or quote.get("symbol") != EXECUTION
                or not fresh(quote.get("timestamp"), now, 5)
                or not all(number(quote.get(k)) for k in ("bid", "ask"))
                or not 0 < quote["bid"] <= quote["ask"] <= quote["bid"] * 1.002):
            return "HOLD", "NVDL quote unavailable or wide"
        vwap = quant.get("vwap")
        if (quant["score"] < 65 or min(quant["momentum_5m"], quant["momentum_15m"]) <= 0
                or quant["volume_ratio"] < 1.2 or (vwap is not None and
                (not number(vwap) or not 0 < vwap < quant["price"]))):
            return "HOLD", "insufficient momentum or volume"
    try:
        assessment = classify(news, quant)
    except Exception:
        return "HOLD", "assessment unavailable"
    if not isinstance(assessment, dict) or not all(
            assessment.get(k) is True for k in ("novel", "material", "relevant", "credible")):
        return "HOLD", "unconfirmed catalyst"
    if held and assessment.get("direction") == "bearish":
        return "SELL", "bearish catalyst"
    if not held and assessment.get("direction") == "bullish":
        return "BUY", "confirmed catalyst"
    return "HOLD", "no change"
