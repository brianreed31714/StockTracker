"""Offline STOCK-3 experiment. No installed caller, legacy reads or release authority.

Use one fresh local SQLite store per day, isolated guard.LOCK_PATH and two
independent test keys. The caller pins the last trusted head externally, including
after recovery. Never bootstrap from a discovered pointer. v1 encodes sorted
compact UTF-8 JSON, exact Unicode scalar strings, integer numbers only.
"""
from contextlib import closing
from datetime import date
import hashlib
import hmac
import json
import sqlite3

import post_close_review_guard as guard

VERSION = "stock-offline-v1"
EMPTY = "0" * 64


def require(condition):
    if not condition:
        raise ValueError("invalid or stale offline evidence")


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def reject_number(_):
    raise ValueError("v1 requires integers")


def decode(raw):
    require(type(raw) is bytes)
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                       parse_float=reject_number, parse_constant=reject_number)
    encode(value)  # reject unpaired surrogates even in nested content
    return value


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def frame(kind, payload):
    return encode([VERSION, kind, payload])


def digest(kind, payload):
    return hashlib.sha256(frame(kind, payload)).hexdigest()


def member(day, proposal):
    required = {"title", "target", "proposed"}
    allowed = required | {"change_type", "current", "evidence", "risk", "confidence",
                          "recommended_mode", "approval_required"}
    require(type(proposal) is dict and required <= proposal.keys() <= allowed)
    require(all(type(proposal[k]) is str and proposal[k].strip() for k in required))
    require(proposal.get("approval_required", True) is True)
    return digest("member", [day, proposal])


def verify(raw, role, key):
    envelope = decode(raw)
    require(type(envelope) is dict and envelope.keys() == {"body", "mac"})
    body, mac = envelope["body"], envelope["mac"]
    require(type(body) is dict and type(mac) is str and mac.isascii())
    expected = hmac.digest(key, frame(role, body), "sha256").hex()
    require(hmac.compare_digest(expected, mac))
    return body


def advance(prior, raw, receipts, publisher, reviewer):
    body = verify(raw, "manifest", publisher)
    require(body.keys() == {"day", "attempt", "parent", "proposals", "decisions"})
    day, attempt = body["day"], body["attempt"]
    require(type(day) is str and date.fromisoformat(day).isoformat() == day)
    require(type(attempt) is int and attempt == prior["attempt"] + 1)
    require(body["parent"] == prior["head"] and day == prior.get("day", day))
    require(type(body["proposals"]) is list)
    members = [member(day, p) for p in body["proposals"]]
    require(len(set(members)) == len(members))
    manifest = digest("manifest", body)
    evidence = {}
    for receipt in receipts:
        decision = verify(receipt, "decision", reviewer)
        require(decision.keys() == {"previous", "manifest", "member", "action"})
        key = decision["member"]
        require(type(key) is str and key in prior["members"] and key in members)
        require(key not in evidence and decision["action"] == "APPROVE")
        require(decision["previous"] == prior["head"] and
                decision["manifest"] == prior["manifest"])
        evidence[key] = digest("decision", decision)
    require(body["decisions"] == evidence)
    # Evidence is informational. No approval, implementation or release is inherited.
    return dict(day=day, attempt=attempt, manifest=manifest, members=members,
                pending=members, prior_evidence=evidence,
                head=digest("transition", [manifest, evidence]))


def transition(path, expected, publisher, reviewer, raw=None, receipts=()):
    """Read pinned projection or append exactly one authenticated transition.

    Replay the short daily chain under the owner lock. Each row is its own
    complete pointer and projection, so a crash cannot expose half an update.
    """
    require(all(type(k) is bytes and len(k) == 32 for k in (publisher, reviewer)))
    require(publisher != reviewer and type(receipts) is tuple)
    require(raw is not None or not receipts)
    with guard.exclusive_state(), closing(sqlite3.connect(path)) as db:
        require(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete")
        db.execute("PRAGMA synchronous=FULL")
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS chain "
                       "(attempt INTEGER PRIMARY KEY, packet BLOB, projection BLOB)")
            state = dict(head=EMPTY, attempt=0, members=[])
            for number, packet, projection in db.execute(
                    "SELECT attempt, packet, projection FROM chain ORDER BY attempt"):
                manifest, decisions = decode(packet)
                require(type(decisions) is list)
                state = advance(state, encode(manifest), map(encode, decisions),
                                publisher, reviewer)
                require(number == state["attempt"] and encode(state) == projection)
            require(state["head"] == expected)
            if raw is not None:
                state = advance(state, raw, receipts, publisher, reviewer)
                packet = encode([decode(raw), [decode(r) for r in receipts]])
                db.execute("INSERT INTO chain VALUES (?, ?, ?)",
                           (state["attempt"], packet, encode(state)))
        return state
