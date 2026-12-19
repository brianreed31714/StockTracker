# STOCK-15 and STOCK-16 · Offline ZPTA-07/08 review

Run python -m unittest discover -s tests -p "test_zpta_*.py" on the isolated branch. The fixtures use invented examples only for testing. No sources, account access, paid services, runtime activation or orders are configured. The transport and spend ceilings are zero.

## Evidence boundary

Call scan with a timestamp, licensed point-in-time batches keyed by exact HTTPS host, and an independently approved host-to-reliability mapping. An approved collector must archive the original publication and actual first-seen instant, retain 72 hours of history, and pass None for incomplete coverage or outages. An empty list represents a verified successful scan only. No historical coverage is claimed. Source entitlements and costs remain unverified for publisher feeds, issuer releases and filings. Never infer issuer or industry from the symbol alone. Supply an issuer alias only after point-in-time identity review. Industry attribution requires separate business evidence. Scores use simple lexical rules and source weights, not calibrated probabilities. Token sets catch punctuation variants but cannot identify all syndicated rewrites or semantic negation.

Pass evaluate a private persistent SQLite path, a UTC-aligned quarter-hour, the externally verified exchange open and close timestamps, the latest valid observed quant snapshot and scan, and the same source policy. Preserve one database per study. The caller must enforce actual session dates and source provenance. No interpolation. TTLs default to 30 minutes for quant and 15 for news, inclusive. Open is inclusive and close exclusive. Repeated slots preserve the first receipt. Keep the SQLite log private. Never execute or forward headline strings or links as instructions.

The input-ready flag only assesses paired evidence. No model client exists. The candidate allowlist follows [the model description](https://developers.openai.com/api/docs/models/gpt-6-luna). Account capability, structured output validation, cost control and failure handling need separate approval and tests before any external call. The offline stock_eod function exposes source links, logged coverage and signal counts. Counts overlap. Do not infer fills or returns from them.

## Prospective evaluation still required

Freeze the 4h combined confirmation against identical Momentum controls as primary before collecting outcomes. Keep other windows and topic splits exploratory. Compare rank, event-only, and each of the five interaction families separately. Reserve the final chronological third with a next-session purge and apply Holm adjustment across secondary tests. Collect timestamped executable bid/ask, depth, fees and slippage before scoring 30-minute, close and next-session exits. Record skipped and unfillable signals, gap, loss rate, net expectancy and drawdown. No returns are attributed where evidence is missing. The news collection adapter, scheduler, independently verified evaluation labels and EOD integration remain outstanding.

## Offline cadence

poll_slot accepts a verified broker session pair, or None for a confirmed
holiday. A calendar outage must be reported separately, never classified as a
holiday. Use an isolated new receipt store for this version. The eligible
window is the first 60 seconds after each quarter-hour boundary, opening
inclusive and closing exclusive. Input ages are always measured at the
boundary. Late callbacks never backfill. A missed slot stays absent. Invalid
off-session requests do not reserve a future decision. An absent receipt
store reports unknown coverage without creating a database. No host timer or
network transport is enabled.

Version 3 groups observations by pinned host and canonical path within the supplied history. Only the earliest observed version can earn novelty, subject to cross-source word clustering. Conflicting versions tied at first observation receive no credit. Rows preserve story and version hashes and both first-seen times. Future observations invalidate the batch. Longer-term identity beyond supplied history remains unverified.

A revision that earns zero novelty still reserves its normalized word cluster. This prevents a later syndicated copy from earning fresh credit on a different host or path. It may also suppress an independent story that uses the same words. Treat that potential undercount as a limitation when comparing outcomes.

STOCK-16 offline fixture validation uses assessment-1. Only a current ready receipt from the deterministic evaluator is eligible. Both input hashes are required. The conservative assessment fixture requires the existing combined four-hour confirmation and no conflicts or risk flags. Neutral inputs allow abstention. This is a test policy, with no empirical calibration or trading authority. API failure fixtures retain controls and produce no model outcome. No network call, retry, prompt or model activation is implemented. Keep simulated outputs out of the version 3 receipt store.

For offline fixture assessment, supply a separately trusted SHA-256 digest of the canonical slot, session, quantitative snapshot, complete scan, reliability map and policy. The evaluator recomputes both feature hashes and the receipt, then compares it byte for byte with the one matching row opened read-only. A missing or modified receipt fails before response validation. A digest generated alongside untrusted data cannot prove provenance. No authenticated provider binding or immutable production store exists here. Both remain prerequisites before any activation.
