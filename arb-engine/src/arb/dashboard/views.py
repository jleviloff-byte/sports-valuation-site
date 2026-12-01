"""Read-only view models for the dashboard, built from the ledger and the scanner DB."""

from __future__ import annotations

import csv
import io
import json
import statistics
from collections import defaultdict
from typing import Any

from sqlalchemy import select

from arb.ledger.store import CLOSED, OPEN, Ledger
from arb.storage.db import DB, Opportunity, ScanCycle, ScanSample


def pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def _num(x: Any) -> float:
    return float(x or 0.0)


def build(ledger: Ledger, db: DB | None, limit: int = 300) -> dict[str, Any]:
    trades = ledger.current_trades()[:limit]
    ids = [t["trade_id"] for t in trades]
    legs: dict[str, list[dict]] = defaultdict(list)
    entries: dict[str, list[dict]] = defaultdict(list)
    snaps: dict[int, dict] = {}
    if ids:
        qs = ",".join("?" for _ in ids)
        for r in ledger.q(f"SELECT * FROM legs WHERE trade_id IN ({qs}) ORDER BY row_id", ids):
            legs[r["trade_id"]].append(dict(r))
        for r in ledger.q(
            f"SELECT * FROM ledger_entries WHERE trade_id IN ({qs}) ORDER BY entry_id", ids
        ):
            entries[r["trade_id"]].append(dict(r))
        sids = [lg["snapshot_id"] for v in legs.values() for lg in v if lg["snapshot_id"]]
        if sids:
            q2 = ",".join("?" for _ in sids)
            for r in ledger.q(f"SELECT * FROM book_snapshots WHERE snapshot_id IN ({q2})", sids):
                snaps[r["snapshot_id"]] = json.loads(r["snapshot_json"] or "{}")
    settles: dict[str, list[dict]] = defaultdict(list)
    for r in ledger.q("SELECT * FROM settlements ORDER BY row_id"):
        settles[r["trade_id"]].append(dict(r))
    marks = ledger.latest_marks()
    closed_at = {
        r["trade_id"]: r["t"]
        for r in ledger.q(
            "SELECT trade_id, max(recorded_at) t FROM trades "
            f"WHERE status IN {CLOSED} GROUP BY trade_id"
        )
    }

    rows = []
    for t in trades:
        tid = t["trade_id"]
        lg, en = legs[tid], entries[tid]
        for x in lg:
            x["snapshot"] = snaps.get(x["snapshot_id"])
        stake = -sum(_num(e["amount"]) for e in en if e["kind"] == "stake")
        fees = -sum(_num(e["amount"]) for e in en if e["kind"] == "fee")
        unwind_ids = {x["leg_id"] for x in lg if x["role"] == "unwind"}
        unwind_pnl = sum(_num(e["realized"]) for e in en if e["kind"] == "unwind_proceeds") + sum(
            _num(e["amount"]) for e in en if e["kind"] == "fee" and e["leg_id"] in unwind_ids
        )
        cash = sum(_num(e["amount"]) for e in en)
        realized = cash if t["status"] in CLOSED else None
        um = ub = None
        if t["status"] in OPEN and ledger.positions(tid):
            vm, vb = ledger.trade_value(tid, marks)
            if vm is not None:
                um, ub = vm + cash, vb + cash
        by_venue: dict[str, dict[str, Any]] = {}
        for x in lg:
            if x["action"] != "buy":
                continue
            v = by_venue.setdefault(
                x["venue"],
                {
                    "venue": x["venue"],
                    "side": x["side"],
                    "market_id": x["market_id"],
                    "ordered": 0,
                    "filled": 0,
                    "notional": 0.0,
                    "roles": set(),
                },
            )
            if not str(x["status"]).startswith("maker_fill"):
                v["ordered"] += int(x["qty_ordered"] or 0)
            v["filled"] += int(x["qty_filled"] or 0)
            v["notional"] += int(x["qty_filled"] or 0) * _num(x["fill_price"])
            v["roles"].add(x["role"])
        leg_cols = []
        for v in by_venue.values():
            v["avg"] = v["notional"] / v["filled"] if v["filled"] else None
            v["roles"] = "/".join(sorted(v["roles"]))
            leg_cols.append(v)
        exp_cost = stake + fees
        rows.append(
            {
                **t,
                "legs": lg,
                "entries": en,
                "settlements": settles.get(tid, []),
                "leg_cols": leg_cols,
                "stake": round(stake, 2),
                "fees": round(fees, 2),
                "unwind_pnl": round(unwind_pnl, 2),
                "realized": None if realized is None else round(realized, 2),
                "unrealized_mid": None if um is None else round(um, 2),
                "unrealized_bid": None if ub is None else round(ub, 2),
                "realized_return": (realized / exp_cost)
                if realized is not None and exp_cost
                else None,
                "closed_at": closed_at.get(tid),
                "disagree": any(s["venues_disagree"] for s in settles.get(tid, [])),
            }
        )
    return {
        "rows": rows,
        "summary": ledger.summary(),
        "groups": breakdowns(rows),
        "stats": stats(rows, db),
        "cum": cumulative(rows),
        "scatter": [
            {
                "id": r["trade_id"],
                "strategy": r["strategy"],
                "x": r["edge_net"] * 100,
                "y": r["realized_return"] * 100,
                "game": r["game"],
            }
            for r in rows
            if r["realized_return"] is not None and r["edge_net"] is not None and r["stake"] > 0
        ],
    }


def breakdowns(rows: list[dict]) -> dict[str, list[dict]]:
    keys = {
        "strategy": lambda r: r["strategy"],
        "sport": lambda r: r["sport"] or "?",
        "venue pair": lambda r: r["venue_pair"] or "?",
        "day (UTC)": lambda r: (r["detected_at"] or "")[:10],
    }
    out: dict[str, list[dict]] = {}
    for name, fn in keys.items():
        g: dict[str, dict[str, float]] = {}
        for r in rows:
            d = g.setdefault(
                fn(r),
                {
                    "trades": 0,
                    "realized": 0.0,
                    "unrealized_mid": 0.0,
                    "unrealized_bid": 0.0,
                    "fees": 0.0,
                    "unwind": 0.0,
                },
            )
            d["trades"] += 1
            d["realized"] += r["realized"] or 0.0
            d["unrealized_mid"] += r["unrealized_mid"] or 0.0
            d["unrealized_bid"] += r["unrealized_bid"] or 0.0
            d["fees"] += r["fees"]
            d["unwind"] += r["unwind_pnl"]
        out[name] = [
            {"key": k, **{kk: round(vv, 2) for kk, vv in v.items()}}
            | {"net_bid": round(v["realized"] + v["unrealized_bid"], 2)}
            for k, v in sorted(g.items())
        ]
    return out


def cumulative(rows: list[dict]) -> dict[str, list[tuple[str, float]]]:
    closed = sorted((r for r in rows if r["realized"] is not None), key=lambda r: r["closed_at"])
    run: dict[str, float] = defaultdict(float)
    out: dict[str, list[tuple[str, float]]] = defaultdict(list)
    total = 0.0
    for r in closed:
        run[r["strategy"]] += r["realized"]
        total += r["realized"]
        out[r["strategy"]].append((r["closed_at"], round(run[r["strategy"]], 2)))
    return dict(out)


def stats(rows: list[dict], db: DB | None) -> dict[str, Any]:
    by: dict[str, dict[str, Any]] = {}
    for s in ("A", "B"):
        rs = [r for r in rows if r["strategy"] == s]
        n = len(rs)
        leg1o = leg1f = leg2o = leg2f = 0
        for r in rs:
            first = [x for x in r["legs"] if x["role"] in {"entry", "maker"}]
            second = [x for x in r["legs"] if x["role"] in {"entry", "hedge"}]
            if s == "A":
                if first:
                    leg1o += int(first[0]["qty_ordered"] or 0)
                    leg1f += int(first[0]["qty_filled"] or 0)
                if len(second) > 1:
                    leg2o += int(second[1]["qty_ordered"] or 0)
                    leg2f += int(second[1]["qty_filled"] or 0)
            else:
                mk = [x for x in r["legs"] if x["role"] == "maker"]
                if mk:
                    leg1o += int(mk[0]["qty_ordered"] or 0)
                    leg1f += sum(int(x["qty_filled"] or 0) for x in mk)
                for x in r["legs"]:
                    if x["role"] == "hedge":
                        leg2o += int(x["qty_ordered"] or 0)
                        leg2f += int(x["qty_filled"] or 0)
        cnt = defaultdict(int)
        for r in rs:
            cnt[r["status"]] += 1
        hedged_any = sum(
            1 for r in rs if (r["meta"].get("hedged_qty") or r["meta"].get("hedged") or 0) > 0
        )
        stake = sum(r["stake"] for r in rs)
        fees = sum(r["fees"] for r in rs)
        by[s] = {
            "trades": n,
            "leg1_fill": leg1f / leg1o if leg1o else None,
            "leg2_fill": leg2f / leg2o if leg2o else None,
            "leg1_label": "leg 1 (thinnest, taker)" if s == "A" else "maker quote",
            "leg2_label": "leg 2 (taker)" if s == "A" else "hedge (taker)",
            "status": dict(cnt),
            "hedged_share": hedged_any / n if n else None,
            "unwound_share": sum(1 for r in rs if r["unwind_pnl"] or r["status"] == "unwound") / n
            if n
            else None,
            "failed_share": cnt["failed"] / n if n else None,
            "fee_drag": fees / stake if stake else None,
            "fees": round(fees, 2),
        }
    dur: dict[str, Any] = {"n": 0}
    if db is not None:
        with db.session() as s:
            opps = list(s.scalars(select(Opportunity)))
            ts = sorted({x for x in s.scalars(select(ScanSample.ts).distinct())})
        gaps = [(b - a).total_seconds() for a, b in zip(ts, ts[1:], strict=False)]
        cycle = statistics.median(gaps) if gaps else None
        d = [o.persisted_s + (cycle or 0) for o in opps]
        net = [o.persisted_s + (cycle or 0) for o in opps if o.net_edge > 0]
        dur = {
            "n": len(d),
            "median": pct(d, 0.5),
            "p90": pct(d, 0.9),
            "n_net": len(net),
            "median_net": pct(net, 0.5),
            "p90_net": pct(net, 0.9),
            "cycle_s": cycle,
        }
    return {"by": by, "duration": dur}


BLOTTER_COLS = [
    "trade_id",
    "detected_at",
    "strategy",
    "mode",
    "sport",
    "game",
    "venue_pair",
    "edge_gross",
    "edge_net",
    "intended_size",
    "status",
    "stake",
    "fees",
    "unwind_pnl",
    "realized",
    "unrealized_mid",
    "unrealized_bid",
    "notes",
]


def blotter_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([*BLOTTER_COLS, "legs"])
    for r in rows:
        legs = "; ".join(
            f"{c['venue']} {c['side']} {c['filled']}/{c['ordered']}"
            + (f" @ {c['avg']:.4f}" if c["avg"] else "")
            for c in r["leg_cols"]
        )
        w.writerow([r.get(c) for c in BLOTTER_COLS] + [legs])
    return buf.getvalue()


def table_csv(ledger: Ledger, table: str) -> str:
    assert table in {"ledger_entries", "legs", "settlements", "trades", "marks"}
    rows = ledger.q(f"SELECT * FROM {table} ORDER BY 1")
    buf = io.StringIO()
    w = csv.writer(buf)
    if rows:
        w.writerow(rows[0].keys())
        for r in rows:
            w.writerow(list(r))
    return buf.getvalue()


def scan_health(db: DB, last_n: int = 200) -> dict[str, Any]:
    """Cycle time (median, p90), 429s and stale-price rejections over the last scans."""
    with db.session() as s:
        rows = list(s.scalars(select(ScanCycle).order_by(ScanCycle.id.desc()).limit(last_n)))
    if not rows:
        return {"n": 0}
    cyc = [r.cycle_s for r in rows]
    return {
        "n": len(rows),
        "median": pct(cyc, 0.5),
        "p90": pct(cyc, 0.9),
        "last": rows[0].cycle_s,
        "poly_429": sum(r.poly_429 for r in rows),
        "poly_req": sum(r.poly_requests for r in rows),
        "kalshi_429": sum(r.kalshi_429 for r in rows),
        "stale_rejected": sum(r.stale_rejected for r in rows),
        "stale_quotes": sum(r.stale_quotes_skipped or 0 for r in rows),
        "last_poly_429": rows[0].poly_429,
        "stale_after_s": rows[0].stale_after_s,
        "games_in_window": rows[0].games_in_window,
        "window_min": rows[0].window_min,
        "since": rows[-1].ts,
    }


def pending_pairs(db: DB) -> int:
    from sqlalchemy import func

    from arb.storage.db import PairReview

    with db.session() as s:
        return int(
            s.scalar(
                select(func.count(PairReview.id)).where(
                    PairReview.active,
                    PairReview.status == "pending",
                    PairReview.tradable,
                    PairReview.classification.in_(["EXACT", "EQUIVALENT"]),
                )
            )
            or 0
        )


def pair_queue(db: DB, status, cls, category, pair, tradable, limit):
    from sqlalchemy import func

    from arb.storage.db import PairReview

    with db.session() as s:
        q = select(PairReview).where(PairReview.active, PairReview.status == status)
        if cls:
            q = q.where(PairReview.classification == cls)
        if category:
            q = q.where(PairReview.category == category)
        if pair and "+" in pair:
            va, vb = pair.split("+", 1)
            q = q.where(PairReview.venue_a == va, PairReview.venue_b == vb)
        if tradable:
            q = q.where(PairReview.tradable)
        total = s.scalar(select(func.count()).select_from(q.subquery())) or 0
        order = (
            PairReview.edge_flag.desc(),
            PairReview.tradable.desc(),
            PairReview.classification.in_(["EXACT", "EQUIVALENT"]).desc(),
            PairReview.score.desc(),
        )
        rows = list(s.scalars(q.order_by(*order).limit(min(limit, 200))))
        counts = dict(
            s.execute(
                select(PairReview.status, func.count())
                .where(PairReview.active)
                .group_by(PairReview.status)
            ).all()
        )
        cats = [c for (c,) in s.execute(select(PairReview.category).distinct()).all() if c]
        pairs = sorted(
            {
                f"{a}+{b}"
                for a, b in s.execute(
                    select(PairReview.venue_a, PairReview.venue_b).distinct()
                ).all()
            }
        )
    for k in ("pending", "approved", "rejected"):
        counts.setdefault(k, 0)
    return rows, total, counts, sorted(cats), pairs


def capital_view(ledger: Ledger) -> dict[str, Any]:
    """Pre-funded cash per venue, capital locked in open positions by venue and by settlement
    month, and the cross-venue settlement agreement count."""
    funding = ledger.funding()
    cash = ledger.venue_cash()
    resting = ledger.resting_by_venue()
    open_ids = [t["trade_id"] for t in ledger.current_trades(f"t.status IN {OPEN}")]
    by_venue: dict[str, float] = defaultdict(float)
    by_month: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    if open_ids:
        qs = ",".join("?" for _ in open_ids)
        settle_of = {
            t["trade_id"]: (t.get("settle_at") or "")[:7] or "unknown"
            for t in ledger.current_trades(f"t.trade_id IN ({qs})", tuple(open_ids))
        }
        for r in ledger.q(
            f"SELECT trade_id, venue, coalesce(sum(amount),0) s FROM ledger_entries "
            f"WHERE trade_id IN ({qs}) AND venue IS NOT NULL GROUP BY trade_id, venue",
            open_ids,
        ):
            locked = -float(r["s"])
            if locked <= 0:
                continue
            by_venue[r["venue"]] += locked
            by_month[settle_of.get(r["trade_id"], "unknown")][r["venue"]] += locked
    venues = sorted(set(funding) | set(cash) | set(by_venue))
    rows = [
        {
            "venue": v,
            "funded": funding.get(v, 0.0),
            "cash": round(cash.get(v, 0.0), 2),
            "locked": round(by_venue.get(v, 0.0), 2),
            "resting": round(resting.get(v, 0.0), 2),
            "free": round(cash.get(v, 0.0) - resting.get(v, 0.0), 2),
        }
        for v in venues
    ]
    months = [
        {
            "month": m,
            "by_venue": {v: round(d.get(v, 0.0), 2) for v in venues},
            "total": round(sum(d.values()), 2),
        }
        for m, d in sorted(by_month.items())
    ]
    s = ledger.q(
        "SELECT trade_id, max(venues_disagree) d, count(DISTINCT venue) nv FROM settlements "
        "GROUP BY trade_id"
    )
    cross = [r for r in s if r["nv"] > 1]
    return {
        "venues": rows,
        "months": months,
        "settled_cross": len(cross),
        "disagree": sum(1 for r in cross if r["d"]),
        "settled_all": len(s),
    }


def opp_filters(opps) -> dict[str, list[str]]:
    return {
        "category": sorted({o.league for o in opps if o.league}),
        "pair": sorted({o.venue_pair for o in opps if o.venue_pair}),
        "strategy": sorted({o.market_type for o in opps if o.market_type}),
    }


def held_sets(db: DB) -> list[dict]:
    """Outcome sets Strategy C will not trade until reviewed (edge above 10%)."""
    from arb.storage.db import UniverseGroup, UniverseMarket

    with db.session() as s:
        gs = list(
            s.scalars(
                select(UniverseGroup).where(
                    UniverseGroup.review_status == "held", UniverseGroup.status == "open"
                )
            )
        )
        out = []
        for g in gs[:50]:
            ms = list(
                s.scalars(
                    select(UniverseMarket).where(
                        UniverseMarket.venue == g.venue, UniverseMarket.market_id.in_(g.market_ids)
                    )
                )
            )
            out.append(
                {
                    "id": g.id,
                    "venue": g.venue,
                    "title": g.title,
                    "category": g.category,
                    "note": g.review_note,
                    "reason": g.coverage_reason,
                    "outcomes": [(m.outcome, m.yes_ask, m.no_ask) for m in ms],
                    "rules": ms[0].rules_text[:1200] if ms else "",
                }
            )
    return out
