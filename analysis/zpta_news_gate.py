"""Offline ZPTA-07/08 shadow research. No transport, scheduler or broker access."""
from contextlib import closing
import hashlib
import json
import math
import re
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

VERSION = "zpta-news-3"
WINDOWS = (1, 4, 24, 72)
TOPICS = ("direct", "quantum", "ai", "market")
SIGNALS = ("near_low", "rejection", "streak", "momentum", "breakout")
NY = ZoneInfo("America/New_York")


def require(ok):
    if not ok:
        raise ValueError("invalid evidence")


def stamp(s):
    # Never truncate provider precision onto a decision cutoff or reorder stories.
    require(isinstance(s, str) and re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6}0{0,3})?(?:Z|[+-]\d\d:\d\d)", s))
    dt = datetime.fromisoformat(s)
    require(dt.utcoffset() is not None)
    return dt.astimezone(timezone.utc)


def canonical(data):
    return json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":"))


def digest(data):
    return hashlib.sha256(canonical(data).encode()).hexdigest()


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


def classify(headline, issuer):
    # Direct entity matching requires an independently verified issuer alias.
    if issuer and re.search(r"\b" + re.escape(issuer.casefold()) + r"\b", headline):
        return "direct"
    if re.search(r"\bquantum (computing|computers?|processors?|algorithms?)\b", headline):
        return "quantum"
    if re.search(r"\b(artificial intelligence|generative ai|ai chips?|ai models?)\b", headline):
        return "ai"
    if re.search(r"\b(s&p 500|nasdaq composite|federal reserve)\b", headline):
        return "market"
    return None


def scan(at, feeds, reliability, *, issuer=None):
    """Use policy-pinned HTTPS hosts. Each successful feed supplies its 72h history."""
    now = stamp(at)
    require(reliability and set(feeds) == set(reliability))
    if issuer is not None:
        require(isinstance(issuer, str) and len(issuer.strip()) >= 6)
    rows = []
    versions = {}
    for host, batch in feeds.items():
        require(isinstance(batch, list))  # None indicates outage
        weight = reliability[host]
        require(number(weight) and 0 < weight <= 1)
        for item in batch:
            require(set(item) == {"headline", "url", "published", "seen"})
            link = urlsplit(item["url"])
            require(link.scheme == "https" and link.netloc == host and link.hostname == host)
            require(not link.query and not link.fragment and not re.search(r"[\s<>]", item["url"]))
            seen, published = stamp(item["seen"]), stamp(item["published"])
            require(published <= seen <= now)
            age = (now - published).total_seconds() / 3600
            title = item["headline"]
            require(0 < len(title.strip()) <= 500 and title.isprintable())
            text = " ".join(title.casefold().split())
            story_id = digest([host, link.path or "/"])
            version_id = digest([story_id, title, published.isoformat()])
            history = versions.setdefault(story_id, {})
            history[version_id] = min(seen, history.get(version_id, seen))
            if age > 72 or re.search(r"penny stock|sponsored|paid promotion|buy now|\d+x gains", text):
                continue
            topic = classify(text, issuer)
            if not topic:
                continue
            words = set(re.findall("[a-z0-9]+", text))
            pos = bool(words & {"wins", "growth", "approval", "surges", "launches"})
            neg = bool(words & {"loss", "falls", "delay", "fraud", "bankruptcy", "fails", "cuts"})
            signed = int(pos) - int(neg)
            rows.append(dict(item, source=host, topic=topic, relevance=topic,
                             sentiment=signed, confidence=weight, age_h=age,
                             cluster=digest(sorted(words)), story_id=story_id, version_id=version_id))
    clusters = set()
    credited = set()
    for row in sorted(rows, key=lambda x: (stamp(x["seen"]), x["url"], x["version_id"])):
        key = row["story_id"]
        history = versions[key]
        first = min(history.values())
        row["first_seen"] = first.isoformat()
        row["version_first_seen"] = history[row["version_id"]].isoformat()
        row["ambiguous_first"] = sum(t == first for t in history.values()) != 1
        row["novelty"] = int(stamp(row["seen"]) == first and not row["ambiguous_first"]
                             and key not in credited and row["cluster"] not in clusters)
        credited.add(key)
        clusters.add(row["cluster"])
    scores = {topic: {str(w): sum(r["novelty"] * max(0, r["sentiment"]) *
                                    r["confidence"] * 2 ** (-r["age_h"] / w)
                                    for r in rows if r["topic"] == topic and r["age_h"] <= w)
                       for w in WINDOWS} for topic in TOPICS}
    return dict(version=VERSION, at=at, feeds=feeds, rows=rows, scores=scores,
                status="observed" if rows else "neutral")


def price(q, slot, opened, ttl):
    require(set(q) == {"symbol", "at", "price", "signals", "ok"})
    require(q["symbol"] == "ZPTA" and q["ok"] is True)
    require(number(q["price"]) and q["price"] > 0)
    require(set(q["signals"]) == set(SIGNALS))
    require(all(type(x) is bool for x in q["signals"].values()))
    require(opened <= stamp(q["at"]) <= slot)
    age = (slot - stamp(q["at"])).total_seconds()
    require(age <= ttl * 60)
    return age


def decision_slots(session):
    """Use broker boundaries, never infer sessions from weekday alone."""
    if session is None:
        return ()  # broker explicitly reported a holiday
    opened, closed = map(stamp, session)
    local = opened.astimezone(NY)
    require(local.date() == closed.astimezone(NY).date() and opened < closed)
    require((local.hour, local.minute, local.second, local.microsecond) == (9, 30, 0, 0))
    require(local.weekday() < 5 and closed.astimezone(NY).time().isoformat() <= "16:00:00")
    seconds = (closed-opened).total_seconds()
    require(seconds % 900 == 0)
    return tuple(opened + timedelta(minutes=15*i) for i in range(int(seconds/900)))


def poll_slot(db, now, session, quant, news, reliability, **policy):
    """Offline poll. Only the first minute of the current slot is eligible."""
    current = stamp(now)
    for slot in decision_slots(session):
        if slot <= current < slot + timedelta(minutes=1):
            return evaluate(db, slot.isoformat(), session, quant, news, reliability, **policy)
    return None


def _build_receipt(slot_at, session, quant, news, reliability, *, issuer=None,
             quant_minutes=30, news_minutes=15):
    """One immutable receipt per decision instant. Calendar supplied by the caller."""
    slot = stamp(slot_at)
    opened, closed = map(stamp, session)
    slots = decision_slots(session)
    require(type(quant_minutes) is int and 0 < quant_minutes <= 30)
    require(type(news_minutes) is int and 0 < news_minutes <= 15)
    record = dict(version=VERSION, slot=slot.isoformat(), reasons=[], ready=False,
                  paper_only=True, calls=0, tokens=0, cost=0, latency_ms=None,
                  model=None, candidate_model=MODEL, prompt=None, output=None, outcome=None)
    if slot not in slots:
        record["reasons"].append("outside_slot")
        return record
    else:
        try:
            record["quant_age_s"] = price(quant, slot, opened, quant_minutes)
            record["quant_hash"] = digest(quant)
            record["quant_at"] = quant["at"]
            record["baseline"] = quant["signals"]
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            record["reasons"].append("missing_invalid_or_stale_quant")
        try:
            age = (slot - stamp(news["at"])).total_seconds()
            require(0 <= age <= news_minutes * 60)
            rebuilt = scan(news["at"], news["feeds"], reliability, issuer=issuer)
            require(digest(rebuilt) == digest(news))
            record.update(news_age_s=age, news_at=news["at"], news_hash=digest(news),
                          coverage=news["status"], features=news["scores"],
                          evidence=news["rows"])
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            record["reasons"].append("missing_invalid_or_stale_news")
        if not record["reasons"]:
            record["ready"] = True
            record["reasons"].append("model_and_validation_disabled")
            record["comparisons"] = comparisons(quant["signals"], news["scores"])
    return record


def evaluate(db, slot_at, session, quant, news, reliability, **policy):
    record = _build_receipt(slot_at, session, quant, news, reliability, **policy)
    if "outside_slot" in record["reasons"]:
        return record
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS slots(slot TEXT PRIMARY KEY, receipt TEXT NOT NULL)")
        conn.execute("INSERT OR IGNORE INTO slots VALUES (?,?)", (record["slot"], canonical(record)))
        return json.loads(conn.execute("SELECT receipt FROM slots WHERE slot=?",
                                       (record["slot"],)).fetchone()[0])


def comparisons(signals, scores):
    results = {}
    for w in map(str, WINDOWS):
        values = {k: scores[k][w] for k in TOPICS}
        values["sector"] = values["quantum"] + values["ai"]
        values["combined"] = values["direct"] + values["sector"]
        for topic, score in values.items():
            results[f"{topic}/{w}h"] = dict(
                rank=score, event_only=score > 0,
                confirmed=[key for key in SIGNALS if signals[key] and score > 0])
    return results

# Candidate only. Account capability and activation remain unverified.
MODEL = "gpt-6-luna"
EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")


def candidate_supported(model, effort):
    return model == MODEL and effort in EFFORTS


def stock_eod(db, session):
    """Stock-only offline summary. Preserve absent slots as missing."""
    opened, closed = map(stamp, session)
    expected = len(decision_slots(session))
    path = Path(db).resolve()
    if not path.is_file():
        return dict(version=VERSION, symbol="ZPTA", paper_only=True,
                    expected_slots=expected, logged_slots=None, ready_slots=None,
                    neutral_slots=None, calls=0, error="missing_receipt_store")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as conn:
        rows = [json.loads(row[0]) for row in conn.execute(
            "SELECT receipt FROM slots WHERE slot >= ? AND slot < ? ORDER BY slot",
            (opened.isoformat(), closed.isoformat()))]
    rows = [r for r in rows if "outside_slot" not in r["reasons"]]
    return dict(version=VERSION, symbol="ZPTA", paper_only=True,
                expected_slots=expected,
                logged_slots=len(rows), ready_slots=sum(r["ready"] for r in rows),
                neutral_slots=sum(r.get("coverage") == "neutral" for r in rows),
                price_signals=sum(sum(r.get("baseline", {}).values()) for r in rows),
                combined_4h_confirmations=sum(len(r["comparisons"]["combined/4h"]["confirmed"])
                                              for r in rows if r["ready"]),
                links=sorted({x["url"] for r in rows for x in r.get("evidence", [])}),
                calls=0, incremental_net_return=None, drawdown=None)


def offline_assessment(db, inputs, trusted_digest, response=None, *, failure=None):
    """Rebuild from independently pinned fixture inputs and verify the stored slot.

    The caller must obtain trusted_digest independently of the mutable inputs and
    database. This offline integrity check does not authenticate a live provider.
    """
    import hmac
    evidence = json.loads(canonical(inputs))
    require(type(trusted_digest) is str and re.fullmatch("[0-9a-f]{64}", trusted_digest))
    require(hmac.compare_digest(digest(evidence), trusted_digest))
    require(set(evidence) == {"slot_at", "session", "quant", "news", "reliability", "policy"})
    record = _build_receipt(evidence["slot_at"], evidence["session"], evidence["quant"],
                            evidence["news"], evidence["reliability"], **evidence["policy"])
    require("outside_slot" not in record["reasons"])
    uri = Path(db).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        rows = conn.execute("SELECT receipt FROM slots WHERE slot=?", (record["slot"],)).fetchall()
    require(len(rows) == 1 and rows[0][0] == canonical(record))
    return _validate_fixture(record, response, failure=failure)


def _validate_fixture(receipt, response=None, *, failure=None):
    """Test an already-decoded fixture. No model, transport, retries or order path."""
    result = dict(schema="assessment-1", paper_only=True, calls=0, tokens=0, cost=0,
                  output=None, reason="inputs_unavailable", baseline=receipt.get("baseline"),
                  comparisons=receipt.get("comparisons"))
    if (receipt.get("version") != VERSION or receipt.get("ready") is not True
            or receipt.get("paper_only") is not True or receipt.get("calls") != 0
            or not all(type(receipt.get(k)) is str and re.fullmatch("[a-f0-9]{64}", receipt[k])
                       for k in ("quant_hash", "news_hash"))):
        return result
    result["reason"] = "model_disabled"
    if failure is not None:
        result["reason"] = failure if failure in ("timeout", "rate_limit", "api_error") else "api_error"
        return result
    if response is None:
        return result
    try:
        # Constrained codes only. Headlines, links and arbitrary prose never enter the response.
        require(type(response) is dict and set(response) ==
                {"decision", "evidence_ids", "conflicts", "risk_flags", "rationale"})
        decision = response["decision"]
        require(decision in ("assess", "abstain"))
        for field, allowed in (
            ("evidence_ids", {receipt["quant_hash"], receipt["news_hash"]}),
            ("conflicts", set(SIGNALS)),
            ("risk_flags", {"liquidity", "stale_quote", "volatility", "uncertain_identity"}),
        ):
            values = response[field]
            require(type(values) is list and len(values) <= len(allowed))
            require(all(type(v) is str and v in allowed for v in values))
            require(len(values) == len(set(values)))
        require(set(response["evidence_ids"]) == {receipt["quant_hash"], receipt["news_hash"]})
        require(len(response["evidence_ids"]) == 2)
        require(response["rationale"] in ("aligned", "conflicting_signals", "insufficient_evidence",
                                           "no_catalyst", "risk_limit"))
        if decision == "assess":
            require(not response["conflicts"] and not response["risk_flags"])
            require(response["rationale"] == "aligned" and receipt["coverage"] == "observed")
            require(bool(receipt["comparisons"]["combined/4h"]["confirmed"]))
        result.update(output=json.loads(canonical(response)), reason="fixture_only")
    except (ValueError, KeyError, TypeError):
        result["reason"] = "invalid_output"
    return result
