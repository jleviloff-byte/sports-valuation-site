"""All-category paper engine: runs after every price poll of the universe loop.

  A  taker-taker on approved EXACT/EQUIVALENT cross-venue pairs (Kalshi <-> Polymarket US)
  B  maker-taker on the same approved pairs (rest a bid on one venue, hedge on the other)
  C  single-venue complete sets: every outcome of an EXHAUSTIVE set, YES side or NO side

Guards: only pairs approved in the review queue, only rule-confirmed exhaustive sets, prices
no older than 1.5 poll intervals, and any opportunity with net edge above 10% is sent back to
review instead of traded. Paper only: the broker is the PaperBroker (live is locked in code).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select

from arb.allmarkets.books import BookProvider
from arb.allmarkets.detect import (
    Opp,
    SetLeg,
    evaluate,
    gross,
    opp_key,
    quick_net,
)
from arb.allmarkets.economics import Rates
from arb.config import Settings
from arb.execution.broker import PaperBroker
from arb.execution.strategies import (
    ExecPlan,
    ExLeg,
    maker_price,
    poll_makers,
    start_maker,
    taker_set,
    taker_taker,
)
from arb.ledger.jobs import mark_to_market, settle
from arb.ledger.store import Ledger
from arb.math.fees import FeeRegistry
from arb.risk.manager import RiskManager
from arb.storage.db import DB, Opportunity, PairReview, UniverseGroup, UniverseMarket, now
from arb.universe.model import EXHAUSTIVE
from arb.universe.service import TRADABLE, UniverseService
from arb.xmatch.service import EDGE_REVIEW, MatchService

log = logging.getLogger(__name__)
TICK = 0.01


def _aware(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


class AllMarketsEngine:
    def __init__(
        self,
        settings: Settings,
        db: DB,
        ledger: Ledger,
        uni: UniverseService,
        match: MatchService | None = None,
        fees: FeeRegistry | None = None,
        execute: bool = True,
        poll_s: float = 90.0,
        max_c_markets: int = 4000,
        max_new_makers: int = 5,
    ):
        self.s = settings
        self.db = db
        self.ledger = ledger
        self.uni = uni
        self.match = match or MatchService(db)
        self.fees = fees or FeeRegistry(state=settings.state)
        self.books = BookProvider(uni, self.fees)
        self.broker = PaperBroker(self.books, self.fees, trades=self.books)
        self.risk = RiskManager(settings, db, exposure_fn=ledger.exposure_24h)
        self.execute = execute
        self.poll_s = poll_s
        self.max_c_markets = max_c_markets
        self.max_new_makers = max_new_makers
        self.budget = settings.max_stake_per_arb
        self.last: dict[str, Any] = {}
        self.cycles = 0
        self.settle_every = 10
        self._held: set[tuple[str, object]] = set()
        self.rates = Rates()
        for v, amt in settings.venue_funding(tuple(sorted(TRADABLE))).items():
            ledger.set_funding(v, amt)

    async def aclose(self) -> None:
        await self.books.aclose()

    # ----- what to poll -----
    def c_groups(self) -> list[UniverseGroup]:
        with self.db.session() as s:
            q = select(UniverseGroup).where(
                UniverseGroup.status == "open",
                UniverseGroup.venue.in_(sorted(TRADABLE)),
                UniverseGroup.coverage == EXHAUSTIVE,
                or_(UniverseGroup.review_status.is_(None), UniverseGroup.review_status != "held"),
            )
            return list(s.scalars(q))

    def _markets(self, keys: list[tuple[str, str]]) -> dict[tuple[str, str], UniverseMarket]:
        out: dict[tuple[str, str], UniverseMarket] = {}
        by: dict[str, list[str]] = {}
        for v, m in keys:
            by.setdefault(v, []).append(m)
        with self.db.session() as s:
            for v, ids in by.items():
                for i in range(0, len(ids), 500):
                    q = select(UniverseMarket).where(
                        UniverseMarket.venue == v, UniverseMarket.market_id.in_(ids[i : i + 500])
                    )
                    for m in s.scalars(q):
                        out[(v, m.market_id)] = m
        return out

    def c_candidates(self) -> list[UniverseGroup]:
        """Exhaustive sets whose last known prices are within 2% of an arb on either side."""
        groups = self.c_groups()
        ms = self._markets([(g.venue, mid) for g in groups for mid in g.market_ids])
        picks = []
        for g in groups:
            rows = [ms.get((g.venue, mid)) for mid in g.market_ids]
            if any(r is None or r.status != "open" for r in rows) or len(rows) < 2:
                continue
            ya = [r.yes_ask for r in rows]
            na = [r.no_ask for r in rows]
            near = False
            if all(x for x in ya) and sum(ya) < 1.02:
                near = True
            if all(x for x in na) and sum(na) < (len(rows) - 1) + 0.02:
                near = True
            if near:
                picks.append(g)
        picks.sort(key=lambda g: len(g.market_ids))
        out, n = [], 0
        for g in picks:
            if n + len(g.market_ids) > self.max_c_markets:
                break
            out.append(g)
            n += len(g.market_ids)
        return out

    def watch(self) -> list[tuple[str, str]]:
        keys: set[tuple[str, str]] = set()
        for p in self.match.candidate_pairs():  # approved and awaiting review
            keys.add((p.venue_a, p.market_a))
            keys.add((p.venue_b, p.market_b))
        for g in self.c_candidates():
            keys.update((g.venue, mid) for mid in g.market_ids)
        return sorted(keys)

    # ----- legs from polled prices -----
    def _leg(self, m: UniverseMarket, side: str) -> SetLeg | None:
        self.books.register_fees(m.venue, m.market_id, m.extra)
        d = self.uni.depth.get((m.venue, m.market_id))
        if d and d.get(f"{side}_asks"):
            asks = [(float(p), float(q)) for p, q in d[f"{side}_asks"]]
        else:
            top = m.yes_ask if side == "yes" else m.no_ask
            if not top or not 0 < top < 1:
                return None
            asks = [(float(top), 0.0)]  # depth unknown until the book is fetched
        return SetLeg(
            venue=m.venue,
            market_id=m.market_id,
            side=side,
            asks=asks,
            fee=self.fees.for_market(m.venue, m.market_id),
            label=m.outcome,
            price_ts=_aware(m.price_ts),
            settle=_aware(m.expected_settle or m.close_time),
        )

    def _fresh(self, legs: list[SetLeg]) -> bool:
        lim = datetime.now(UTC) - timedelta(seconds=1.5 * self.poll_s)
        return all(lg.price_ts is not None and lg.price_ts >= lim for lg in legs)

    # ----- detection -----
    def detect(self) -> tuple[list[Opp], dict[str, int]]:
        stats = {"pairs": 0, "sets": 0, "stale": 0, "A": 0, "C": 0}
        opps: list[Opp] = []
        # every tradable candidate pair is priced; only approved EXACT/EQUIVALENT pairs trade.
        # The rest are recorded as shadow opportunities so the report can show what the match
        # review let through.
        pairs = self.match.candidate_pairs(("EXACT", "EQUIVALENT", "UNSURE", "MISMATCH"))
        stats["pairs"] = len(pairs)
        stats["pairs_approved"] = sum(1 for p in pairs if p.status == "approved")
        ms = self._markets(
            [(p.venue_a, p.market_a) for p in pairs] + [(p.venue_b, p.market_b) for p in pairs]
        )
        for p in pairs:
            a, b = ms.get((p.venue_a, p.market_a)), ms.get((p.venue_b, p.market_b))
            if a is None or b is None or a.status != "open" or b.status != "open":
                continue
            combos = (
                [("yes", "yes"), ("no", "no")]
                if p.orientation == "inverse"
                else [("yes", "no"), ("no", "yes")]
            )
            for sa, sb in combos:
                legs = [self._leg(a, sa), self._leg(b, sb)]
                if None in legs:
                    continue
                approved = p.status == "approved" and p.classification in ("EXACT", "EQUIVALENT")
                if approved and not self._fresh(legs):
                    stats["stale"] += 1
                    continue
                if quick_net(legs, 1.0) <= 0:
                    continue
                ev = evaluate(legs, 1.0, self.budget)
                if ev.sets == 0:
                    continue
                opps.append(
                    Opp(
                        "A",
                        opp_key("A", legs),
                        p.category,
                        p.title_a,
                        legs,
                        1.0,
                        ev,
                        gross(legs, 1.0),
                        {
                            "pair_id": p.id,
                            "classification": p.classification,
                            "pair_status": p.status,
                            "edge_cleared": bool(p.edge_cleared),
                            "status": "OK" if approved else f"SHADOW_{p.classification}",
                            "fresh": self._fresh(legs),
                        },
                    )
                )
                stats["A"] += 1
        groups = self.c_candidates()
        stats["sets"] = len(groups)
        gm = self._markets([(g.venue, mid) for g in groups for mid in g.market_ids])
        for g in groups:
            rows = [gm[(g.venue, mid)] for mid in g.market_ids if (g.venue, mid) in gm]
            n = len(rows)
            for side, payout in (("yes", 1.0), ("no", float(n - 1))):
                legs = [self._leg(r, side) for r in rows]
                if None in legs or n < 2:
                    continue
                if not self._fresh(legs):
                    stats["stale"] += 1
                    continue
                if quick_net(legs, payout) <= 0:
                    continue
                ev = evaluate(legs, payout, self.budget)
                if ev.sets == 0:
                    continue
                opps.append(
                    Opp(
                        "C",
                        opp_key("C", legs),
                        g.category,
                        g.title,
                        legs,
                        payout,
                        ev,
                        gross(legs, payout),
                        {
                            "group_id": g.id,
                            "side": side,
                            "n": n,
                            "edge_cleared": g.review_status == "approved",
                        },
                    )
                )
                stats["C"] += 1
        return opps, stats

    # ----- persistence (opportunities table, with persistence tracking) -----
    def persist(self, opps: list[Opp], hurdle: float | None = None) -> None:
        ts = now()
        seen = set()
        with self.db.session() as s:
            for o in opps:
                seen.add(o.key)
                row = s.scalar(
                    select(Opportunity).where(Opportunity.key == o.key, Opportunity.active)
                )
                if row is None:
                    row = Opportunity(
                        key=o.key,
                        first_seen=ts,
                        league=o.category,
                        event_title=o.title,
                        market_type=o.strategy + (f"-{o.ref['side']}" if o.strategy == "C" else ""),
                        venue_pair="+".join(o.venues),
                        involves_sportsbook=False,
                        data_source="live",
                        scans=0,
                    )
                    s.add(row)
                row.last_seen = ts
                row.scans += 1
                row.legs = [
                    {
                        "venue": lg.venue,
                        "market_id": lg.market_id,
                        "side": lg.side,
                        "outcome": lg.label,
                        "ask": lg.top,
                        "contracts": o.ev.sets,
                        "stake": round(p["cost"], 2),
                        "fee": round(p["fee"], 2),
                    }
                    for lg, p in zip(o.legs, o.ev.per_leg, strict=False)
                ]
                row.gross_edge = o.gross_edge
                row.net_edge = o.net_edge
                row.peak_net_edge = max(row.peak_net_edge or 0.0, o.net_edge)
                row.max_profitable_payout = o.ev.max_profitable_sets * o.payout_per_set
                row.best_profit = o.ev.profit
                row.status = o.ref.get("status", "OK")
                st = o.settle
                row.settle_at = st.astimezone(UTC).replace(tzinfo=None) if st else None
                row.days_to_settle = o.days_to_settle()
                row.annualized = o.annualized()
                row.hurdle = o.ref.get("hurdle")
                row.beats_hurdle = o.ref.get("beats_hurdle")
                row.capital = o.capital_by_venue()
                row.match_class = o.ref.get("classification") or (
                    "SAME_VENUE" if o.strategy == "C" else None
                )
                row.review_status = o.ref.get("pair_status")
            stale_strats = ("A", "C-yes", "C-no")
            for row in s.scalars(
                select(Opportunity).where(
                    Opportunity.active, Opportunity.market_type.in_(stale_strats)
                )
            ):
                if row.key not in seen:
                    row.active = False
            s.commit()

    # ----- acting -----
    def _plan(self, o: Opp) -> ExecPlan:
        legs = []
        for lg, p in zip(o.legs, o.ev.per_leg, strict=False):
            depth = sum(q for pr, q in lg.asks if pr <= p["worst"] + 1e-9)
            legs.append(
                ExLeg(lg.venue, lg.market_id, lg.side, round(p["worst"], 4), depth, lg.label)
            )
        return ExecPlan(
            o.key,
            o.ev.sets,
            legs,
            expected_profit=o.ev.profit,
            meta={
                "sport": o.category,
                "category": o.category,
                "game": o.title[:200],
                "match_id": str(o.ref.get("pair_id") or o.ref.get("group_id") or ""),
                "edge_gross": round(o.gross_edge, 6),
                "edge_net": round(o.net_edge, 6),
                "venue_pair": "+".join(o.venues),
                "payout_per_set": o.payout_per_set,
                "data_source": "live",
                "settle_at": o.settle.isoformat() if o.settle else None,
                "days_to_settle": o.days_to_settle(),
                "capital": o.capital_by_venue(),
                **o.ref,
            },
        )

    def _hold(self, o: Opp) -> bool:
        """Edge above 10%: likely a mismatch or a coverage error. Send it to review.
        Returns True only the first time a pair or set is held."""
        o.ref["status"] = "HELD_EDGE"
        ref = (
            ("pair", o.ref.get("pair_id")) if o.strategy == "A" else ("set", o.ref.get("group_id"))
        )
        if ref in self._held:
            return False
        self._held.add(ref)
        if o.strategy == "A":
            self.match.flag_edge(o.ref["pair_id"], o.net_edge)
        else:
            with self.db.session() as s:
                g = s.get(UniverseGroup, o.ref["group_id"])
                if g is not None:
                    g.review_status = "held"
                    g.review_note = (
                        f"edge {o.net_edge:.1%} on the {o.ref['side'].upper()} side at "
                        f"{now():%Y-%m-%d %H:%M} UTC: check the outcome list covers everything"
                    )
                    s.commit()
        log.warning("held for review (edge %.1f%%): %s %s", o.net_edge * 100, o.strategy, o.title)
        return True

    def price(self, opps: list[Opp]) -> list[Opp]:
        """Attach hurdle and annualized return; rank by annualized return, best first."""
        for o in opps:
            h = self.rates.hurdle(o.venues)
            ann = o.annualized()
            o.ref["hurdle"] = round(h, 6)
            o.ref["annualized"] = None if ann is None else round(ann, 6)
            o.ref["beats_hurdle"] = ann is not None and ann >= h
        return sorted(opps, key=lambda o: -(o.ref.get("annualized") or -1e9))

    def cash_ok(self, o: Opp) -> tuple[bool, str]:
        """Money cannot move between venues mid-trade: each venue must fund its own legs."""
        cash = self.ledger.venue_cash()
        resting = self.ledger.resting_by_venue()
        for v, need in o.capital_by_venue().items():
            free = cash.get(v, 0.0) - resting.get(v, 0.0)
            if free + 1e-9 < need:
                return False, f"NO_CASH:{v} needs {need:.2f}, free {free:.2f}"
        return True, ""

    async def act(self, opps: list[Opp], eligible) -> dict[str, int]:
        st = {"trades_A": 0, "trades_C": 0, "held": 0, "below_hurdle": 0, "no_cash": 0}
        for o in opps:
            shadow = str(o.ref.get("status", "")).startswith("SHADOW_")
            if (
                o.net_edge > EDGE_REVIEW
                and not o.ref.get("edge_cleared")
                and (o.strategy == "C" or o.ref.get("classification") in ("EXACT", "EQUIVALENT"))
            ):
                if self._hold(o):
                    st["held"] += 1
                continue
            if shadow:
                continue  # not approved: recorded, never traded
            if o.net_edge < self.s.min_net_edge_pct / 100.0:
                continue
            if not o.ref.get("beats_hurdle", True):
                st["below_hurdle"] += 1
                continue
            ok, why = self.cash_ok(o)
            if not ok:
                st["no_cash"] += 1
                log.info("skip %s %s: %s", o.strategy, o.title[:60], why)
                continue
            if not self.execute or self.risk.killed or not eligible(o):
                continue
            if self.ledger.has_trade(o.key, o.strategy):
                continue
            plan = self._plan(o)
            if o.strategy == "A":
                await taker_taker(plan, self.broker, self.risk, self.ledger)
                st["trades_A"] += 1
            else:
                await taker_set(plan, self.broker, self.risk, self.ledger, "C")
                st["trades_C"] += 1
        return st

    async def maker_scan(self, eligible_pair) -> int:
        """Strategy B on approved pairs: quote a bid on one venue that locks the minimum edge
        against the other venue's current ask; at most one resting quote per pair."""
        busy = {str(t["meta"].get("game_id")) for t in self.ledger.open_makers()}
        started = 0
        min_edge = self.s.min_net_edge_pct / 100.0
        pairs = self.match.tradable_pairs()
        ms = self._markets(
            [(p.venue_a, p.market_a) for p in pairs] + [(p.venue_b, p.market_b) for p in pairs]
        )
        for p in pairs:
            if started >= self.max_new_makers or f"pair{p.id}" in busy or not eligible_pair(p):
                continue
            a, b = ms.get((p.venue_a, p.market_a)), ms.get((p.venue_b, p.market_b))
            if a is None or b is None:
                continue
            combos = (
                [("yes", "yes"), ("no", "no")]
                if p.orientation == "inverse"
                else [("yes", "no"), ("no", "yes")]
            )
            # each combination can be quoted on either venue; take the first that works
            specs = [(a, sa, b, sb) for sa, sb in combos] + [(b, sb, a, sa) for sa, sb in combos]
            for mk, sm, tk, st in specs:
                m_bid = mk.yes_bid if sm == "yes" else mk.no_bid
                m_ask = mk.yes_ask if sm == "yes" else mk.no_ask
                t_ask = tk.yes_ask if st == "yes" else tk.no_ask
                if not t_ask or not 0 < t_ask < 1:
                    continue
                self.books.register_fees(mk.venue, mk.market_id, mk.extra)
                self.books.register_fees(tk.venue, tk.market_id, tk.extra)
                settle = max(
                    (x for x in (_aware(mk.expected_settle), _aware(tk.expected_settle)) if x),
                    default=None,
                )
                need = min_edge
                if settle is not None:  # the locked edge must also clear the hurdle, annualized
                    days = max((settle - datetime.now(UTC)).total_seconds() / 86400, 1 / 24)
                    need = max(min_edge, self.rates.hurdle([mk.venue, tk.venue]) * days / 365)
                price = maker_price(m_bid, m_ask, t_ask, self.fees, mk.venue, tk.venue, need)
                if price is None:
                    continue
                n = int(self.budget // (price + t_ask))
                if n < 1:
                    continue
                plan = ExecPlan(
                    f"B|pair{p.id}|{mk.venue}:{sm}",
                    n,
                    [],
                    meta={
                        "sport": p.category,
                        "category": p.category,
                        "game": p.title_a[:200],
                        "match_id": f"pair{p.id}",
                        "venue_pair": "+".join(sorted({mk.venue, tk.venue})),
                        "edge_gross": round(1.0 / (price + t_ask) - 1.0, 6),
                        "edge_net": None,
                        "pair_id": p.id,
                        "data_source": "live",
                    },
                )
                await start_maker(
                    plan,
                    ExLeg(mk.venue, mk.market_id, sm, price, label=mk.outcome),
                    ExLeg(tk.venue, tk.market_id, st, t_ask, label=tk.outcome),
                    self.broker,
                    self.risk,
                    self.ledger,
                )
                started += 1
                break
        return started

    async def cycle(self, eligible=lambda o: True, eligible_pair=lambda p: True) -> dict:
        opps, st = self.detect()
        opps = self.price(opps)
        st["beat_hurdle"] = sum(1 for o in opps if o.ref.get("beats_hurdle"))
        for o in opps:
            if o.net_edge > EDGE_REVIEW and not str(o.ref.get("status", "")).startswith("SHADOW_"):
                o.ref["status"] = "HELD_EDGE"
        self.persist(opps)
        acted = await self.act(opps, eligible)
        st.update(acted)
        if self.execute and not self.risk.killed:
            st["makers_B"] = await self.maker_scan(eligible_pair)
            st["maker_updates"] = await poll_makers(self.broker, self.ledger)
        st["marks"] = await mark_to_market(self.ledger, self.books, self.fees)
        self.cycles += 1
        if self.cycles % self.settle_every == 0:
            # positions due within 6h every settle_every cycles; everything once a day
            full = self.cycles % max(1, int(86400 / self.poll_s)) == 0
            st["settlement"] = await settle(self.ledger, self.books, None if full else 6.0)
        st["book_failures"] = dict(self.books.failures)
        self.last = st
        log.info("all-markets cycle: %s", st)
        return st


def pair_by_id(db: DB, pid: int) -> PairReview | None:
    with db.session() as s:
        return s.get(PairReview, pid)
