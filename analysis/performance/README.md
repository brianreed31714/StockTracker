# StockTracker paper performance

For the isolated runtime use `sanitized_latest.json` and dated files under
`sanitized_daily/`. The older `latest.json` and `latest.md` accompany historical
row-level evidence. Always check review dates before combining sources.

From the repository root run `python -m research.paper_performance` for an
offline JSON report. It aggregates published dates only, weights wins by
close count, and divides realized P&L by sold cost only where both are
available. Realized drawdown excludes open positions. Account changes have
a separate observation window and unverified cash flows.

The independent signal study uses one first flat signal per symbol per date
at each threshold and confirmation setting. It enters at the next observed
scan (30–90 seconds later) and marks at the first observation 30–32 minutes
after entry. Missing paths stay unresolved. Costs are sensitivity assumptions
in basis points per side. The missed-buy study instead uses the original gate
price observation and excludes 15-minute episodes with accepted orders.
Neither study replicates fills, exits, available capital or portfolio returns.

See [runtime isolation and publication settings](../../RUNTIME_REPORT_MIGRATION.md).
