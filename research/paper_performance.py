"""Offline diagnostics. Keep published P&L separate from experimental price paths."""
import argparse
from collections import Counter, defaultdict
from datetime import date, timedelta
import json
from math import isfinite
from pathlib import Path
from statistics import mean, median
from zoneinfo import ZoneInfo

from research.exit_attribution import summarize_exits
from research.shadow_opportunity_audit import analyze, forward_price, pct, read_csv, timestamp

ET = ZoneInfo("America/New_York")


def load_reports(directory):
    reports = []
    for path in sorted(directory.glob("????-??-??.json")):
        report = json.loads(path.read_text(encoding="utf-8"))
        day = date.fromisoformat(path.stem).isoformat()
        if (report["review_date"] != day or report["paper_only"] is not True
                or report["schema"] != "stocktracker_sanitized_summary_v1"
                or report["coverage"]["database_available"] is not True):
            raise ValueError(f"Unverified paper summary {path.name}")
        d = report["daily"]
        pnl = d["realized_pnl_usd"]
        if (any(type(d[k]) is not int or d[k] < 0 for k in
                ("wins", "losses", "decision_rows", "closed_trades"))
                or d["wins"] + d["losses"] > d["closed_trades"]
                or type(pnl) not in (int, float) or not isfinite(pnl)
                or (pnl > 0 and not d["wins"]) or (pnl < 0 and not d["losses"])):
            raise ValueError(f"Inconsistent daily results {path.name}")
        reports.append(report)
    if not reports:
        raise ValueError("No dated paper summaries")
    return reports


def ratio(a, b):
    return round(a / b, 4) if b else None


def summarize(reports):
    closed = wins = losses = 0
    cumulative = peak = drawdown = 0
    pnl = {}
    costs, matched = [], []
    for report in reports:
        day, d = report["review_date"], report["daily"]
        closed += d["closed_trades"]
        wins += d["wins"]
        losses += d["losses"]
        pnl[day] = d["realized_pnl_usd"]
        cumulative += pnl[day]
        peak = max(peak, cumulative)
        drawdown = max(drawdown, peak - cumulative)
        capital = report.get("invested_capital") or {}
        if capital.get("status") in ("MODELED_LOCAL_CLOSED_LOTS_ONLY",
                                     "MODELED_PAPER_BROKER_AND_LEDGER_RECONCILED"):
            basis = capital.get("daily_closed_lot_cost_basis_usd")
            if (d["closed_trades"] and type(basis) in (int, float)
                    and isfinite(basis) and basis > 0):
                costs.append(basis)
                matched.append(d)
    worst = [(day, value) for day, value in pnl.items() if value < 0]
    worst = sorted(worst, key=lambda pair: pair[1])[:5]
    matched_pnl = sum(d["realized_pnl_usd"] for d in matched)
    return {
        "reports": len(reports), "from": min(pnl), "through": max(pnl),
        "quality": Counter(r["quality"] for r in reports),
        "zero_decision_dates": [r["review_date"] for r in reports if not r["daily"]["decision_rows"]],
        "closes": closed, "wins": wins, "losses": losses, "win_pct": ratio(100 * wins, closed),
        "break_even_avg_win_over_avg_loss": ratio(losses, wins),
        "realized_usd": round(cumulative, 2), "usd_per_close": ratio(cumulative, closed),
        "max_realized_drawdown_usd": round(drawdown, 2),
        "profitable_dates": sum(p > 0 for p in pnl.values()),
        "losing_dates": sum(p < 0 for p in pnl.values()),
        "worst_dates": dict(worst),
        "excluding_worst_five_usd": round(cumulative - sum(v for _, v in worst), 2),
        "cost_matched_closes": sum(d["closed_trades"] for d in matched),
        "cost_matched_realized_usd": round(matched_pnl, 2) if matched else None,
        "sold_cost_usd": round(sum(costs), 2) if costs else None,
        "realized_on_sold_cost_pct": ratio(100 * matched_pnl, sum(costs)),
    }


def replay(rows, threshold, confirmations, horizon=30):
    """First qualifying signal per symbol/session, next scan entry, no capital model."""
    paths = defaultdict(list)
    for row in rows:
        price, score = float(row["price"]), float(row["score"])
        if not isfinite(price) or not isfinite(score) or price <= 0:
            raise ValueError("Invalid decision")
        ts = timestamp(row["ts"]).astimezone(ET)
        paths[ts.date(), row["symbol"]].append({
            "_ts": ts, "_price": price, "score": score,
            "flat": row["reason"].startswith("no position;") or row["decision"] == "BUY",
        })
    for path in paths.values():
        path.sort(key=lambda r: r["_ts"])
        count = 0
        for i, r in enumerate(path):
            if i and not timedelta(seconds=30) <= r["_ts"] - path[i-1]["_ts"] <= timedelta(seconds=90):
                count = 0
            count = count + 1 if r["flat"] and r["score"] >= threshold else 0
            if count < confirmations:
                continue
            # Count a censored signal even if another later signal has a complete path.
            entry = path[i+1] if i+1 < len(path) else None
            if not entry or not timedelta(seconds=30) <= entry["_ts"] - r["_ts"] <= timedelta(seconds=90):
                yield None
            else:
                end = forward_price(path[i+2:], entry["_ts"], horizon)
                yield pct(end["_price"], entry["_price"]) if end else None
            break


def sensitivity(gross):
    covered = [v for v in gross if v is not None]
    result = {"signals": len(gross), "resolved": len(covered)}
    for cost in (0, 5, 10):
        net = [v - cost * 2 / 100 for v in covered]
        result[f"{cost}bps_per_side"] = {
            "mean_pct": round(mean(net), 4) if net else None,
            "median_pct": round(median(net), 4) if net else None,
            "positive": sum(v > 0 for v in net),
        }
    return result


def research(directory):
    rows, missed, dates = [], [], []
    closes, fills, orders = [], [], []
    for folder in sorted(directory.glob("????-??-??")):
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        if (manifest["review_date"] != folder.name or manifest["paper_only"] is not True
                or manifest["integrity_analysis"]["status"] != "PASS"):
            raise ValueError(f"Unverified evidence {folder.name}")
        daily = read_csv(folder / "decisions.csv")
        gates = read_csv(folder / "decision_funnel.csv")
        if any(timestamp(r["ts"]).astimezone(ET).date().isoformat() != folder.name
               for r in daily + gates):
            raise ValueError("Evidence date mismatch")
        dates.append(folder.name)
        for records, name in ((closes, "realized"), (fills, "fills"), (orders, "orders")):
            batch = read_csv(folder / f"{name}.csv")
            if any(timestamp(r["ts"]).astimezone(ET).date().isoformat() != folder.name for r in batch):
                raise ValueError(f"Incorrect {name} date")
            records.extend(batch)
        rows.extend(daily)
        output = analyze(daily, gates)
        missed.extend(output["missed_buy_first_events"])
    return {
        "mode": "SHADOW_ONLY", "dates": dates, "decision_rows": len(rows),
        "historical_paper_exits": summarize_exits(closes, fills, orders),
        "missed_buy_30m": sensitivity([e["forward_gross_pct"].get("30") for e in missed]),
        "first_signal_next_scan_30m": {
            f"score_{t}_confirm_{n}": sensitivity(list(replay(rows, t, n)))
            for t in (65, 70, 75) for n in (1, 2)
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--analysis", type=Path, default=Path(__file__).resolve().parents[1] / "analysis")
    root = parser.parse_args().analysis
    reports = load_reports(root / "performance/sanitized_daily")
    months = defaultdict(list)
    for r in reports:
        months[r["review_date"][:7]].append(r)
    result = {
        "published_paper": summarize(reports),
        "by_month": {month: summarize(group) for month, group in months.items()},
        "latest_unadjusted_account": reports[-1].get("paper_account_observation"),
        "separate_signal_study": research(root / "evidence"),
    }
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
