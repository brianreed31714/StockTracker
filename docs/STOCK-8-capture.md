# STOCK-8  |  ZPTA half-hour paper capture

This research utility runs independently of the trader, report dispatch and scheduler. It cannot send orders or notifications. CI, independent review and release authorization are required before scheduling it.

After approval, provide ALPACA_API_KEY and ALPACA_SECRET_KEY for paper research through the host environment. Set a dedicated absolute SQLite path on local durable storage outside the repository and the trading ledger. From the repository root invoke the following once at each Eastern half hour from 09:30 to 16:00 inclusive. A retry during the first two minutes is safe.

    python -m research.zpta_capture --poll PATH_TO_RESEARCH_DB

The paper US equity calendar is a session proxy for OTC. Verify any venue exception before interpreting the counts. Early closes shorten the schedule and holidays have zero slots. An inaccessible calendar yields a nonzero failure and unknown coverage if no prior successful calendar lookup exists. The opening boundary permits only a print at 09:30:00. All other slots use the last trade at or before the boundary since the open. Trades over five minutes old are stale and invalid. Quotes over one minute old are flagged separately. Valid means a fresh observed trade only. It does not imply executability, eligibility, or a verified quote. Feed latency can leave a boundary empty.

SQLite uses a transaction and unique slot key. First completed attempt wins, including provider failures. Following a crash an uncommitted slot can be retried in its two-minute window. Missed slots remain gaps. The frozen per-session calendar rejects changes. UTC and Eastern timestamps distinguish schedule, provider event and collection. Missing bars can have an indicative Yahoo 30-minute reference only when returned for the precise prior interval. Delayed references never count toward valid captures and never supply trade prices. The raw JSON payload is in snapshots.payload.

Read the StockTracker-only EOD sidecar with the following command or import stock_eod(path, day) using a Path and a date. It makes no network calls and never sends a second message. The standalone sender still requires separate integration review.

    python -m research.zpta_capture --stock-eod PATH_TO_RESEARCH_DB --day 2026-12-15

To test access without storing anything, use a completed day.

    python -m research.zpta_capture --probe 2026-12-15
    python -m unittest discover -s tests -p "test_zpta_*.py"

The December 15 closing probe found 14 scheduled slots. Identity matched ZPTA OTC. Trades, quotes and bars each returned HTTP 403. A Yahoo delayed 15:30 Eastern bar was available but counted as invalid. No prospective session was observed by the probe. Require provider entitlement and independent review of the first actual session before considering capture verified.
