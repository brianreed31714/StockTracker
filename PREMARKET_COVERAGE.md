# STOCK-4 premarket evidence

This candidate changes source only. The review does not authorize activation. No migration is required. The existing Alpaca calendar client requests a 14-day lookback and caches a confirmed session pair in memory for that date. Missing, failed or unordered results withhold the adjustment. Old rows have no timing evidence and cannot enable a directional adjustment.

| Consumer | Required inputs | If unavailable |
| --- | --- | --- |
| Directional premarket contribution to final_score | SPY, QQQ and XLF last completed minute and prior daily close for gaps, two or more SPY bars for observed change, and a 15-minute ^VIX change with a contiguous timestamp trail | Retain the provisional score and reasons for diagnosis. Apply zero adjustment even for directional labels. |
| Five-symbol premarket report | SPY, QQQ, XLF, FAS and FAZ reported separately | Missing volume, price and changes are null. Bar count describes returned rows. A 0 count does not establish no trades. |
| Per-symbol momentum | Six or sixteen consecutive one-minute observations for the respective 5- or 15-minute interval | Null for insufficient or discontinuous samples. A measured flat move remains zero. |
| Market regime shadow | Existing daily SPY/QQQ trend and volatility calculation | Separate from premarket availability. No change to regime or risk handling. |
| Financial leverage shadow | Intraday XLF, FAS and FAZ snapshots | Existing incomplete-snapshot suppression remains. FAS/FAZ do not enter the premarket bias. |
| ZPTA | Its own specialist and trade-bar threshold | No inference from these symbols and no change to the specialist. |

## Timing and audit

Proposed conservative assumptions for review apply at assessment time. Use only completed session minutes from 04:00 Eastern. The latest bar must start at least 60 and less than 360 seconds before generation. Require the daily close to match the preceding session from the calendar, including across holidays. Reload compares the recorded prior dates to that calendar again. Reject an old offset once a newer configured slot falls due. At the regular open only the final slot can contribute, through the configured context window. This is a frozen premarket reference, not an intraday price.

The primary VIX series must have sixteen consecutive completed minute starts before 09:25 Eastern within the same session and freshness bounds. At 09:29:59 a 09:24 start is 359 seconds old and qualifies. A 09:23 start is stale. A 09:25 start is inside the dissemination gap and excluded. This assumes start-labelled minutes and does not attest provider timing. Delayed, forming or previous-day series can suppress the contribution. The proxy lacks a verified timestamp trail and cannot qualify. Regular intraday VIX and risk calculations are unchanged.

The existing reasons_json stores a V2 marker with prior dates, coverage states, first closes and minute endpoints, VIX source and 16 timestamped prices, plus the generation status. No response bodies or exception text are persisted. AVAILABLE refers to the bias inputs only. INCOMPLETE covers missing evidence, ERROR covers provider or validation failures, and STALE covers timing violations. Reconstruct SPY and VIX changes on generation and reload before checking score. The final SPY price is in the child row. Legacy evidence is insufficient. CSV blanks and JSON nulls represent missing measurements. The marker supports consistency checks, not authentication. Absence of bars cannot distinguish entitlement, session filtering, sparse exchange activity or missing prints.

Run `python -B -m unittest test_premarket_coverage` with tzdata installed. The tests compile selected functions from the reviewed file and use temporary files, SQLite in memory and stub providers. They do not exercise a running trader, installed configuration or actual feed.
