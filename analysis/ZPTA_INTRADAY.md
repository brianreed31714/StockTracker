# ZPTA intraday shadow replay

Offline only. Keep the existing sleeve unchanged. No orders, provider calls, scheduling or notification hooks.

Supply replay(calendar, bars) with ordered aware broker open/close pairs (exclude holidays) and a map keyed by completed half-hour end. Require ZPTA, verified true, start, end, received, quote_time, open, high, low, close, volume, bid and ask. A normal day has 14 capture points but 13 completed intervals. Reject unverified delayed reference bars. The implementation needs verified paired bars and quotes before forward evaluation.

Each rule has one independent simulated entry per session at most. The baseline is a price breakout above the first completed bar high. 01 adds relative volume. 02 tests momentum with a trailing stop based on completed closes. 03 requires a breach and recovery of prior support. 04 compares the same 01 entry with a single 3% target or 40/30/30 tranches at 3/5/10%. 05 uses prior sessions to screen the first held interval for positive mean direction, typical range above modeled round-trip slippage, and adequate relative volume. Defaults are exploratory.

Signals act only at a later observation. The scheduled end exit is a quote benchmark, never an assertion of a closing fill. Gross uses bid and ask. Net adds adverse slippage each way. Participation uses observed interval volume as a proxy, without order book depth. Unresolved trades stay separate. Return and peak drawdown compound equal fractional exposure on closed examples only. Reject promotion with unresolved exits, insufficient paired observations, or missing spread evidence. These series cannot be added across overlapping variants.

Replay from the same ordered input on restart. stock_eod(day, events, capture, rebound, overlay) accepts a day-bound capture reader, the frozen daily record, and a day-bound overlay reader. Missing components stay unknown. Do not backdate the after-17 ET daily freeze into a close+10 report. This returns data for review only. No connection to the active sender.

Run python -m unittest discover -s tests -p "test_zpta_*.py" from the repository root. All example bars in tests are fixtures.
