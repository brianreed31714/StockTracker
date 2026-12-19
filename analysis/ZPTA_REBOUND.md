# ZPTA-06 offline study and proposed forward protocol

Run `python -m analysis.zpta_rebound path/to/input.csv > report.json`
with an ascending complete session series. Verify the calendar, symbol, venue, adjustment
history and source independently before interpretation. The reader checks schema,
ordering, weekday, numeric validity and bar consistency. A missing trading day can
still make consecutive rows misleading. The report records the SHA-256 of the exact bytes.

All historical variants are exploratory. The first eligible row starts with a streak
of zero before classification. A low at or below the prior window minimum times
one plus the band qualifies. Each failure resets the streak. Only strict breaks
closing back at or above the prior low count as reclaims. Zero range fails the
close-location filter. A/B/C/D/E20/E30 and the reference are defined in PRIMARY.
B also requires location at least .75. Group simultaneous flags by day for a
single hypothetical next-session exposure. Do not sum correlated returns.

All returns are percent. cc includes the overnight gap. oc is the next session
open-to-close print move. Net stresses subtract fixed round-trip percentage points.
Low versus open is a print diagnostic only. Spreads, depth, partial fills and
actual adverse excursion remain unknown. The absolute 5% gap filter is retrospective
and cannot justify an entry at that same open. The volume screen uses the prior
five-session median. The first 70% vs remaining sessions comparison drops any
boundary-crossing pair and is not an untouched validation set. Matches are earlier
nonqualifying same-weekday sessions without reuse within each rule.

Bootstrap percentiles are 5/50/95 with seed 20261215, IID or circular three-event
blocks. The 112 exploratory sign tests cover four windows, four bands, four streak
buckets plus three first-touch location filters. Bonferroni controls the family
under valid individual p-values. Serial dependence can invalidate the binomial
assumption, so this screen cannot authorize promotion.

## Forward plan for independent review

After review, record one immutable shadow entry per complete day after 17 ET via
`python -m analysis.zpta_rebound path/to/input.csv --freeze-directory path/to/log`.
Use a fixed persistent directory. The program never starts a schedule or sends
an EOD report. Missing snapshots must remain missing. The EOD reader should
keep these research flags separate from existing paper results and never
treat a print as a filled order.

Freeze A as primary before prospective capture. Review the first 50 distinct
forward A signals without interim selection. Keep all other flags descriptive.
Record contemporaneous two-sided quotes, displayed sizes, timestamps, partial
fills, rejects, fees and actual drawdown separately. Missing execution evidence
blocks advancement. Require positive net mean after removing the largest winner,
a positive lower 5th percentile from three-event block resampling after measured
costs and after a two-point stress, plus independent reconciliation. These are
proposed review thresholds only. No automatic activation or promotion.

## Descriptive comparison

Run `python -m analysis.zpta_sensitivity path/to/input.csv` on a complete calendar-checked series.
The previous calendar month excludes the current month and requires data before
its first day. Check for missing sessions independently before running. Each
field has its own streak reset. The final unobserved outcome is excluded.
Mean moves use percent. High-hit fractions are proportions of subsequent daily
highs reaching a threshold relative to the open. They are excursions only,
with no evidence of trade sequence or attainable fills. The additional grid
is exploratory and outside the primary 112 comparisons. Never use it to
promote a selected rule or change the prospective freeze.
