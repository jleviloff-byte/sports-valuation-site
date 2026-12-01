"""SQLite persistence (SQLAlchemy 2.0). No secrets or payment data are ever stored."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    Integer,
    String,
    UniqueConstraint,
    create_engine,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)  # stored as naive UTC


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON, list: JSON}


class Opportunity(Base):
    __tablename__ = "opportunities"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String, index=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=now)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=now)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    league: Mapped[str] = mapped_column(String, default="")
    event_title: Mapped[str] = mapped_column(String, default="")
    market_type: Mapped[str] = mapped_column(String, default="")
    line: Mapped[float | None] = mapped_column(Float, nullable=True)
    venue_pair: Mapped[str] = mapped_column(String, default="", index=True)
    legs: Mapped[list] = mapped_column(JSON, default=list)
    gross_edge: Mapped[float] = mapped_column(Float, default=0.0)
    net_edge: Mapped[float] = mapped_column(Float, default=0.0)
    peak_net_edge: Mapped[float] = mapped_column(Float, default=0.0)
    max_profitable_payout: Mapped[float] = mapped_column(Float, default=0.0)
    best_profit: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String, default="OK")  # OK, RULES_MISMATCH, REVIEW
    involves_sportsbook: Mapped[bool] = mapped_column(Boolean, default=False)
    data_source: Mapped[str] = mapped_column(String, default="live")
    scans: Mapped[int] = mapped_column(Integer, default=1)
    # economics (all-markets build): settlement, annualized return vs hurdle, capital by venue
    settle_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    days_to_settle: Mapped[float | None] = mapped_column(Float, nullable=True)
    annualized: Mapped[float | None] = mapped_column(Float, nullable=True)
    hurdle: Mapped[float | None] = mapped_column(Float, nullable=True)
    beats_hurdle: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    capital: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    match_class: Mapped[str | None] = mapped_column(String, nullable=True)
    review_status: Mapped[str | None] = mapped_column(String, nullable=True)

    @property
    def persisted_s(self) -> float:
        return (self.last_seen - self.first_seen).total_seconds()


class PaperTrade(Base):
    __tablename__ = "paper_trades"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now)
    opp_key: Mapped[str] = mapped_column(String, index=True)
    strategy: Mapped[str] = mapped_column(String)  # A taker-taker, B maker-taker
    mode: Mapped[str] = mapped_column(String)  # paper, demo, live
    legs: Mapped[list] = mapped_column(JSON, default=list)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    fees: Mapped[float] = mapped_column(Float, default=0.0)
    locked_pnl: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String, default="filled")  # filled, unwound, failed, ...
    notes: Mapped[str] = mapped_column(String, default="")
    data_source: Mapped[str] = mapped_column(String, default="live")


class OrderRecord(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now)
    mode: Mapped[str] = mapped_column(String)
    venue: Mapped[str] = mapped_column(String)
    market_id: Mapped[str] = mapped_column(String)
    side: Mapped[str] = mapped_column(String)
    price: Mapped[float] = mapped_column(Float)
    count: Mapped[int] = mapped_column(Integer)
    tif: Mapped[str] = mapped_column(String, default="")
    client_order_id: Mapped[str] = mapped_column(String, default="")
    venue_order_id: Mapped[str] = mapped_column(String, default="")
    status: Mapped[str] = mapped_column(String, default="new")
    filled: Mapped[int] = mapped_column(Integer, default=0)


class BetSlip(Base):
    __tablename__ = "bet_slips"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now)
    opp_key: Mapped[str] = mapped_column(String, index=True)
    book: Mapped[str] = mapped_column(String)
    event_title: Mapped[str] = mapped_column(String)
    market: Mapped[str] = mapped_column(String)
    side: Mapped[str] = mapped_column(String)
    decimal_odds: Mapped[float] = mapped_column(Float)
    american_odds: Mapped[float] = mapped_column(Float)
    stake: Mapped[float] = mapped_column(Float)
    fee: Mapped[float] = mapped_column(Float, default=0.0)
    expires_est: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String, default="open")


class ReviewItem(Base):
    __tablename__ = "review_queue"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[str] = mapped_column(String, unique=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now)
    league: Mapped[str] = mapped_column(String)
    title: Mapped[str] = mapped_column(String)
    members: Mapped[dict] = mapped_column(JSON, default=dict)
    confidence: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(String, default="")
    status: Mapped[str] = mapped_column(String, default="pending")  # pending/approved/rejected


class ScanSample(Base):
    """Best cross-venue implied-probability sum per market per scan (near-miss distribution)."""

    __tablename__ = "scan_samples"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    match_id: Mapped[str] = mapped_column(String, index=True)
    league: Mapped[str] = mapped_column(String)
    market_type: Mapped[str] = mapped_column(String)
    venue_pair: Mapped[str] = mapped_column(String)
    best_sum: Mapped[float] = mapped_column(Float)  # sum of 1/decimal, top of book, no fees
    best_net_sum: Mapped[float] = mapped_column(Float)  # same, incl. per-contract taker fees
    data_source: Mapped[str] = mapped_column(String, default="live")


class ScanCycle(Base):
    """One row per scan: cycle time, request and 429 counts, stale-price rejections."""

    __tablename__ = "scan_cycles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    cycle_s: Mapped[float] = mapped_column(Float)
    period_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    games_in_window: Mapped[int] = mapped_column(Integer, default=0)
    candidates: Mapped[int] = mapped_column(Integer, default=0)
    stale_rejected: Mapped[int] = mapped_column(Integer, default=0)
    stale_quotes_skipped: Mapped[int] = mapped_column(Integer, default=0)
    stale_after_s: Mapped[float] = mapped_column(Float, default=0.0)
    poly_requests: Mapped[int] = mapped_column(Integer, default=0)
    poly_429: Mapped[int] = mapped_column(Integer, default=0)
    kalshi_requests: Mapped[int] = mapped_column(Integer, default=0)
    kalshi_429: Mapped[int] = mapped_column(Integer, default=0)
    window_min: Mapped[float | None] = mapped_column(Float, nullable=True)


class UniverseMarket(Base):
    """Latest state of every open market on every venue (refreshed every 30 minutes;
    prices for watched markets refreshed every 1-2 minutes)."""

    __tablename__ = "universe_markets"
    __table_args__ = (UniqueConstraint("venue", "market_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    venue: Mapped[str] = mapped_column(String, index=True)
    market_id: Mapped[str] = mapped_column(String)
    event_id: Mapped[str] = mapped_column(String, index=True)
    category: Mapped[str] = mapped_column(String, index=True)
    title: Mapped[str] = mapped_column(String, default="")
    outcome: Mapped[str] = mapped_column(String, default="")
    rules_text: Mapped[str] = mapped_column(String, default="")
    resolution_source: Mapped[str] = mapped_column(String, default="")
    close_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expected_settle: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    url: Mapped[str] = mapped_column(String, default="")
    yes_bid: Mapped[float | None] = mapped_column(Float, nullable=True)
    yes_ask: Mapped[float | None] = mapped_column(Float, nullable=True)
    no_bid: Mapped[float | None] = mapped_column(Float, nullable=True)
    no_ask: Mapped[float | None] = mapped_column(Float, nullable=True)
    yes_ask_size: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_ts: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String, default="open", index=True)
    extra: Mapped[dict] = mapped_column(JSON, default=dict)
    seen_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class UniverseGroup(Base):
    """An outcome set (one event). coverage: EXHAUSTIVE / NOT_EXHAUSTIVE / UNSURE."""

    __tablename__ = "universe_groups"
    __table_args__ = (UniqueConstraint("venue", "event_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    venue: Mapped[str] = mapped_column(String, index=True)
    event_id: Mapped[str] = mapped_column(String)
    category: Mapped[str] = mapped_column(String, index=True)
    title: Mapped[str] = mapped_column(String, default="")
    market_ids: Mapped[list] = mapped_column(JSON, default=list)
    mutually_exclusive: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    coverage: Mapped[str] = mapped_column(String, default="UNSURE", index=True)
    coverage_reason: Mapped[str] = mapped_column(String, default="")
    close_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expected_settle: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String, default="open", index=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    review_status: Mapped[str] = mapped_column(String, default="", index=True)  # held | approved
    review_note: Mapped[str] = mapped_column(String, default="")


class UniverseRefresh(Base):
    """One row per venue per refresh or price poll: size, time taken, requests and 429s."""

    __tablename__ = "universe_refreshes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    kind: Mapped[str] = mapped_column(String)  # universe | prices
    venue: Mapped[str] = mapped_column(String)
    markets: Mapped[int] = mapped_column(Integer, default=0)
    groups: Mapped[int] = mapped_column(Integer, default=0)
    seconds: Mapped[float] = mapped_column(Float, default=0.0)
    requests: Mapped[int] = mapped_column(Integer, default=0)
    http_429: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(String, default="")


class PairReview(Base):
    """A candidate cross-venue pair with its rules diff and classification. Paper trading is
    allowed only for EXACT/EQUIVALENT pairs that Josh approved; a decision is kept until either
    side's rules text changes (rules_hash)."""

    __tablename__ = "pair_reviews"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pair_key: Mapped[str] = mapped_column(String, unique=True)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated: Mapped[datetime] = mapped_column(DateTime, default=now)
    category: Mapped[str] = mapped_column(String, default="", index=True)
    venue_a: Mapped[str] = mapped_column(String)
    market_a: Mapped[str] = mapped_column(String)
    venue_b: Mapped[str] = mapped_column(String)
    market_b: Mapped[str] = mapped_column(String)
    title_a: Mapped[str] = mapped_column(String, default="")
    title_b: Mapped[str] = mapped_column(String, default="")
    outcome_a: Mapped[str] = mapped_column(String, default="")
    outcome_b: Mapped[str] = mapped_column(String, default="")
    rules_a: Mapped[str] = mapped_column(String, default="")
    rules_b: Mapped[str] = mapped_column(String, default="")
    source_a: Mapped[str] = mapped_column(String, default="")
    source_b: Mapped[str] = mapped_column(String, default="")
    close_a: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    close_b: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rules_hash: Mapped[str] = mapped_column(String, default="")
    score: Mapped[float] = mapped_column(Float, default=0.0)
    classification: Mapped[str] = mapped_column(String, default="UNSURE", index=True)
    method: Mapped[str] = mapped_column(String, default="rules")  # rules | llm
    orientation: Mapped[str] = mapped_column(String, default="same")
    diff: Mapped[dict] = mapped_column(JSON, default=dict)
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    tradable: Mapped[bool] = mapped_column(Boolean, default=False)  # both venues tradable
    status: Mapped[str] = mapped_column(String, default="pending", index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decision_note: Mapped[str] = mapped_column(String, default="")
    edge_flag: Mapped[str] = mapped_column(String, default="")  # set when edge > 10% seen
    edge_cleared: Mapped[bool | None] = mapped_column(Boolean, default=False)  # re-approved
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now)
    kind: Mapped[str] = mapped_column(String)
    detail: Mapped[str] = mapped_column(String)


class DB:
    def __init__(self, path: Path | str):
        url = "sqlite://" if str(path) == ":memory:" else f"sqlite:///{path}"
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(url, future=True)
        Base.metadata.create_all(self.engine)
        self._add_missing_columns()
        self.Session = sessionmaker(self.engine, expire_on_commit=False)

    def _add_missing_columns(self) -> None:
        """create_all() does not alter existing tables: add new nullable columns in place."""
        from sqlalchemy import inspect, text

        insp = inspect(self.engine)
        with self.engine.begin() as con:
            for table in Base.metadata.sorted_tables:
                if not insp.has_table(table.name):
                    continue
                have = {c["name"] for c in insp.get_columns(table.name)}
                for col in table.columns:
                    if col.name not in have:
                        ddl = col.type.compile(self.engine.dialect)
                        con.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{col.name}" {ddl}'))

    def session(self) -> Session:
        return self.Session()

    def audit(self, kind: str, detail: dict | str) -> None:
        with self.session() as s:
            s.add(
                AuditLog(
                    kind=kind, detail=detail if isinstance(detail, str) else json.dumps(detail)
                )
            )
            s.commit()

    def active_opportunities(self) -> list[Opportunity]:
        with self.session() as s:
            return list(s.scalars(select(Opportunity).where(Opportunity.active)))
