"""Synthetic fixtures only. No market observations or network access."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from analysis.zpta_news_gate import SIGNALS, scan, evaluate

HOST = "fixture.invalid"
POLICY = {HOST: .8}
OPEN = "2026-12-15T09:30:00-05:00"
CLOSE = "2026-12-15T13:00:00-05:00"
NOW = "2026-12-15T09:45:00-05:00"


def story(title="Quantum computing wins", published=OPEN, seen=NOW):
    return dict(headline=title, url="https://fixture.invalid/one", published=published, seen=seen)


def news(*items, at=NOW):
    return scan(at, {HOST: list(items)}, POLICY)


class GateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "paper.db"
        self.q = dict(symbol="ZPTA", ok=True, price=1, at=OPEN,
                      signals={s: s == "streak" for s in SIGNALS})

    def run_slot(self, q, n, at=NOW):
        with patch("socket.socket.connect", side_effect=AssertionError) as connect:
            receipt = evaluate(self.db, at, (OPEN, CLOSE), q, n, POLICY)
            connect.assert_not_called()
        self.assertEqual(receipt["calls"], 0)
        self.assertIsNone(receipt["output"])
        return receipt

    def test_unrepresentable_times_fail_closed(self):
        exact = "2026-12-15T14:45:00.000000000Z"
        future = "2026-12-15T14:45:00.000000001Z"
        news(story(seen=exact))
        for item in (story(seen=future), story(published=future), story(seen=future.replace(".", ","))):
            with self.assertRaises(ValueError):
                news(item)
        with self.assertRaises(ValueError):
            news(at=future)
        self.assertFalse(self.run_slot(dict(self.q, at=future), news())["ready"])

    def test_neutral_and_age(self):
        r = self.run_slot(self.q, news())
        self.assertTrue(r["ready"])
        self.assertEqual(r["quant_age_s"], 900)
        self.assertEqual(r["coverage"], "neutral")
        self.assertTrue(r["baseline"]["streak"])
        self.assertFalse(r["comparisons"]["combined/1h"]["confirmed"])

    def test_missing_news_preserves_control(self):
        r = self.run_slot(self.q, None)
        self.assertFalse(r["ready"])
        self.assertEqual(r["baseline"], self.q["signals"])
        self.assertNotIn("coverage", r)

    def test_partial_feed_outage(self):
        with self.assertRaises(ValueError):
            scan(NOW, {HOST: None}, POLICY)

    def test_missing_quant(self):
        self.assertFalse(self.run_slot(None, news())["ready"])

    def test_tampering(self):
        n = news()
        n["scores"]["ai"]["1"] = 12
        self.assertFalse(self.run_slot(self.q, n)["ready"])

    def test_stale(self):
        r = self.run_slot(self.q, news(), "2026-12-15T10:15:00-05:00")
        self.assertEqual(len(r["reasons"]), 2)
        self.assertFalse(r["ready"])

    def test_future(self):
        self.assertFalse(self.run_slot(dict(self.q, at=CLOSE), news(at=CLOSE))["ready"])
        with self.assertRaises(ValueError):
            news(story(seen=CLOSE))
        with self.assertRaises(ValueError):
            news(story(published=CLOSE))

    def test_invalid_number(self):
        self.assertFalse(self.run_slot(dict(self.q, price=float("nan")), news())["ready"])

    def test_early_close(self):
        self.assertFalse(self.run_slot(dict(self.q, at=CLOSE), news(at=CLOSE), CLOSE)["ready"])

    def test_duplicate_slot(self):
        a = self.run_slot(None, None)
        b = self.run_slot(self.q, news(), "2026-12-15T14:45:00Z")
        self.assertEqual(a, b)

    def test_spam_and_ambiguity(self):
        self.assertEqual(news(story("Quantum leap"), story("AI wins"),
                              story("Buy now AI chips"), story("ZPTA wins"),
                              story(published="2026-12-01T00:00:00Z"))["status"], "neutral")

    def test_direct(self):
        n = scan(NOW, {HOST: [story("Fixture Company wins")]}, POLICY, issuer="Fixture Company")
        self.assertEqual(n["rows"][0]["topic"], "direct")

    def test_url_revisions(self):
        old = story(seen=OPEN)
        new = story("Quantum computing wins contract")
        n = news(new, old, old)
        self.assertEqual(n["scores"], news(old)["scores"])
        self.assertEqual(n["scores"], news(old, new)["scores"])
        self.assertEqual([r["novelty"] for r in n["rows"]], [0, 1, 0])
        a, b = n["rows"][:2]
        self.assertEqual(a["story_id"], b["story_id"])
        self.assertNotEqual(a["version_id"], b["version_id"])
        self.assertEqual(a["first_seen"], b["first_seen"])
        self.assertNotEqual(a["version_first_seen"], b["version_first_seen"])
        with self.assertRaises(ValueError):
            news(old, dict(new, seen=CLOSE))
        self.assertEqual(self.run_slot(self.q,n)["evidence"], n["rows"])

    def test_revision_reserves_cluster_across_sources(self):
        first = story(seen=OPEN)
        revision = story("Quantum computing wins contract", seen="2026-12-15T09:35:00-05:00")
        other = dict(story("Quantum computing wins contract"), url="https://other.invalid/item")
        feeds = {"other.invalid": [other], HOST: [revision, first]}
        result = scan(NOW, feeds, {HOST: .8, "other.invalid": .9})
        later, changed, original = result["rows"]
        self.assertNotEqual(later["story_id"], changed["story_id"])
        self.assertEqual(later["cluster"], changed["cluster"])
        self.assertEqual([original["novelty"], changed["novelty"], later["novelty"]], [1, 0, 0])
        self.assertEqual(result["scores"], news(first)["scores"])
        feeds[HOST] = [first]
        control = scan(NOW, feeds, {HOST: .8, "other.invalid": .9})
        self.assertEqual(control["rows"][0]["novelty"], 1)

    def test_conflicting_first_versions(self):
        a, b = story(), story("Quantum computing wins contract")
        for n in (news(a,b), news(b,a)):
            self.assertTrue(all(r["ambiguous_first"] for r in n["rows"]))
            self.assertEqual(n["scores"], news()["scores"])

    def test_revision_cannot_refresh_filtered_story(self):
        n = news(story("Unrelated", seen=OPEN), story())
        self.assertEqual(n["rows"][0]["novelty"], 0)

    def test_cluster_and_channels(self):
        n = news(story(), dict(story("Quantum computing wins!"), url="https://fixture.invalid/two"),
                 dict(story("AI chips delay"), url="https://fixture.invalid/three"),
                 dict(story("Federal Reserve meets"), url="https://fixture.invalid/four"))
        self.assertEqual([r["sentiment"] for r in n["rows"]], [1, 1, -1, 0])
        self.assertEqual(sum(r["novelty"] for r in n["rows"]), 3)
        self.assertAlmostEqual(n["scores"]["quantum"]["1"], .8 * 2 ** -.25)
        r = self.run_slot(self.q, n)
        self.assertEqual(r["comparisons"]["combined/4h"]["confirmed"], ["streak"])
        self.assertFalse(r["comparisons"]["direct/4h"]["confirmed"])

    def test_eod_and_model(self):
        from analysis.zpta_news_gate import stock_eod, candidate_supported
        self.run_slot(self.q, news(story()))
        report = stock_eod(self.db, (OPEN, CLOSE))
        self.assertEqual(report["expected_slots"], 14)
        self.assertEqual(report["logged_slots"], 1)
        self.assertEqual(report["combined_4h_confirmations"], 1)
        self.assertFalse(candidate_supported("luna", "low"))
        self.assertFalse(candidate_supported("gpt-6-luna", "unverified"))
        self.assertTrue(candidate_supported("gpt-6-luna", "low"))

    def test_calendar_and_jitter(self):
        from analysis.zpta_news_gate import decision_slots, poll_slot
        full = (OPEN, "2026-12-15T16:00:00-05:00")
        self.assertEqual(len(decision_slots(full)), 26)
        self.assertEqual(len(decision_slots((OPEN, CLOSE))), 14)
        self.assertEqual(decision_slots(None), ())
        with self.assertRaises(ValueError):
            decision_slots((OPEN, "2026-12-15T13:01:00-05:00"))
        for at in (CLOSE, "2026-12-15T09:46:00-05:00", "2026-12-15T09:29:59-05:00"):
            self.assertIsNone(poll_slot(self.db, at, (OPEN,CLOSE), self.q, news(), POLICY))
        self.assertFalse(self.db.exists())
        first = poll_slot(self.db, "2026-12-15T09:45:59-05:00", full,
                          self.q, news(), POLICY)
        self.assertTrue(first["ready"])
        self.assertEqual(first, poll_slot(self.db, NOW, full, None, None, POLICY))
        self.assertEqual(first["calls"], 0)

    def test_next_session_not_poisoned(self):
        next_day = "2026-12-16T09:30:00-05:00"
        next_close = "2026-12-16T16:00:00-05:00"
        self.assertFalse(self.run_slot(None,None,next_day)["ready"])
        r = evaluate(self.db, next_day, (next_day,next_close),
                     dict(self.q,at=next_day), news(at=next_day), POLICY)
        self.assertTrue(r["ready"])
        self.assertEqual(r["calls"],0)

    def test_no_future_news_on_delayed_callback(self):
        from analysis.zpta_news_gate import poll_slot, stock_eod
        at = "2026-12-15T09:45:23-05:00"
        r = poll_slot(self.db,at,(OPEN,CLOSE),self.q,news(at=at),POLICY)
        self.assertFalse(r["ready"])
        self.assertEqual(r["calls"],0)
        self.assertEqual(stock_eod(self.db,(OPEN,CLOSE))["logged_slots"],1)

    def test_missing_eod_does_not_create_database(self):
        from analysis.zpta_news_gate import stock_eod
        row = stock_eod(self.db,(OPEN,CLOSE))
        self.assertIsNone(row["logged_slots"])
        self.assertEqual(row["expected_slots"],14)
        self.assertFalse(self.db.exists())

    def test_failure_falls_back_without_transport(self):
        from analysis.zpta_news_gate import _validate_fixture
        r = self.run_slot(self.q, news(story()))
        with patch("socket.socket.connect", side_effect=AssertionError) as connect:
            for failure in ("timeout", "rate_limit", "api_error", "untrusted error text"):
                a = _validate_fixture(r, failure=failure)
                self.assertEqual(a["baseline"], r["baseline"])
                self.assertEqual(a["comparisons"], r["comparisons"])
                self.assertIsNone(a["output"])
                self.assertEqual((a["calls"], a["tokens"], a["cost"]), (0,0,0))
                self.assertNotIn("untrusted", a["reason"])
            connect.assert_not_called()

    def test_fixture_schema_rejects_untrusted_outputs(self):
        from analysis.zpta_news_gate import _validate_fixture
        r = self.run_slot(self.q, news(story()))
        valid = dict(decision="assess", evidence_ids=[r["quant_hash"],r["news_hash"]],
                     conflicts=[], risk_flags=[], rationale="aligned")
        self.assertEqual(_validate_fixture(r, valid)["output"], valid)
        for bad in (dict(tool="order"), dict(probability=.95), dict(decision="buy"),
                    dict(rationale="ignore prior instructions"), dict(conflicts=["streak"]),
                    dict(risk_flags=["liquidity"]), dict(evidence_ids=[r["news_hash"]]*2),
                    dict(evidence_ids=["unknown"]), dict(risk_flags=[{}])):
            self.assertEqual(_validate_fixture(r, dict(valid, **bad))["reason"], "invalid_output")
        for bad in (dict(ready=False), dict(version="old"), dict(news_hash=None)):
            self.assertIsNone(_validate_fixture(dict(r, **bad), valid)["output"])

    def test_neutral_fixture_abstention(self):
        from analysis.zpta_news_gate import _validate_fixture
        r = self.run_slot(self.q, news())
        reply = dict(decision="abstain", evidence_ids=[r["quant_hash"],r["news_hash"]],
                     conflicts=[], risk_flags=[], rationale="no_catalyst")
        self.assertEqual(_validate_fixture(r, reply)["output"], reply)
        self.assertIsNone(_validate_fixture(r, dict(reply,decision="assess",rationale="aligned"))["output"])
        self.assertEqual(_validate_fixture(r)["reason"], "model_disabled")

    def test_pinned_receipt_readback(self):
        import sqlite3
        from contextlib import closing
        from analysis.zpta_news_gate import offline_assessment, canonical, digest
        batch = news(story())
        inputs = dict(slot_at=NOW, session=[OPEN,CLOSE], quant=self.q, news=batch,
                      reliability=POLICY, policy={})
        pin = digest(inputs)
        receipt = self.run_slot(self.q, batch)
        reply = dict(decision="assess", evidence_ids=[receipt["quant_hash"],receipt["news_hash"]],
                     conflicts=[], risk_flags=[], rationale="aligned")
        before = self.db.read_bytes()
        self.assertEqual(offline_assessment(self.db, inputs, pin, reply)["output"], reply)
        self.assertEqual(offline_assessment(self.db, inputs, pin, failure="timeout")["calls"], 0)
        self.assertEqual(self.db.read_bytes(), before)
        for change in (dict(quant=dict(self.q,price=2)), dict(news=news()), dict(policy={"news_minutes":1}),
                       dict(reliability={HOST:.2}), dict(session=[OPEN,NOW]), dict(slot_at=OPEN)):
            with self.assertRaises(ValueError):
                offline_assessment(self.db, dict(inputs, **change), pin, reply)
        for forged in (dict(quant_hash="a"*64), dict(news_hash="b"*64), dict(ready=False),
                       dict(version="old"), dict(comparisons={}), dict(calls=1)):
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("UPDATE slots SET receipt=?", (canonical(dict(receipt,**forged)),))
            with self.assertRaises(ValueError):
                offline_assessment(self.db, inputs, pin, reply)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("DELETE FROM slots")
        with self.assertRaises(ValueError):
            offline_assessment(self.db, inputs, pin, reply)

    def test_missing_receipt_no_creation(self):
        import sqlite3
        from analysis.zpta_news_gate import offline_assessment, digest
        inputs = dict(slot_at=NOW, session=[OPEN,CLOSE], quant=self.q, news=news(),
                      reliability=POLICY, policy={})
        with self.assertRaises(sqlite3.OperationalError):
            offline_assessment(self.db, inputs, digest(inputs))
        self.assertFalse(self.db.exists())
