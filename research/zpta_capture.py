"""STOCK-8. One-shot paper research sampler. No trading or delivery client."""
import argparse
import json
import re
import math
import os
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ET = ZoneInfo("America/New_York")
UTC = timezone.utc
STEP = timedelta(minutes=30)
PAPER = "https://paper-api.alpaca.markets/v2/"
DATA = "https://data.alpaca.markets/v2/stocks/ZPTA/"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/ZPTA"


def fetch(url, **params):
    headers = {"User-Agent": "Mozilla/5.0"}
    if url.startswith((PAPER, DATA)):
        headers = {"APCA-API-KEY-ID": os.environ["ALPACA_API_KEY"],
                   "APCA-API-SECRET-KEY": os.environ["ALPACA_SECRET_KEY"]}
    response = requests.get(url, params=params, headers=headers, timeout=8, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f"HTTP_{response.status_code}")
    return response.json()


def schedule(day, get=fetch):
    result = get(PAPER + "calendar", start=str(day), end=str(day))
    if result == []:
        return []
    if len(result) != 1 or result[0]["date"] != str(day):
        raise ValueError("calendar mismatch")
    start, end = [datetime.fromisoformat(f"{day}T{result[0][k]}").replace(tzinfo=ET)
                  for k in ("open", "close")]
    if start.strftime("%H:%M") != "09:30" or not start < end or (end-start) % STEP:
        raise ValueError("unexpected session")
    return [start + i * STEP for i in range((end-start) // STEP + 1)]


def number(x):
    if type(x) not in (int, float) or not math.isfinite(x) or x <= 0:
        raise ValueError("invalid number")
    return x


def bar(o, h, low, c, v):
    if not all(number(x) for x in (o, h, low, c, v)) or not low <= min(o, c) <= max(o, c) <= h:
        raise ValueError("invalid bar")
    return dict(open=o, high=h, low=low, close=c, volume=v)


def boundary_stamp(value, boundary):
    # fromisoformat truncates nanoseconds. Never round a later print onto a cutoff.
    match = re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.(\d{1,9}))?(?:Z|[+-]\d\d:\d\d)", value)
    if not match:
        raise ValueError("invalid event timestamp")
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t == boundary and (match[1] or "")[6:].strip("0"):
        raise ValueError("after boundary")
    return t


def sample(slot, opening, get=fetch):
    flags = []
    row = dict(symbol="ZPTA", source="alpaca_otc", slot_utc=slot.astimezone(UTC).isoformat(),
               slot_et=slot.isoformat(), trade=None, quote=None, bar=None, delayed_bar=None,
               flags=flags, valid=False)
    def attempt(kind, fn):
        try:
            return fn()
        except Exception as exc:
            reason = str(exc) if isinstance(exc, ValueError) and str(exc).startswith("HTTP_") else type(exc).__name__
            flags.append(f"{kind}_FAILURE_{reason}")
            return None

    def identity():
        asset = get(PAPER + "assets/ZPTA")
        if (asset["symbol"], asset["exchange"], asset["status"], asset["id"]) != (
                "ZPTA", "OTC", "active", "66ed2a8d-cd25-4fc8-ba2f-c74d1c0abe8f"):
            raise ValueError("asset mismatch")
        return {k: asset[k] for k in ("symbol", "exchange", "name", "id", "tradable")}

    row["asset"] = attempt("IDENTITY", identity)
    if not row["asset"]:
        return row

    def latest(kind):
        params = dict(feed="otc", start=opening.astimezone(UTC).isoformat(),
                      end=row["slot_utc"], sort="desc", limit=1)
        if kind == "bars":
            params.update(timeframe="30Min", start=(slot-STEP).astimezone(UTC).isoformat(),
                          end=(slot-timedelta(seconds=1)).astimezone(UTC).isoformat())
        obj = get(DATA + kind, **params)
        if obj["symbol"] != "ZPTA":
            raise ValueError("symbol mismatch")
        if obj[kind] in ([], None):
            flags.append("NO_" + kind.upper())
            return None
        x = obj[kind][0]
        ts = boundary_stamp(x["t"], slot-STEP if kind == "bars" else slot)
        if not opening <= ts <= slot:
            raise ValueError("outside session or future")
        age = (slot-ts).total_seconds()
        if kind == "bars":
            if ts != slot-STEP:
                raise ValueError("wrong interval")
            return dict(timestamp=x["t"], **bar(x["o"], x["h"], x["l"], x["c"], x["v"]))
        if kind == "trades":
            if age > 300:
                flags.append("STALE_TRADE")
            if age >= 1800:
                flags.append("NO_INTERVAL_TRADE")
            return dict(timestamp=x["t"], price=number(x["p"]), size=number(x["s"]), age_seconds=age)
        if number(x["bp"]) > number(x["ap"]):
            raise ValueError("crossed")
        if age > 60:
            flags.append("STALE_QUOTE")
        return dict(timestamp=x["t"], bid=x["bp"], ask=x["ap"], age_seconds=age)

    row["trade"] = attempt("TRADE", lambda: latest("trades"))
    row["quote"] = attempt("QUOTE", lambda: latest("quotes"))
    row["valid"] = bool(row["trade"] and "STALE_TRADE" not in flags)
    if slot == opening:
        flags.append("OPEN_NO_COMPLETED_INTERVAL")
        return row
    row["bar"] = attempt("BAR", lambda: latest("bars"))
    if not row["bar"]:
        flags.append("MISSING_INTERVAL")
        def delayed():
            start = int((slot-STEP).timestamp())
            chart = get(YAHOO, interval="30m", period1=start,
                        period2=int(slot.timestamp()))["chart"]["result"][0]
            meta = chart["meta"]
            if (meta["symbol"], meta["exchangeName"], meta["dataGranularity"]) != ("ZPTA", "OQB", "30m"):
                raise ValueError("reference identity")
            i = chart["timestamp"].index(start)
            q = chart["indicators"]["quote"][0]
            return dict(source="yahoo_delayed", start_utc=(slot-STEP).astimezone(UTC).isoformat(),
                        **bar(*(q[k][i] for k in ("open", "high", "low", "close", "volume"))))
        row["delayed_bar"] = attempt("DELAYED", delayed)
    return row


def coverage(slots, rows, path, now):
    by_time = {r["slot_et"]: r for r in rows}
    due = [s.isoformat() for s in slots if s <= now]
    valid = [s for s in due if by_time.get(s, {}).get("valid")]
    return dict(report="StockTracker ZPTA paper research", artifact=str(path.resolve()),
                expected=len(slots), due=len(due), attempted=sum(s in by_time for s in due),
                valid=len(valid), gaps=[s for s in due if s not in valid],
                missed=[s for s in due if s not in by_time],
                delayed_bars=sum(bool(by_time.get(s, {}).get("delayed_bar")) for s in due),
                flags={s: by_time[s]["flags"] for s in due if s in by_time})


def poll(path, now, get=fetch):
    if now.tzinfo is None:
        raise ValueError("timezone required")
    day = now.astimezone(ET).date()
    slots = schedule(day, get)
    db = sqlite3.connect(path, timeout=60)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS snapshots(slot_et TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS sessions(day TEXT PRIMARY KEY, calendar TEXT NOT NULL)")
            calendar = json.dumps([t.isoformat() for t in slots])
            db.execute("INSERT OR IGNORE INTO sessions VALUES(?,?)", (str(day), calendar))
            if db.execute("SELECT calendar FROM sessions WHERE day=?", (str(day),)).fetchone()[0] != calendar:
                raise ValueError("session calendar changed")
            rows = [json.loads(r[0]) for r in db.execute(
                "SELECT payload FROM snapshots WHERE slot_et LIKE ?", (f"{day}T%",))]
            for slot in slots:
                if not timedelta(0) <= now-slot < timedelta(minutes=2):
                    continue
                if any(r["slot_et"] == slot.isoformat() for r in rows):
                    continue
                record = sample(slot, slots[0], get)
                record["started_utc"] = now.astimezone(UTC).isoformat()
                record["received_utc"] = datetime.now(UTC).isoformat()
                db.execute("INSERT INTO snapshots VALUES(?,?)", (slot.isoformat(), json.dumps(record)))
                rows.append(record)
            return coverage(slots, rows, path, now)
    finally:
        db.close()



def stock_eod(path: Path, day: date):
    """Read-only StockTracker sidecar, no remote lookups or notifications."""
    try:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            session = db.execute("SELECT calendar FROM sessions WHERE day=?", (str(day),)).fetchone()
            if session:
                slots = [datetime.fromisoformat(t) for t in json.loads(session[0])]
                rows = [json.loads(r[0]) for r in db.execute(
                    "SELECT payload FROM snapshots WHERE slot_et LIKE ?", (f"{day}T%",))]
                return coverage(slots, rows, path, datetime.now(UTC))
        finally:
            db.close()
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        pass
    return dict(report="StockTracker ZPTA paper research", artifact=str(path.resolve()),
                expected=None, valid=None, error="CAPTURE_OR_CALENDAR_UNAVAILABLE")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--probe", type=date.fromisoformat, help="read-only historical closing slot, no writes")
    mode.add_argument("--poll", type=Path, help="dedicated research SQLite file")
    mode.add_argument("--stock-eod", type=Path, help="read-only research coverage")
    cli.add_argument("--day", type=date.fromisoformat)
    args = cli.parse_args()
    now = datetime.now(UTC)
    try:
        if args.stock_eod:
            result = stock_eod(args.stock_eod, args.day or now.astimezone(ET).date())
        elif args.probe:
            slots = schedule(args.probe)
            if not slots or slots[-1] > now:
                cli.error("probe requires a completed session")
            result = dict(mode="probe", expected=len(slots), snapshot=sample(slots[-1], slots[0]))
        else:
            result = poll(args.poll, now)
    except Exception as exc:
        cli.exit(1, f"CAPTURE_FAILURE coverage unknown ({type(exc).__name__})\n")
    print(json.dumps(result, indent=2))
