# STOCK-38 • Paper trend replay

Run from the project root on a consistent private snapshot after paper processing.

    python trend_shadow.py momentum_trader.sqlite3 ../stock-trend-run1

Supply the configured database if different. SQLite opens read-only. EMA periods
are 9/21/50 on 5 and 15 minute decision samples. Carry observations across
sessions up to four days. Closed-market samples can contain stale prices.
Time is Unix seconds. GATE rows describe the buy funnel separately from model
decisions. Use complete long-only fill history. Round trips sum sell proceeds
less buy costs, before fees, including partial exits. Opening orders are linked
by broker order ID to fills and by symbol and quoted price to the latest BUY
within 120 seconds before submission. This second match is approximate.
Multi-entry and unmatched round trips are UNKNOWN. Missing opening inventory
aborts the report. Open positions have no realized outcome.

## Reading the study

This standalone replay imports no trading code. Run again with a fresh private
output directory to update. Do not publish raw data. Discard incomplete runs
without summary.json. Test with python -m unittest test_trend_shadow.

events.jsonl contains decisions and entry filter labels. The final observed
price of each completed time bucket updates each EMA, seeded with the first
sample. Empty buckets are skipped. These are sampled closes, not exchange bars.
Spread is 100 × (fast / slow − 1), expansion is its signed change in percentage
points and persistence is the bullish fraction of the last ten sampled closes.
The long EMA determines warm-up. KEEP requires fast above slow on both horizons.
SKIP includes ties. UNKNOWN means unavailable history or linkage. Labels on exits
are diagnostic only. Rejections do not receive invented fills.

In summary.json compare ALL with FILTERED (KEEP plus UNKNOWN). SKIP wins are
missed winners and SKIP losses are avoided losses. Check UNKNOWN coverage first.
Drawdown is peak-to-trough closed P&L in dollars from zero, excluding open risk.
This holds sizes and exits fixed, without replacement trades or capital reuse.
It is a retrospective sensitivity check, not a simulated portfolio or forecast.
