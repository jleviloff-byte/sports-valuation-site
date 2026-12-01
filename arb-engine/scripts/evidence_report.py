"""Summarize an evidence-run database into docs/evidence/ (markdown + JSON).

Usage: python scripts/evidence_report.py data/evidence.db [interval_s]
"""

from __future__ import annotations

import json
import sqlite3
import statistics as st
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path


def pct(xs, q):
    if not xs:
        return None
    xs = sorted(xs)
    k = max(0, min(len(xs) - 1, round(q * (len(xs) - 1))))
    return xs[k]


def main(db_path: str, interval_s: float = 45.0) -> dict:
    c = sqlite3.connect(db_path)
    c.row_factory = sqlite3.Row
    samples = c.execute("select * from scan_samples where data_source='live'").fetchall()
    ts = sorted({r["ts"] for r in samples})
    if not ts:
        raise SystemExit("no live samples")
    t0, t1 = datetime.fromisoformat(ts[0]), datetime.fromisoformat(ts[-1])
    hours = max((t1 - t0).total_seconds() / 3600, 1e-9)
    out: dict = {
        "start_utc": ts[0],
        "end_utc": ts[-1],
        "hours": round(hours, 2),
        "scan_cycles": len(ts),
        "market_samples": len(samples),
        "distinct_games": len({r["match_id"] for r in samples}),
        "games_per_cycle_median": st.median(Counter(r["ts"] for r in samples).values()),
    }
    # near-miss distribution of best cross-venue implied sum
    edges = [(1 - r["best_sum"]) for r in samples]
    nets = [(1 - r["best_net_sum"]) for r in samples]
    buckets = [
        (-1, -0.03),
        (-0.03, -0.02),
        (-0.02, -0.01),
        (-0.01, 0.0),
        (0.0, 0.00001),
        (0.00001, 0.01),
        (0.01, 0.02),
        (0.02, 0.03),
        (0.03, 1),
    ]

    def hist(xs):
        return {f"[{a:+.2%}, {b:+.2%})": sum(1 for x in xs if a <= x < b) for a, b in buckets}

    out["gross_margin_hist"] = hist(edges)  # 1 - sum(top-of-book prices)
    out["net_margin_hist"] = hist(nets)
    out["gross_margin_median"] = st.median(edges)
    out["net_margin_median"] = st.median(nets)
    out["share_samples_gross_positive"] = sum(1 for x in edges if x > 1e-9) / len(edges)
    out["share_samples_net_positive"] = sum(1 for x in nets if x > 1e-9) / len(nets)
    by_league = defaultdict(list)
    for r in samples:
        by_league[r["league"]].append(1 - r["best_sum"])
    out["gross_margin_by_league"] = {
        k: {
            "n": len(v),
            "median": st.median(v),
            "best": max(v),
            "share_gt0": sum(1 for x in v if x > 1e-9) / len(v),
        }
        for k, v in by_league.items()
    }

    opps = c.execute("select * from opportunities where data_source='live'").fetchall()
    persist = [
        (
            datetime.fromisoformat(o["last_seen"]) - datetime.fromisoformat(o["first_seen"])
        ).total_seconds()
        + interval_s
        for o in opps
    ]  # +1 interval: seen-once = ~1 cycle
    out["opportunities_gross"] = len(opps)
    out["opportunities_net_positive_peak"] = sum(1 for o in opps if o["peak_net_edge"] > 0)
    out["opps_per_hour_gross"] = len(opps) / hours
    out["opps_by_pair_league"] = dict(Counter(f"{o['venue_pair']}|{o['league']}" for o in opps))
    out["gross_edge_pcts"] = sorted(round(o["gross_edge"] * 100, 3) for o in opps)
    out["net_edge_pcts_at_100usd"] = sorted(round(o["net_edge"] * 100, 3) for o in opps)
    out["max_profitable_payout"] = sorted(o["max_profitable_payout"] for o in opps)
    out["persistence_s_median"] = st.median(persist) if persist else None
    out["persistence_s_p90"] = pct(persist, 0.9)
    out["status_counts"] = dict(Counter(o["status"] for o in opps))

    trades = c.execute("select * from paper_trades where data_source='live'").fetchall()
    strat: dict = {}
    for s in ("A", "B"):
        ts_ = [t for t in trades if t["strategy"] == s]
        done = [t for t in ts_ if t["status"] in ("filled", "partial", "unwound", "naked")]
        strat[s] = {
            "attempts": len(ts_),
            "status": dict(Counter(t["status"] for t in ts_)),
            "locked_pnl": round(sum(t["locked_pnl"] for t in done), 2),
            "capital_deployed": round(sum(t["cost"] + t["fees"] for t in done), 2),
            "fees": round(sum(t["fees"] for t in done), 2),
            "notes_sample": [t["notes"] for t in done[:10]],
        }
    out["strategies"] = strat
    return out


def write(out: dict, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "evidence_summary.json").write_text(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    o = main(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 45.0)
    write(o, Path(__file__).resolve().parents[1] / "docs" / "evidence")
    print(
        json.dumps({k: v for k, v in o.items() if not isinstance(v, list)}, indent=1, default=str)
    )
