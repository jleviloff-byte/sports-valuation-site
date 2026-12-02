"""Scanner: poll venues, match events, detect arbs, persist with persistence tracking,
emit manual bet slips for sportsbook legs, and paper/demo execute exchange-only arbs."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import statistics
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import product
from typing import Any

from sqlalchemy import select

from arb.config import Settings
from arb.execution.broker import Broker, PaperBroker
from arb.execution.strategies import (
    ExecPlan,
    ExLeg,
    maker_price,
    poll_makers,
    start_maker,
    taker_taker,
)
from arb.ledger.jobs import mark_to_market, settle
from arb.ledger.store import Ledger
from arb.matching.events import EventMatch, match_events
from arb.matching.rules import RULES_MISMATCH, compare_rules
from arb.math.arb import Leg, LegKind, find_arb
from arb.math.fees import FeeRegistry
from arb.math.odds import decimal_to_american
from arb.models import BinaryBook, Market, Quote
from arb.risk.manager import RiskManager
from arb.safety import mode_label
from arb.storage.db import DB, BetSlip, Opportunity, ReviewItem, ScanCycle, ScanSample, now
from arb.venues.base import TradingConnector, VenueConnector
from arb.venues.http import VenueHTTP

log = logging.getLogger(__name__)
EXCHANGES = {"kalshi", "polymarket_us"}
LOOKBACK_H = 4.0  # a game that started up to 4h ago counts as in progress while its market is open
ALLMARKET_TYPES = ("A", "C-yes", "C-no")  # rows owned by the all-markets engine
MIN_GROSS = 1e-6  # a sum of exactly 1.00 can come out as +1e-16 in floats; that is not an edge


@dataclass
class QuoteRef:
    quote: Quote
    market: Market
    canon_outcome: str  # team canonical name, "Over", "Under"
    side: str = ""  # exchange side 'yes' / 'no'
    exchange_market_id: str = ""

    @property
    def venue(self) -> str:
        return self.quote.venue


@dataclass
class CanonMarket:
    match: EventMatch
    mtype: str  # "winner", "spread", "total"
    line: float | None
    quotes: dict[str, list[QuoteRef]] = field(default_factory=dict)  # outcome -> quotes


@dataclass
class Candidate:
    key: str
    cm: CanonMarket
    refs: list[QuoteRef]
    result: Any
    status: str
    rules_notes: list[str]

    @property
    def venues(self) -> list[str]:
        return [r.venue for r in self.refs]

    @property
    def exchange_only(self) -> bool:
        return all(v in EXCHANGES for v in self.venues)


class Scanner:
    def __init__(
        self,
        connectors: dict[str, VenueConnector],
        settings: Settings,
        db: DB,
        fees: FeeRegistry | None = None,
        budget: float | None = None,
        execute: bool = True,
        recorder=None,
        window_min: float | None = None,
    ):
        self.c = connectors
        self.s = settings
        self.db = db
        self.fees = fees or FeeRegistry(state=settings.state)
        self.budget = budget or settings.max_stake_per_arb
        self.risk = RiskManager(settings, db)
        self.execute = execute
        for conn in connectors.values():
            if hasattr(conn, "fees"):
                conn.fees = self.fees
        self._books: dict[tuple[str, str], BinaryBook] = {}
        self.rec = (
            recorder
            if recorder is not None
            else Ledger(settings.ledger_path, settings.paper_bankroll)
        )
        self.cycles = 0
        self.settle_every = 5
        self.window_min = window_min
        self.period_s: float | None = None
        self.cycle_hist: deque[float] = deque(maxlen=20)
        self.stale_rejected = 0
        self.stale_quotes_skipped = 0
        self._cycle_t0 = time.monotonic()
        self._window_counts: dict[str, int] = {}
        self.risk.exposure_fn = self.rec.exposure_24h
        self.broker: Broker = self._make_broker()
        self.last_stats: dict[str, Any] = {}

    # ----- book source for paper broker -----
    async def get_book(self, venue: str, market_id: str) -> BinaryBook:
        conn = self.c[venue]
        book = await conn.get_book(market_id)  # type: ignore[attr-defined]
        self._books[(venue, market_id)] = book
        return book

    async def get_trades(self, venue: str, market_id: str, since) -> list[dict]:
        conn = self.c.get(venue)
        if conn is None or not hasattr(conn, "get_trades"):
            return []  # Polymarket US has no public trade feed
        try:
            return await conn.get_trades(market_id, since)
        except Exception as e:  # noqa: BLE001
            log.warning("%s trades failed: %s", venue, type(e).__name__)
            return []

    async def get_result(self, venue: str, market_id: str) -> dict | None:
        conn = self.c.get(venue)
        if conn is None or not hasattr(conn, "get_result"):
            return None
        return await conn.get_result(market_id)

    def _make_broker(self) -> Broker:
        mode = self.risk.effective_mode()
        if mode == "paper":
            return PaperBroker(self, self.fees, trades=self)
        from arb.execution.broker import ConnectorBroker

        trading = {k: v for k, v in self.c.items() if isinstance(v, TradingConnector)}
        return ConnectorBroker(mode, trading, paper=PaperBroker(self, self.fees, trades=self))

    @property
    def data_source(self) -> str:
        fx = [getattr(c, "using_fixtures", False) for c in self.c.values()]
        return "fixtures" if any(fx) else "live"

    # ----- gather -----
    def in_window(self, m: EventMatch, at: datetime | None = None) -> bool:
        """Game in progress (started within LOOKBACK_H) or starting within window_min."""
        if self.window_min is None:
            return True
        at = at or datetime.now(UTC)
        poly = m.members.get("polymarket_us")  # exact start time; Kalshi's is estimated
        start = (poly.start_time if poly else m.start_time).astimezone(UTC)
        return at - timedelta(hours=LOOKBACK_H) <= start <= at + timedelta(minutes=self.window_min)

    async def gather(self) -> list[CanonMarket]:
        async def listing(key: str, conn) -> list:
            try:
                return await conn.list_events()
            except Exception as e:  # noqa: BLE001
                log.warning("%s list_events failed: %s", key, type(e).__name__)
                return []

        keys = list(self.c)
        res = await asyncio.gather(*(listing(k, self.c[k]) for k in keys))
        per_venue_events = dict(zip(keys, res, strict=True))
        events = [e for r in res for e in r]
        matches = match_events(events, anchor_venue="odds_api")
        cross_all = [m for m in matches if len(m.members) > 1]
        matches = [m for m in matches if len(m.members) < 2 or self.in_window(m)]
        cross = [m for m in matches if len(m.members) > 1]

        async def prefetch(key: str, conn) -> None:
            evs = [m.members[key] for m in cross if key in m.members]
            try:
                await conn.prefetch(evs)
            except Exception as e:  # noqa: BLE001
                log.warning("%s prefetch failed: %s", key, type(e).__name__)

        await asyncio.gather(*(prefetch(k, c) for k, c in self.c.items() if hasattr(c, "prefetch")))
        self._window_counts = {"games_all": len(cross_all), "games_in_window": len(cross)}
        cms: dict[tuple, CanonMarket] = {}
        for m in matches:
            if len(m.members) < 2:
                continue
            if not m.auto_ok:
                self._queue_review(m)
            for venue, ev in m.members.items():
                conn = self.c[venue]
                for mk in await conn.get_markets(ev):
                    for q in await conn.get_quotes(mk):
                        ref = self._canon(m, mk, q)
                        if ref is None:
                            continue
                        mtype = (
                            "winner"
                            if mk.market_type in {"moneyline", "binary_winner"}
                            else mk.market_type
                        )
                        line = mk.line if mtype != "winner" else None
                        ck = (m.match_id, mtype, line)
                        cm = cms.setdefault(ck, CanonMarket(m, mtype, line))
                        cm.quotes.setdefault(ref.canon_outcome, []).append(ref)
        self.last_stats = {
            "events_per_venue": {k: len(v) for k, v in per_venue_events.items()},
            "matches": len(matches),
            "cross_venue_matches": sum(1 for m in matches if len(m.members) > 1),
            **self._window_counts,
            "markets": len(cms),
        }
        return list(cms.values())

    def _canon(self, m: EventMatch, mk: Market, q: Quote) -> QuoteRef | None:
        if mk.market_type in {"total"}:
            return QuoteRef(q, mk, q.outcome_key)
        if mk.market_type == "binary_winner":
            # outcome_key "yes:<team>" or "no:<team>"
            side, team = q.outcome_key.split(":", 1)
            t = m.team_key(team)
            if t is None:
                return None
            if side == "no":
                t = m.away if t == m.home else m.home
            return QuoteRef(q, mk, t, side=side, exchange_market_id=mk.venue_market_id)
        t = m.team_key(q.outcome_key)
        return QuoteRef(q, mk, t) if t else None

    # ----- near-miss sampling -----
    def _eff_price(self, r: QuoteRef) -> float:
        """Per-$1-payout cost incl. taker fee (exchanges) at 100 contracts; books: 1/decimal."""
        p = 1.0 / r.quote.decimal_odds
        if r.venue in EXCHANGES:
            fee = self.fees.for_market(r.venue, r.exchange_market_id).exchange_fee(100, p) / 100
            return p + fee
        return p

    def sample(self, cms: list[CanonMarket]) -> list[ScanSample]:
        rows = []
        ts = now()
        for cm in cms:
            outs = sorted(cm.quotes)
            if len(outs) != 2:
                continue
            best = None
            for ra, rb in product(cm.quotes[outs[0]], cm.quotes[outs[1]]):
                if ra.venue == rb.venue:
                    continue
                gs = 1 / ra.quote.decimal_odds + 1 / rb.quote.decimal_odds
                ns = self._eff_price(ra) + self._eff_price(rb)
                if best is None or gs < best[0]:
                    best = (gs, ns, "+".join(sorted({ra.venue, rb.venue})))
            if best:
                rows.append(
                    ScanSample(
                        ts=ts,
                        match_id=cm.match.match_id,
                        league=cm.match.league,
                        market_type=cm.mtype,
                        venue_pair=best[2],
                        best_sum=best[0],
                        best_net_sum=best[1],
                        data_source=self.data_source,
                    )
                )
        with self.db.session() as s:
            s.add_all(rows)
            s.commit()
        return rows

    # ----- detect -----
    def candidates(self, cm: CanonMarket) -> list[Candidate]:
        outs = sorted(cm.quotes)
        if len(outs) != 2:  # pro US sports winner/spread/total markets are 2-way
            return []
        a_refs, b_refs = cm.quotes[outs[0]], cm.quotes[outs[1]]
        out: list[Candidate] = []
        for ra, rb in product(a_refs, b_refs):
            if ra.venue == rb.venue:
                continue
            if cm.mtype == "spread" and (ra.quote.outcome_key == rb.quote.outcome_key):
                continue
            legs = [self._leg(ra), self._leg(rb)]
            if 1 / legs[0].decimal_odds + 1 / legs[1].decimal_odds >= 1.0:
                continue
            res = find_arb(legs, budget=self.budget)
            ok, notes = compare_rules(
                [r.market.rules_key for r in (ra, rb)], league=cm.match.league
            )
            status = "OK" if ok else RULES_MISMATCH
            if not cm.match.auto_ok:
                status = "REVIEW"
            key = hashlib.sha1(
                "|".join(
                    [
                        cm.match.match_id,
                        cm.mtype,
                        str(cm.line),
                        f"{ra.venue}:{ra.side}:{ra.canon_outcome}",
                        f"{rb.venue}:{rb.side}:{rb.canon_outcome}",
                    ]
                ).encode()
            ).hexdigest()[:16]
            out.append(Candidate(key, cm, [ra, rb], res, status, notes))
        return out

    def _leg(self, r: QuoteRef) -> Leg:
        fee = self.fees.for_market(r.venue, r.exchange_market_id or r.market.venue_market_id)
        if r.venue in EXCHANGES:
            asks = [(lv.price, lv.size) for lv in r.quote.asks] or None
            return Leg(
                r.canon_outcome,
                r.venue,
                LegKind.EXCHANGE,
                r.quote.decimal_odds,
                fee=fee,
                asks=asks,
                market_id=r.exchange_market_id,
            )
        return Leg(
            r.canon_outcome,
            r.venue,
            LegKind.SPORTSBOOK,
            r.quote.decimal_odds,
            fee=fee,
            max_stake=r.quote.max_stake,
            market_id=r.market.venue_market_id,
        )

    async def refine(self, cands: list[Candidate]) -> list[Candidate]:
        """Re-price gross-positive candidates on fresh full-depth books before sizing.

        All needed books are fetched in parallel; each venue's token bucket keeps the rate.
        A failed fetch leaves the older cached book (with its old timestamp), which the
        stale-price check then rejects.
        """
        keys = {
            (r.venue, r.exchange_market_id)
            for c in cands
            if c.result.gross_edge > MIN_GROSS
            for r in c.refs
            if r.venue in EXCHANGES
        }

        async def fetch(k):
            try:
                return k, await self.get_book(*k)
            except Exception as e:  # noqa: BLE001
                log.warning("book refresh failed %s: %s", k, type(e).__name__)
                return k, None

        refreshed = dict(await asyncio.gather(*(fetch(k) for k in keys)))
        out = []
        for c in cands:
            if c.result.gross_edge <= MIN_GROSS:
                out.append(c)
                continue
            new_refs = []
            for r in c.refs:
                if r.venue not in EXCHANGES:
                    new_refs.append(r)
                    continue
                book = refreshed.get((r.venue, r.exchange_market_id))
                asks = book.asks(r.side) if book else []
                if not asks or not 0 < asks[0].price < 1:
                    break
                q = r.quote.model_copy(
                    update={
                        "asks": asks[:50],
                        "best_ask": asks[0].price,
                        "decimal_odds": 1.0 / asks[0].price,
                        "best_bid": book.best_bid(r.side),
                        "ts": book.ts,
                    }
                )
                new_refs.append(
                    QuoteRef(q, r.market, r.canon_outcome, r.side, r.exchange_market_id)
                )
            if len(new_refs) != len(c.refs):
                continue
            legs = [self._leg(r) for r in new_refs]
            c.refs, c.result = new_refs, find_arb(legs, budget=self.budget)
            out.append(c)
        return out

    # ----- price age -----
    @property
    def stale_after_s(self) -> float:
        """One full scan cycle: median of recent measured cycles (period if none yet)."""
        if self.cycle_hist:
            return max(statistics.median(self.cycle_hist), 1.0)
        return self.period_s or 60.0

    def price_age_s(self, r: QuoteRef, at: datetime | None = None) -> float:
        at = at or datetime.now(UTC)
        ts = r.quote.ts if r.quote.ts.tzinfo else r.quote.ts.replace(tzinfo=UTC)
        return (at - ts).total_seconds()

    def is_stale(self, refs: list[QuoteRef]) -> bool:
        # A price fetched at the start of this scan is never older than this scan.
        lim = max(self.stale_after_s, time.monotonic() - self._cycle_t0)
        return any(self.price_age_s(r) > lim for r in refs)

    def peek_book(self, venue: str, market_id: str) -> BinaryBook | None:
        conn = self.c.get(venue)
        return (
            conn.peek_book(market_id) if conn is not None and hasattr(conn, "peek_book") else None
        )

    def _http_totals(self) -> dict[str, Counter]:
        out: dict[str, Counter] = {}
        for key, conn in self.c.items():
            tot: Counter = Counter()
            seen = set()
            for v in vars(conn).values():
                if isinstance(v, VenueHTTP) and id(v) not in seen:
                    seen.add(id(v))
                    tot.update(v.stats)
            out[key] = tot
        return out

    # ----- persist -----
    def persist(self, cands: list[Candidate]) -> list[Opportunity]:
        ts = now()
        seen, saved = set(), []
        with self.db.session() as s:
            for c in cands:
                if c.result.gross_edge <= MIN_GROSS:
                    continue
                seen.add(c.key)
                ev = c.result.evaluation
                legs = [
                    {
                        "venue": r.venue,
                        "outcome": r.canon_outcome,
                        "side": r.side,
                        "market_id": r.exchange_market_id or r.market.venue_market_id,
                        "decimal": round(r.quote.decimal_odds, 4),
                        "american": round(decimal_to_american(r.quote.decimal_odds)),
                        "stake": round(f.stake, 2),
                        "fee": round(f.fee, 2),
                        "contracts": f.contracts,
                        "rules_key": r.market.rules_key,
                    }
                    for r, f in zip(c.refs, ev.fills or [None] * 2, strict=False)
                    if f
                ]
                opp = s.scalar(
                    select(Opportunity).where(Opportunity.key == c.key, Opportunity.active)
                )
                m = c.cm.match
                if opp is None:
                    opp = Opportunity(
                        key=c.key,
                        first_seen=ts,
                        league=m.league,
                        event_title=f"{m.away} @ {m.home}",
                        market_type=c.cm.mtype,
                        line=c.cm.line,
                        venue_pair="+".join(sorted(set(c.venues))),
                        involves_sportsbook=not c.exchange_only,
                        data_source=self.data_source,
                        scans=0,
                    )
                    s.add(opp)
                opp.last_seen = ts
                opp.scans += 1
                opp.legs = legs
                opp.gross_edge = c.result.gross_edge
                opp.net_edge = c.result.net_edge
                opp.peak_net_edge = max(opp.peak_net_edge or 0.0, c.result.net_edge)
                opp.max_profitable_payout = c.result.max_profitable_payout
                opp.best_profit = c.result.best_profit
                opp.status = c.status
                st = m.start_time.astimezone(UTC) + timedelta(hours=3)  # game end, roughly
                opp.settle_at = st.replace(tzinfo=None)
                opp.days_to_settle = max((st - datetime.now(UTC)).total_seconds() / 86400, 1 / 24)
                opp.annualized = c.result.net_edge * 365 / opp.days_to_settle
                saved.append(opp)
            # only sports-scanner rows: all-markets rows (A, C-*) share the table
            for opp in s.scalars(
                select(Opportunity).where(
                    Opportunity.active, Opportunity.market_type.not_in(ALLMARKET_TYPES)
                )
            ):
                if opp.key not in seen:
                    opp.active = False
            s.commit()
        return saved

    def _queue_review(self, m: EventMatch) -> None:
        with self.db.session() as s:
            if s.scalar(select(ReviewItem).where(ReviewItem.match_id == m.match_id)):
                return
            s.add(
                ReviewItem(
                    match_id=m.match_id,
                    league=m.league,
                    title=f"{m.away} @ {m.home}",
                    members={
                        v: f"{e.away_team} @ {e.home_team} {e.start_time:%m-%d %H:%M}"
                        for v, e in m.members.items()
                    },
                    confidence=round(m.confidence, 3),
                    reason="; ".join(m.notes),
                )
            )
            s.commit()

    # ----- act -----
    def _already(self, model, key: str, **filters) -> bool:
        with self.db.session() as s:
            q = select(model).where(model.opp_key == key)
            for k, v in filters.items():
                q = q.where(getattr(model, k) == v)
            return s.scalar(q) is not None

    def emit_bet_slips(self, c: Candidate) -> int:
        if self._already(BetSlip, c.key):
            return 0
        ev = c.result.evaluation
        n = 0
        with self.db.session() as s:
            for r, f in zip(c.refs, ev.fills, strict=False):
                if r.venue in EXCHANGES:
                    continue
                start = r.market.closes_at or c.cm.match.start_time
                s.add(
                    BetSlip(
                        opp_key=c.key,
                        book=r.venue,
                        event_title=f"{c.cm.match.away} @ {c.cm.match.home}",
                        market=c.cm.mtype + (f" {c.cm.line:+g}" if c.cm.line is not None else ""),
                        side=r.quote.outcome_key,
                        decimal_odds=r.quote.decimal_odds,
                        american_odds=round(decimal_to_american(r.quote.decimal_odds)),
                        stake=f.stake,
                        fee=f.fee,
                        expires_est=min(now() + timedelta(minutes=3), start.replace(tzinfo=None)),
                    )
                )
                n += 1
            s.commit()
        return n

    def plan_for(self, c: Candidate) -> ExecPlan | None:
        ev = c.result.evaluation
        if not ev.feasible:
            return None
        contracts = int(ev.fills[0].contracts)
        legs = []
        for r, f in zip(c.refs, ev.fills, strict=False):
            depth_lv = [lv for lv in r.quote.asks] or []
            worst = max((p for p, _ in self._walked(r, contracts)), default=f.avg_price)
            legs.append(
                ExLeg(
                    r.venue,
                    r.exchange_market_id,
                    r.side,
                    round(worst, 4),
                    depth_at_limit=sum(lv.size for lv in depth_lv if lv.price <= worst + 1e-9),
                    label=r.canon_outcome,
                )
            )
        return ExecPlan(
            c.key,
            contracts,
            legs,
            expected_profit=ev.min_profit,
            data_source=self.data_source,
            meta=self._meta(c.cm, c.result.gross_edge, c.result.net_edge, c.key),
        )

    def _meta(self, cm: CanonMarket, gross: float, net: float, key: str) -> dict:
        with self.db.session() as s:
            first = s.scalar(select(Opportunity.first_seen).where(Opportunity.key == key))
        m = cm.match
        return {
            "sport": m.league,
            "game": f"{m.away} @ {m.home}",
            "match_id": m.match_id,
            "edge_gross": round(gross, 6),
            "edge_net": round(net, 6),
            "detected_at": (first or now()).isoformat(),
            "data_source": self.data_source,
        }

    @staticmethod
    def _walked(r: QuoteRef, contracts: int):
        rem, used = contracts, []
        for lv in sorted(r.quote.asks, key=lambda x: x.price):
            if rem <= 0:
                break
            used.append((lv.price, min(rem, lv.size)))
            rem -= lv.size
        return used or [(r.quote.best_ask or 1 / r.quote.decimal_odds, contracts)]

    async def act(self, cands: list[Candidate]) -> dict[str, int]:
        stats = {"bet_slips": 0, "trades_A": 0, "makers_B": 0}
        min_edge = self.s.min_net_edge_pct / 100.0
        for c in cands:
            if not c.result.is_arb or c.result.net_edge < min_edge:
                continue
            if not c.exchange_only:
                stats["bet_slips"] += self.emit_bet_slips(c)
                continue
            if not self.execute or c.status != "OK":
                continue
            if self.rec.has_trade(c.key, "A"):
                continue
            plan = self.plan_for(c)
            if plan and plan.contracts > 0:
                await taker_taker(plan, self.broker, self.risk, self.rec)
                stats["trades_A"] += 1
        if self.execute:
            stats["makers_B"] += await self.maker_scan()
        return stats

    async def maker_scan(self, max_new: int = 5) -> int:
        """Strategy B: rest a bid where taker-taker is not an arb but maker-taker is.

        Candidates are ranked by locked edge; at most one resting order per game and
        `max_new` new orders per cycle; stops when the exposure caps would be breached.
        """
        min_edge = self.s.min_net_edge_pct / 100.0
        busy = {t["meta"].get("game_id") for t in self.rec.open_makers()}
        found = []
        for cm in getattr(self, "_last_cms", []):
            if cm.mtype != "winner" or not cm.match.auto_ok or cm.match.match_id in busy:
                continue
            outs = sorted(cm.quotes)
            if len(outs) != 2:
                continue
            for oa, ob in (outs, outs[::-1]):
                for rm, rt in product(cm.quotes[oa], cm.quotes[ob]):
                    if rm.venue not in EXCHANGES or rt.venue not in EXCHANGES:
                        continue
                    if rm.venue == rt.venue or rt.quote.best_ask is None:
                        continue
                    if self.is_stale([rm, rt]):
                        self.stale_quotes_skipped += 1
                        continue
                    ok, _ = compare_rules(
                        [rm.market.rules_key, rt.market.rules_key], league=cm.match.league
                    )
                    if not ok:
                        continue
                    p = maker_price(
                        rm.quote.best_bid,
                        rm.quote.best_ask,
                        rt.quote.best_ask,
                        self.fees,
                        rm.venue,
                        rt.venue,
                        min_edge,
                    )
                    if p is None:
                        continue
                    ta = rt.quote.best_ask
                    fm = self.fees.for_market(rm.venue, rm.exchange_market_id)
                    ft = self.fees.for_market(rt.venue, rt.exchange_market_id)
                    cost = (
                        p
                        + ta
                        + (fm.exchange_fee(100, p, maker=True) + ft.exchange_fee(100, ta)) / 100
                    )
                    found.append(((1 - cost) / cost, cm, rm, rt, p, oa, ob))
        found.sort(key=lambda x: -x[0])
        started, used = 0, set()
        for edge, cm, rm, rt, p, oa, ob in found:
            if started >= max_new:
                break
            if cm.match.match_id in used:
                continue
            ta = rt.quote.best_ask
            contracts = int(self.budget // (p + ta))
            if contracts < 1:
                continue
            est = contracts * (p + ta)
            try:
                self.risk.check_trade(est, self.broker.mode)
            except Exception:  # noqa: BLE001  caps reached: stop starting new makers
                break
            key = hashlib.sha1(
                f"B|{cm.match.match_id}|{rm.venue}:{rm.side}:{oa}|"
                f"{rt.venue}:{rt.side}:{ob}".encode()
            ).hexdigest()[:16]
            gross = 1.0 / (p + ta) - 1.0
            plan = ExecPlan(
                key,
                contracts,
                [],
                data_source=self.data_source,
                meta=self._meta(cm, gross, edge, key)
                | {"venue_pair": "+".join(sorted({rm.venue, rt.venue}))},
            )
            await start_maker(
                plan,
                ExLeg(rm.venue, rm.exchange_market_id, rm.side, p, label=oa),
                ExLeg(rt.venue, rt.exchange_market_id, rt.side, ta, label=ob),
                self.broker,
                self.risk,
                self.rec,
            )
            used.add(cm.match.match_id)
            started += 1
        return started

    # ----- loop -----
    async def scan_once(self) -> dict[str, Any]:
        t0 = self._cycle_t0 = time.monotonic()
        http0 = self._http_totals()
        if self.risk.killed:
            log.warning("kill switch engaged: scanning only, no execution")
        cms = await self.gather()
        self._last_cms = cms
        self.stale_rejected = 0
        self.stale_quotes_skipped = 0
        cands = [c for cm in cms for c in self.candidates(cm)]
        cands = await self.refine(cands)
        fresh = []
        for c in cands:
            if c.result.gross_edge > MIN_GROSS and self.is_stale(c.refs):
                self.stale_rejected += 1
                continue
            fresh.append(c)
        cands = fresh
        saved = self.persist(cands)
        samples = self.sample(cms)
        stats: dict[str, Any] = dict(self.last_stats)
        if samples:
            sums = sorted(x.best_sum for x in samples)
            stats["best_sum_min"] = round(sums[0], 4)
            stats["best_sum_median"] = round(sums[len(sums) // 2], 4)
        stats["candidates"] = len(cands)
        stats["arbs_gross"] = len(saved)
        stats["arbs_net"] = sum(1 for c in cands if c.result.is_arb)
        if not self.risk.killed:
            stats.update(await self.act(cands))
            stats["maker_updates"] = await poll_makers(self.broker, self.rec)
        if isinstance(self.rec, Ledger):
            stats["marks"] = await mark_to_market(self.rec, self, self.fees)
            if self.settle_every and self.cycles % self.settle_every == 0:
                stats["settlement"] = await settle(self.rec, self)
            stats["paper_account"] = {
                k: v
                for k, v in self.rec.summary().items()
                if k in {"cash", "equity_bid", "realized_pnl", "open_trades"}
            }
        self.cycles += 1
        cycle = time.monotonic() - t0
        self.cycle_hist.append(cycle)
        http1 = self._http_totals()
        delta = {
            k: {c: http1[k][c] - http0.get(k, Counter())[c] for c in ("requests", "429")}
            for k in http1
        }
        stats["cycle_s"] = round(cycle, 2)
        stats["stale_after_s"] = round(self.stale_after_s, 1)
        stats["stale_rejected"] = self.stale_rejected
        stats["stale_maker_quotes_skipped"] = self.stale_quotes_skipped
        stats["http"] = delta
        self.record_cycle(cycle, delta, stats)
        log.info(
            "scan cycle %.1fs | games in window %s/%s | candidates %s | stale rejected %s "
            "(+%s maker quotes) | "
            "polymarket 429s %s/%s req | kalshi 429s %s/%s req",
            cycle,
            stats.get("games_in_window"),
            stats.get("games_all"),
            stats.get("candidates"),
            self.stale_rejected,
            self.stale_quotes_skipped,
            delta.get("polymarket_us", {}).get("429", 0),
            delta.get("polymarket_us", {}).get("requests", 0),
            delta.get("kalshi", {}).get("429", 0),
            delta.get("kalshi", {}).get("requests", 0),
        )
        stats["data_source"] = self.data_source
        stats["mode"] = mode_label(self.broker.mode)
        return stats

    def record_cycle(self, cycle: float, delta: dict, stats: dict) -> None:
        with self.db.session() as s:
            s.add(
                ScanCycle(
                    cycle_s=round(cycle, 3),
                    period_s=self.period_s,
                    games_in_window=stats.get("games_in_window", 0) or 0,
                    candidates=stats.get("candidates", 0) or 0,
                    stale_rejected=self.stale_rejected,
                    stale_quotes_skipped=self.stale_quotes_skipped,
                    stale_after_s=round(self.stale_after_s, 2),
                    poly_requests=delta.get("polymarket_us", {}).get("requests", 0),
                    poly_429=delta.get("polymarket_us", {}).get("429", 0),
                    kalshi_requests=delta.get("kalshi", {}).get("requests", 0),
                    kalshi_429=delta.get("kalshi", {}).get("429", 0),
                    window_min=self.window_min,
                )
            )
            s.commit()

    async def loop(
        self, interval_s: float = 30.0, duration_s: float | None = None, on_cycle=None
    ) -> None:
        """Start a scan every `interval_s` seconds (a period, not a sleep). If a scan takes
        longer than the period, the next one starts right away."""
        self.period_s = interval_s
        loop = asyncio.get_event_loop()
        start = loop.time()
        while True:
            t = loop.time()
            try:
                st = await self.scan_once()
                if on_cycle:
                    on_cycle(st)
            except Exception:
                log.exception("scan cycle failed")
            if duration_s and loop.time() - start >= duration_s:
                break
            await asyncio.sleep(max(0.0, interval_s - (loop.time() - t)))
