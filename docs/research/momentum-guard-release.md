# Paper momentum safeguards and trial protocol

STOCK-39 covers the registered v1.10 engine and its v1.9 fallback. Keep the
Windows account in paper mode. No new order route, threshold change, live
credentials or change to NVDL authorization is part of this release.

## Execution

The regular scan uses completed minute bars, with the newest bar no older
than two clock minutes at collection. Repeated bars cannot add confirmations.
A gap starts a new sequence. Entry checks refresh closed orders, the current
book and session state. A pending order, unavailable fill history or quantity
mismatch blocks entries. Compare the local fills table with paper positions
before investigating a blocked entry. Never clear the ledger to bypass it.

Normal trailing highs persist in the private SQLite table momentum_peaks.
The latest entry fill ID and the remaining quantity must match. A new entry
starts with a new peak. Missing identity does not restore a historical high.
Only observed prices after adoption can be persisted. This cannot reconstruct
a peak missed during an outage. Sales require an available long, no pending
order for the symbol, and an open session. Stops are sampled, not guaranteed.

## Local research

The generic warmup samples only held symbols. The opening observations never
submit orders or change the regular stop. NVDL keeps its own separate loop.
The first version of each observed bar is kept in momentum_trials_v1.
The daily review writes momentum_shadow_trials and paper_exit_attribution in
its local performance_input.json. Do not publish the SQLite tables or IDs.
Use an external STOCKTRACKER_RUNTIME_ROOT and review publication settings.

- Count the first confirmed flat buy per symbol and date with synchronized
  SPY, available allocation and 14 consecutive true ranges from completed
  session bars. Use the next minute close as the entry observation and the
  exact mark 30 minutes later. Missing marks are unresolved. These are
  individual opportunities, not a portfolio simulation or fill prediction.
- Compare the baseline with rising 15-minute SPY, positive 5-minute stock
  momentum and 15-minute outperformance. SPY itself only needs rising momentum.
  Compare sizing at 1% of available allocation per two ATRs, capped at the
  baseline, and separately cap the predefined overlapping growth and index
  basket at half the exposure ceiling. The basket is a proxy for correlation.
  Include cash and SPY with the same timing. Test 0, 5 and 10 bp per side.
- Compare a last observed sale in the final five minutes with the first regular
  mark after warmup and a shadow sale one bar after an opening stop or take.
  Charge 5 bp per sale. Require the same holding on adjacent calendar dates,
  a 09:30 Eastern first bar, and continuous opening observations. Exclude
  weekends, holidays and incomplete paths. No forced liquidation.
- Keep the first 20 observed dates for initial collection, two forward
  windows of five dates and a final ten-date holdout. The rules are fixed
  before collection. The holdout aggregate remains absent until date 40.
  Check missing dates and sample dependence before interpreting any result.
  Require independent review of paired returns, drawdown, turnover, missed
  winners and cost sensitivity on sufficient data. No automatic promotion.

## Release and recovery

Run the four unittest discovery suites from the repository root (root,
tests, research and infrastructure), then python -m infrastructure.registry_contract
--local-safety. Validate the exact release request with validate_request in
stocktracker_deployment_agent. The agent replaces the active manifest, so the
request includes the existing feed and dashboard alongside the paper trader.
CI, a queued request and host activation are separate events.

Verify processed_requests.json, active_release.json, startup hashes, process
identity, regular decision timestamps, shadow observations and dated EOD
evidence on the Windows host. A stale status branch cannot verify activation.
If recovery is necessary, preserve the database, reconcile outstanding paper
orders, revert the release changes via review and issue a new pinned request
for the restored source. A previous manifest alone cannot restore overwritten
files. Leave historical requests immutable.
