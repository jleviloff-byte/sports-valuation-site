"""Summarize the all-markets evidence run by category and strategy.

Usage: python scripts/allmarkets_report.py [data/allmarkets.db] [data/allmarkets_ledger.db]
Writes docs/evidence/allmarkets_summary.json and prints it.

Definitions
- found: distinct opportunity keys (same legs) seen at least once with a positive net edge
  for the best size within the per-arb budget, after fees. Edge = median over observations.
- observed_s: cycles in which the key showed a positive edge x median cycle time (total
  time visible, not necessarily continuous).
- survived review: A on an EXACT or EQUIVALENT pair (rules diff); C on a set the rules
  confirm is exhaustive (always, by construction). "approved" = Josh approved the pair.
- held: survived but showed a net edge above 10% (sent back to review, not traded).
- beats hurdle: annualized return >= hurdle (max of T-bill and venue rate).
"""

from __future__ import annotations

import json
import sqlite3
import statistics as st
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def q(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 6)


def main(db_path: str, ledger_path: str) -> dict:
    c = sqlite3.connect(db_path)
    c.row_factory = sqlite3.Row
    rows = [
        dict(r)
        for r in c.execute("SELECT * FROM opportunities WHERE market_type IN ('A','C-yes','C-no')")
    ]
    refresh = [dict(r) for r in c.execute("SELECT * FROM universe_refreshes")]
    t0 = min((r["ts"] for r in refresh), default=None)
    t1 = max((r["ts"] for r in refresh), default=None)
    hours = (
        (datetime.fromisoformat(t1) - datetime.fromisoformat(t0)).total_seconds() / 3600
        if t0 and t1
        else 0.0
    )
    # covered time: sum of gaps between refresh/poll records shorter than 10 minutes
    ts_all = sorted(datetime.fromisoformat(r["ts"]) for r in refresh)
    covered = sum(
        g
        for g in ((b - a).total_seconds() for a, b in zip(ts_all, ts_all[1:], strict=False))
        if g < 600
    )
    hours_wall = hours
    hours = covered / 3600
    polls = [r for r in refresh if r["kind"] == "prices"]
    poll_gap = None
    pts = sorted({r["ts"][:19] for r in polls})
    if len(pts) > 2:
        gaps = [
            (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()
            for a, b in zip(pts, pts[1:], strict=False)
        ]
        poll_gap = st.median(gaps)
    out: dict = {
        "start_utc": t0,
        "end_utc": t1,
        "hours_wall": round(hours_wall, 2),
        "hours_covered": round(hours, 2),
        "price_poll_median_s": poll_gap,
        "refreshes": {
            v: {
                "universe_runs": sum(
                    1 for r in refresh if r["venue"] == v and r["kind"] == "universe"
                ),
                "price_polls": sum(1 for r in polls if r["venue"] == v),
                "requests": sum(r["requests"] for r in refresh if r["venue"] == v),
                "http_429": sum(r["http_429"] for r in refresh if r["venue"] == v),
                "last_markets": next(
                    (
                        r["markets"]
                        for r in sorted(refresh, key=lambda x: x["ts"], reverse=True)
                        if r["venue"] == v and r["kind"] == "universe"
                    ),
                    None,
                ),
            }
            for v in sorted({r["venue"] for r in refresh})
        },
    }
    pairs = {
        k: v
        for k, v in c.execute(
            "SELECT classification, count(*) FROM pair_reviews WHERE active AND tradable "
            "GROUP BY classification"
        )
    }
    out["pairs_by_class"] = pairs
    out["pairs_approved"] = c.execute(
        "SELECT count(*) FROM pair_reviews WHERE status='approved'"
    ).fetchone()[0]
    out["pairs_edge_flagged"] = c.execute(
        "SELECT count(*) FROM pair_reviews WHERE edge_flag != ''"
    ).fetchone()[0]
    out["sets_exhaustive"] = {
        k: v
        for k, v in c.execute(
            "SELECT venue, count(*) FROM universe_groups WHERE status='open' "
            "AND coverage='EXHAUSTIVE' GROUP BY venue"
        )
    }
    out["sets_held"] = c.execute(
        "SELECT count(*) FROM universe_groups WHERE review_status='held'"
    ).fetchone()[0]

    # One row per observation (a sports-scanner bug deactivated these rows every 15 s until
    # the fix, so each all-markets cycle re-inserted them). Collapse to one record per key.
    cyc = sorted({r["first_seen"][:19] for r in rows})
    cgaps = [
        (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()
        for a, b in zip(cyc, cyc[1:], strict=False)
    ]
    cycle_s = st.median([g for g in cgaps if g < 600]) if cgaps else None
    out["allmarkets_cycle_median_s"] = cycle_s
    out["observation_rows"] = len(rows)
    by_key: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_key[r["key"]].append(r)

    def cap_of(r: dict) -> float:
        c_ = json.loads(r["capital"]) if isinstance(r["capital"], str) else (r["capital"] or {})
        return sum(c_.values())

    # current class of each pair (after any reclassify), keyed by the two market ids
    pair_cls = {
        frozenset((a, b)): cls
        for a, b, cls in c.execute("SELECT market_a, market_b, classification FROM pair_reviews")
    }
    recs = []
    for k, obs in by_key.items():
        pos = [r for r in obs if (r["net_edge"] or 0) > 0]
        if not pos:
            continue
        last = max(pos, key=lambda r: r["last_seen"])
        legs = json.loads(last["legs"]) if isinstance(last["legs"], str) else last["legs"]
        ids = frozenset(lg["market_id"] for lg in legs)
        cls_now = pair_cls.get(ids, last["match_class"]) if last["market_type"] == "A" else None
        recs.append(
            {
                "key": k,
                "cat": last["league"] or "other",
                "strat": "A" if last["market_type"] == "A" else "C",
                "match_class": cls_now or last["match_class"],
                "match_class_at_run": last["match_class"],
                "status": last["status"],
                "review_status": last["review_status"],
                "edge": st.median(r["net_edge"] for r in pos),
                "peak": max(r["net_edge"] for r in pos),
                "annualized": last["annualized"],
                "days": last["days_to_settle"],
                "beats": bool(last["beats_hurdle"]),
                "capital": cap_of(last) if last["capital"] else None,
                "profit": last["best_profit"] or 0.0,
                "obs": len(pos),
                "seen_s": len(pos) * (cycle_s or 0),
            }
        )
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in recs:
        groups[(r["cat"], r["strat"])].append(r)
    table = []
    for (cat, strat), found in sorted(groups.items()):
        surv = [r for r in found if strat == "C" or r["match_class"] in ("EXACT", "EQUIVALENT")]
        held = [r for r in surv if r["status"] == "HELD_EDGE" or r["peak"] > 0.10]
        clean = [r for r in surv if r not in held]
        tradeable = [r for r in clean if r["beats"]]
        ann = [r["annualized"] for r in clean if r["annualized"] is not None]
        table.append(
            {
                "category": cat,
                "strategy": strat,
                "found": len(found),
                "per_hour": round(len(found) / hours, 2) if hours else None,
                "survived_review_at_run": sum(
                    1
                    for r in found
                    if strat == "C" or r["match_class_at_run"] in ("EXACT", "EQUIVALENT")
                ),
                "survived_review": len(surv),
                "approved": sum(1 for r in surv if r["review_status"] == "approved"),
                "held_edge_gt_10pct": len(held),
                "clean": len(clean),
                "beat_hurdle": len(tradeable),
                "net_edge_median": q([r["edge"] for r in clean], 0.5),
                "net_edge_p90": q([r["edge"] for r in clean], 0.9),
                "peak_net_edge_max": max((r["peak"] for r in clean), default=None),
                "annualized_median": q(ann, 0.5),
                "annualized_p90": q(ann, 0.9),
                "days_median": q([r["days"] for r in clean if r["days"] is not None], 0.5),
                "capital_median": q([r["capital"] for r in clean if r["capital"]], 0.5),
                "capital_sum_beat_hurdle": round(sum(r["capital"] or 0 for r in tradeable), 2),
                "profit_at_cap_sum_beat_hurdle": round(sum(r["profit"] for r in tradeable), 2),
                "observed_median_s": q([r["seen_s"] for r in clean], 0.5),
                "observed_p90_s": q([r["seen_s"] for r in clean], 0.9),
            }
        )
    out["by_category_strategy"] = table

    # paper P&L from the ledger
    if Path(ledger_path).exists():
        lg = sqlite3.connect(ledger_path)
        lg.row_factory = sqlite3.Row
        cur = [
            dict(r)
            for r in lg.execute(
                "SELECT t.* FROM trades t JOIN (SELECT trade_id, max(version) v FROM trades "
                "GROUP BY trade_id) m ON t.trade_id=m.trade_id AND t.version=m.v"
            )
        ]
        sums = {
            r["trade_id"]: (r["s"], r["fees"])
            for r in lg.execute(
                "SELECT trade_id, sum(amount) s, sum(CASE WHEN kind='fee' THEN -amount ELSE 0 END) fees "
                "FROM ledger_entries GROUP BY trade_id"
            )
        }
        pnl: dict[tuple[str, str], dict] = defaultdict(
            lambda: {
                "trades": 0,
                "status": defaultdict(int),
                "realized": 0.0,
                "open_cost": 0.0,
                "fees": 0.0,
            }
        )
        for t in cur:
            key = (t.get("category") or t.get("sport") or "other", t["strategy"])
            d = pnl[key]
            d["trades"] += 1
            d["status"][t["status"]] += 1
            cash, fees = sums.get(t["trade_id"], (0.0, 0.0))
            d["fees"] += fees or 0.0
            if t["status"] in ("settled", "unwound", "failed"):
                d["realized"] += cash or 0.0
            else:
                d["open_cost"] += -(cash or 0.0)
        out["paper_pnl"] = [
            {
                "category": k[0],
                "strategy": k[1],
                "trades": v["trades"],
                "status": dict(v["status"]),
                "realized": round(v["realized"], 2),
                "open_cost": round(v["open_cost"], 2),
                "fees": round(v["fees"], 2),
            }
            for k, v in sorted(pnl.items())
        ]
        s = [
            dict(r)
            for r in lg.execute(
                "SELECT trade_id, max(venues_disagree) d, count(DISTINCT venue) nv FROM settlements "
                "GROUP BY trade_id"
            )
        ]
        out["settlements"] = {
            "settled_trades": len(s),
            "cross_venue": sum(1 for r in s if r["nv"] > 1),
            "venues_disagree": sum(1 for r in s if r["nv"] > 1 and r["d"]),
        }
    Path("docs/evidence").mkdir(parents=True, exist_ok=True)
    Path("docs/evidence/allmarkets_summary.json").write_text(json.dumps(out, indent=1, default=str))
    return out


if __name__ == "__main__":
    db = sys.argv[1] if len(sys.argv) > 1 else "data/allmarkets.db"
    led = sys.argv[2] if len(sys.argv) > 2 else "data/allmarkets_ledger.db"
    print(json.dumps(main(db, led), indent=1, default=str))
