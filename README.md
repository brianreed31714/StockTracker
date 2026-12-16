# StockTracker

Daily performance delivery is owned by the report-only Windows task
`TradingOps Daily Paper EOD` at 4 PM Pacific, including weekends. It combines
StockTracker, CryptoTracker and the ZPTA sleeve using a single dated receipt.
The legacy in-engine performance push is disabled to prevent an overlapping
notification. Research/model-review generation remains independent.

The standalone StockTracker paper close candidate is inactive. It has no
sender or scheduler. Use a read-only transaction on the StockTracker ledger,
the broker's dated regular session including any early close, and fresh
paper orders and positions with `stock_snapshot.collect`. Pass that result
to `stock_close.render`. Only the ten configured equities and ETFs can
affect momentum totals. Shadow activity is shown separately. The ledger
must belong exclusively to the momentum executor. Historical position
attribution cannot be inferred from a shared account.

Before an approved handoff, reconcile existing receipts and pending attempts,
validate the exact final text and call `reserve` with a persistent shared
directory and current aware timestamp. Keep the dated lock on any uncertain
outcome. A lock proves reservation only. Confirm the destination separately.
The window ends ten minutes after the calendar close. Do not activate a
second sender alongside existing delivery. CI, review, release approval
and a coordinated cutover are still required.

Paper-only multi-asset momentum research system, geo/oil feed, shadow
research models, review pipeline, supervisor and read-only dashboard.

**Canonical infrastructure contract:** [registry](infrastructure/registry.json)
and [architecture / operations guide](infrastructure/OPERATIONS.md).

The tracked configuration currently uses `momentum_trader_v1_9_zpta_shadow.py`
as a **fallback**; a Windows runtime observation on October 18, 2026
showed `momentum_trader_v1_10_runtime_audit.py`. Neither fact replaces the
local `deploy/state/active_release.json` and read-only process inspection
for the currently active version.

Research resources:
- [Project context](STOCKTRACKER_CONTEXT.md)
- [Agentic setup](AGENTIC_SETUP.md)

Paper-only protection: `PAPER_ONLY = True` and
`TradingClient(..., paper=True)`. ZPTA and leverage sleeves remain shadow
research unless explicitly redesigned and approved.

From the Windows repository folder, after an explicit clean fast-forward:

```powershell
python -m infrastructure.registry_contract --local-safety
python -m infrastructure.runtime_inventory --write-local
```

Green GitHub Actions validate code and contracts, not the actual Windows
runtime. Avoid restarting a healthy trader to repair an auxiliary feed.

### Execution coverage for the inactive standalone candidate

Supply collect with executions= containing the complete regular-session paper
FILL activity page (limit 100). Missing or full pages fail closed. The order
list must cover the same fills. Canceled partials and incomplete groups stop
collection. Each order must have one ledger row with the exact broker final
timestamp, quantity and average. Component executions have distinct timestamps.
Their summed quantity must match exactly and their weighted average must be
within half a unit at six decimals of the final order average. A discrepancy
is a coverage failure, never a historical correction. The close report counts
orders, labels gross P&L and does not infer dated fees, net return or inactivity.
Reconcile existing sender ownership, dated locks and receipts before any
separately approved activation. Never release an uncertain reservation.
