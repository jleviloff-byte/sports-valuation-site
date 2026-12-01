"""SQLite persistence (SQLAlchemy 2.0). No secrets or payment data are ever stored."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, create_engine, select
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
        self.Session = sessionmaker(self.engine, expire_on_commit=False)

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
