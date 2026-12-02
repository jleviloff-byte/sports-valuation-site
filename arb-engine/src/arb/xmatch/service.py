"""Cross-venue matching: candidates -> rules diff -> classification -> review queue.

Decisions are saved per pair: an approved or rejected pair is not asked again unless either
side's rules text changes. Only approved EXACT/EQUIVALENT pairs on two tradable venues may be
paper-traded, and an opportunity on a pair with edge above EDGE_REVIEW is sent back to review.
"""

from __future__ import annotations

import logging
from datetime import UTC
from typing import Any

from sqlalchemy import select, update

from arb.storage.db import DB, PairReview, UniverseMarket, now
from arb.universe.service import TRADABLE
from arb.xmatch import llm
from arb.xmatch.candidates import candidate_pairs, make_doc
from arb.xmatch.rules import (
    EQUIVALENT,
    EXACT,
    MISMATCH,
    UNSURE,
    classify,
    diff,
    extract,
    rules_hash,
)

log = logging.getLogger(__name__)
EDGE_REVIEW = 0.10  # an edge above 10% is treated as a likely mismatch
TRADE_CLASSES = {EXACT, EQUIVALENT}
DEFAULT_PAIRS = (
    ("polymarket_us", "kalshi"),
    ("predictit", "kalshi"),
    ("predictit", "polymarket_us"),
)


def _doc(m: UniverseMarket):
    settle = m.expected_settle or m.close_time
    if settle is not None and settle.tzinfo is None:
        settle = settle.replace(tzinfo=UTC)
    return make_doc(
        m.venue,
        m.market_id,
        m.category,
        m.title,
        m.outcome,
        (m.extra or {}).get("question", ""),
        settle,
    )


def pair_key(va: str, ma: str, vb: str, mb: str) -> str:
    return f"{va}:{ma}|{vb}:{mb}"


class MatchService:
    def __init__(self, db: DB, use_llm: bool | None = None, llm_limit: int = 50):
        self.db = db
        self.use_llm = llm.available() if use_llm is None else use_llm
        self.llm_limit = llm_limit

    def _markets(self, venue: str) -> list[UniverseMarket]:
        with self.db.session() as s:
            q = select(UniverseMarket).where(
                UniverseMarket.venue == venue,
                UniverseMarket.status == "open",
                UniverseMarket.category != "sports",
            )
            return list(s.scalars(q))

    def run(self, venue_pairs=DEFAULT_PAIRS, top_k: int = 3) -> dict[str, Any]:
        stats: dict[str, Any] = {"candidates": 0, "new": 0, "requeued": 0, "by_class": {}}
        llm_used = 0
        seen: set[str] = set()
        for va, vb in venue_pairs:
            left, right = self._markets(va), self._markets(vb)
            if not left or not right:
                continue
            lm = {m.market_id: m for m in left}
            rm = {m.market_id: m for m in right}
            pairs = candidate_pairs([_doc(m) for m in left], [_doc(m) for m in right], top_k)
            stats["candidates"] += len(pairs)
            for da, dbb, score, _parts in pairs:
                a, b = lm[da.market_id], rm[dbb.market_id]
                fa = extract(a.rules_text, a.resolution_source, f"{a.title} {a.outcome}")
                fb = extract(b.rules_text, b.resolution_source, f"{b.title} {b.outcome}")
                d = diff(fa, fb)
                cls, reasons, orient = classify(d)
                method = "rules"
                if (
                    self.use_llm
                    and llm_used < self.llm_limit
                    and cls != MISMATCH
                    and a.rules_text
                    and b.rules_text
                ):
                    v = llm.classify_pair(self._side(a), self._side(b), d)
                    llm_used += 1
                    if v is not None:
                        cls, orient, method = v.classification, v.orientation, "llm"
                        reasons = v.differences + [v.reasoning]
                key = pair_key(a.venue, a.market_id, b.venue, b.market_id)
                seen.add(key)
                r = self._upsert(key, a, b, score, cls, method, orient, d, reasons)
                stats["new"] += r == "new"
                stats["requeued"] += r == "requeued"
                stats["by_class"][cls] = stats["by_class"].get(cls, 0) + 1
        with self.db.engine.begin() as con:
            con.execute(
                update(PairReview)
                .where(PairReview.pair_key.notin_(seen) if seen else PairReview.id > -1)
                .values(active=False)
            )
        stats["llm_calls"] = llm_used
        log.info("matching: %s", stats)
        return stats

    def reclassify(self) -> dict[str, int]:
        """Re-run the rules diff on every stored pair (after a classifier change).

        Uses the titles and rules saved on the pair; LLM verdicts are left alone. A pair whose
        class changes goes back to pending if it had been decided."""
        moves: dict[str, int] = {}
        with self.db.session() as s:
            for r in s.scalars(select(PairReview).where(PairReview.method == "rules")):
                fa = extract(r.rules_a or "", r.source_a or "", f"{r.title_a} {r.outcome_a}")
                fb = extract(r.rules_b or "", r.source_b or "", f"{r.title_b} {r.outcome_b}")
                d = diff(fa, fb)
                cls, reasons, orient = classify(d)
                if cls != r.classification:
                    k = f"{r.classification}->{cls}"
                    moves[k] = moves.get(k, 0) + 1
                    if r.status != "pending":
                        r.status, r.decided_at = "pending", None
                        r.decision_note = "classifier changed since the last decision"
                r.classification, r.orientation = cls, orient
                r.diff, r.reasons = d, list(reasons)
                r.updated = now()
            s.commit()
        log.info("reclassify: %s", moves)
        return moves

    @staticmethod
    def _side(m: UniverseMarket) -> dict:
        return {
            "venue": m.venue,
            "title": m.title,
            "outcome": m.outcome,
            "rules": m.rules_text,
            "source": m.resolution_source,
            "close": m.close_time,
        }

    def _upsert(self, key, a, b, score, cls, method, orient, d, reasons) -> str:
        h = rules_hash(a.rules_text, b.rules_text)
        with self.db.session() as s:
            r = s.scalar(select(PairReview).where(PairReview.pair_key == key))
            result = "updated"
            if r is None:
                r = PairReview(
                    pair_key=key,
                    venue_a=a.venue,
                    market_a=a.market_id,
                    venue_b=b.venue,
                    market_b=b.market_id,
                )
                s.add(r)
                result = "new"
            elif r.rules_hash and r.rules_hash != h and r.status != "pending":
                r.status, r.decided_at = "pending", None
                r.decision_note = "rules text changed since the last decision"
                result = "requeued"
            r.category = a.category
            r.title_a, r.title_b = a.title, b.title
            r.outcome_a, r.outcome_b = a.outcome, b.outcome
            r.rules_a, r.rules_b = a.rules_text, b.rules_text
            r.source_a, r.source_b = a.resolution_source, b.resolution_source
            r.close_a, r.close_b = a.close_time, b.close_time
            r.rules_hash = h
            r.score = score
            r.classification, r.method, r.orientation = cls, method, orient
            r.diff, r.reasons = d, list(reasons)
            r.tradable = a.venue in TRADABLE and b.venue in TRADABLE
            r.active = True
            r.updated = now()
            s.commit()
        return result

    # ----- decisions -----
    def decide(self, pair_id: int, approve: bool, note: str = "") -> None:
        with self.db.session() as s:
            r = s.get(PairReview, pair_id)
            if r is None:
                return
            r.status = "approved" if approve else "rejected"
            r.decided_at = now()
            r.decision_note = note
            if approve and r.edge_flag:
                r.edge_cleared = True  # Josh checked the big edge and approved anyway
                r.decision_note = (note or "") + f" (approved after: {r.edge_flag})"
                r.edge_flag = ""
            s.commit()

    def flag_edge(self, pair_id: int, edge: float) -> None:
        """Edge above 10%: treat as a likely mismatch and send back to review."""
        with self.db.session() as s:
            r = s.get(PairReview, pair_id)
            if r is None:
                return
            r.edge_flag = f"edge {edge:.1%} seen at {now():%Y-%m-%d %H:%M} UTC"
            r.edge_cleared = False
            r.status = "pending"
            r.decision_note = "sent back to review: edge above 10% suggests a mismatch"
            s.commit()

    def tradable_pairs(self) -> list[PairReview]:
        with self.db.session() as s:
            return list(
                s.scalars(
                    select(PairReview).where(
                        PairReview.active,
                        PairReview.status == "approved",
                        PairReview.classification.in_(TRADE_CLASSES),
                        PairReview.tradable,
                    )
                )
            )

    def candidate_pairs(self, classes=(EXACT, EQUIVALENT)) -> list[PairReview]:
        """Active pairs on two tradable venues in the given classes, approved or not."""
        with self.db.session() as s:
            return list(
                s.scalars(
                    select(PairReview).where(
                        PairReview.active,
                        PairReview.tradable,
                        PairReview.classification.in_(list(classes)),
                        PairReview.status != "rejected",
                    )
                )
            )

    def queue(self, status: str = "pending", limit: int = 200) -> list[PairReview]:
        with self.db.session() as s:
            q = (
                select(PairReview)
                .where(PairReview.active, PairReview.status == status)
                .order_by(PairReview.tradable.desc(), PairReview.score.desc())
                .limit(limit)
            )
            return list(s.scalars(q))


__all__ = ["EDGE_REVIEW", "MatchService", "UNSURE"]
