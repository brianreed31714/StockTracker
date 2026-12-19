# STOCK-28 paper execution audit

This is an offline audit. Use a read-only transaction for funnel evidence and
a separate disposable SQLite database for session replay. Never point the
replay at a trading database. The installed order path is unchanged.

## Reading the counters

One raw crossing row means that the score met the threshold at one observation.
The engine resets its confirmation count on confirmation and process restart.
An uninterrupted qualifying score may therefore produce several sequences.
Neither a count of first confirmations nor a count of terminal rows identifies
unique crossing episodes. A risk sale can bypass the score threshold entirely.
Classify a local block using attempted and accepted flags even if the producer
labels its disposition ORDER_REJECTED. Submission failure does not prove a
broker rejection.

## Prospective identity requirements

1. Generate one decision ID before evaluating a symbol. Persist that same ID
   with the method version, process identity, session, score, observation time,
   position state and dashboard snapshot time. Start an episode only on an
   observed false-to-true transition for the same symbol, side and method.
   After a gap or restart mark the preceding state unknown until re-established.
   Keep confirmation ordinal and episode identity separate.
2. Link the gate outcome and attempt ID to that decision. Before submitting,
   atomically persist the unique client order ID, side, intent and actual
   rounded requested dollars or exact shares. A local block has no submission.
   Bind the broker ID returned by that request. Never select the latest order
   by symbol and side.
3. A crash, timeout or missing response leaves an unresolved attempt. Prevent
   replay. Reconcile by exact client order ID against open and terminal orders,
   verify account scope, instrument, side and request, and bind exactly one
   matching result. Missing, duplicate or conflicting matches stay quarantined.
   Require explicit broker evidence for rejection, cancellation or expiry.
4. Preserve each execution ID, order ID, native timestamp, quantity, price and
   cumulative quantity. Within one transaction claim the ID, validate inventory,
   apply the effect and bind any realization to the sell execution and consumed
   basis. An identical replay has no effect. Conflicting payloads, missing
   partials, stale revisions and oversells block attribution. Never truncate
   a sale to available inventory. Preserve terminal partial cancellations
   separately until independently reconciled.
5. Use weighted-average cost. A buy adds actual quantity times execution price
   to cost. A reduction removes the sold proportion of cost, consuming the
   exact remaining cost on full close. Require verified opening inventory and
   cost, distinct additions, openings, reductions and closes, and agreement
   with closing positions. Do not infer a flat opening from absent rows.
   Roll up to one row per broker order for the existing invested-capital audit.
   Fees and net returns remain with the existing STOCK-1 reconciliation.

## Limits of this implementation

The offline session checker accepts complete filled orders only. Cumulative
quantities can validate totals even when reported execution times disagree.
The strict audit quarantines those sessions and emits no causal ledger.
The diagnostic does not establish order ownership, opening cost, chronology,
fees, session completeness, or realized returns. A quarantined session remains
blocked, including any earlier stored result. Treat the historical decision,
method, dashboard and realized links as unavailable wherever IDs are absent.
This document does not authorize schema changes, recovery submissions or
runtime activation.

Run the isolated checks from the repository root with
`python -B -m unittest discover -s tests -p test_execution_reconciliation.py`.
