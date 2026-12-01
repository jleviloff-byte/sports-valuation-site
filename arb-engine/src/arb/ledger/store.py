"""Append-only paper/demo ledger (SQLite, data/ledger.db).

Rules: rows are only ever INSERTed. Triggers abort any UPDATE or DELETE. A status change is a
new `trades` row with the next `version`; a correction is a new `ledger_entries` row of kind
'correction'. The current state of a trade is its highest version.

Accounting identities (tested):
  cash            = starting bankroll + sum(all ledger_entries.amount)
  realized P&L    = sum(ledger_entries.amount) over trades whose current status is
                    settled, unwound or failed
  open cost basis = -sum(ledger_entries.amount) over trades still open or hedged
  unrealized P&L  = mark-to-market value of open positions - open cost basis
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from arb.execution.recorder import resting_commitment

CLOSED = ("settled", "unwound", "failed")
OPEN = ("open", "hedged")
STATUSES = ("open", "hedged", "unwound", "settled", "failed")
ENTRY_KINDS = ("stake", "fee", "unwind_proceeds", "settlement_payout", "correction")

SCHEMA = f"""
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS account (
  row_id INTEGER PRIMARY KEY, key TEXT NOT NULL, value TEXT NOT NULL, recorded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS trades (
  row_id INTEGER PRIMARY KEY, trade_id TEXT NOT NULL, version INTEGER NOT NULL,
  strategy TEXT NOT NULL, mode TEXT NOT NULL CHECK (mode IN ('PAPER','DEMO','LIVE')),
  sport TEXT, game TEXT, venue_pair TEXT, opp_key TEXT, detected_at TEXT,
  edge_gross REAL, edge_net REAL, intended_size INTEGER,
  status TEXT NOT NULL CHECK (status IN {STATUSES}),
  notes TEXT, meta_json TEXT, data_source TEXT, recorded_at TEXT NOT NULL,
  category TEXT, venues TEXT, match_class TEXT, settle_at TEXT, days_to_settle REAL,
  annualized REAL, hurdle REAL, capital_json TEXT,
  UNIQUE (trade_id, version));
CREATE INDEX IF NOT EXISTS ix_trades_id ON trades (trade_id, version);
CREATE TABLE IF NOT EXISTS book_snapshots (
  snapshot_id INTEGER PRIMARY KEY, venue TEXT, market_id TEXT, side TEXT, book_side TEXT,
  taken_at TEXT, best_bid REAL, best_ask REAL, snapshot_json TEXT, recorded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS legs (
  row_id INTEGER PRIMARY KEY, leg_id TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
  trade_id TEXT NOT NULL, mode TEXT NOT NULL, venue TEXT NOT NULL, market_id TEXT NOT NULL,
  side TEXT NOT NULL, action TEXT NOT NULL, role TEXT NOT NULL, order_type TEXT NOT NULL,
  tif TEXT, limit_price REAL, fill_price REAL, qty_ordered INTEGER, qty_filled INTEGER NOT NULL,
  fee REAL NOT NULL, placed_at TEXT, filled_at TEXT, cancelled_at TEXT,
  snapshot_id INTEGER REFERENCES book_snapshots (snapshot_id), status TEXT, order_id TEXT,
  execution TEXT, recorded_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_legs_trade ON legs (trade_id);
CREATE TABLE IF NOT EXISTS ledger_entries (
  entry_id INTEGER PRIMARY KEY, trade_id TEXT NOT NULL, leg_id TEXT,
  kind TEXT NOT NULL CHECK (kind IN {ENTRY_KINDS}), amount REAL NOT NULL, realized REAL,
  note TEXT, ts TEXT NOT NULL, venue TEXT);
CREATE INDEX IF NOT EXISTS ix_entries_trade ON ledger_entries (trade_id);
CREATE TABLE IF NOT EXISTS settlements (
  row_id INTEGER PRIMARY KEY, trade_id TEXT NOT NULL, venue TEXT NOT NULL,
  market_id TEXT NOT NULL, side TEXT NOT NULL, qty INTEGER NOT NULL, result TEXT,
  settle_value REAL NOT NULL, payout REAL NOT NULL, settled_at TEXT,
  venues_disagree INTEGER NOT NULL DEFAULT 0, mismatch_note TEXT, recorded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS marks (
  row_id INTEGER PRIMARY KEY, trade_id TEXT NOT NULL, venue TEXT, market_id TEXT, side TEXT,
  qty INTEGER, mid REAL, bid REAL, value_mid REAL, value_bid REAL, marked_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_marks_trade ON marks (trade_id, marked_at);
"""

TRADE_EXTRA = {
    "category": "TEXT",
    "venues": "TEXT",
    "match_class": "TEXT",
    "settle_at": "TEXT",
    "days_to_settle": "REAL",
    "annualized": "REAL",
    "hurdle": "REAL",
    "capital_json": "TEXT",
}

APPEND_ONLY = (
    "account",
    "trades",
    "book_snapshots",
    "legs",
    "ledger_entries",
    "settlements",
    "marks",
)


def _ts(x: Any = None) -> str | None:
    if x is None:
        return datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="milliseconds")
    if isinstance(x, datetime):
        if x.tzinfo is not None:
            x = x.astimezone(UTC).replace(tzinfo=None)
        return x.isoformat(timespec="milliseconds")
    return str(x)


class Ledger:
    """Recorder implementation backed by an append-only SQLite file."""

    def __init__(self, path: Path | str, starting_bankroll: float = 10_000.0):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self.con = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)
        cols = {r["name"] for r in self.q("PRAGMA table_info(ledger_entries)")}
        if "venue" not in cols:  # ledgers created before per-venue cash tracking
            self.con.execute("ALTER TABLE ledger_entries ADD COLUMN venue TEXT")
        tcols = {r["name"] for r in self.q("PRAGMA table_info(trades)")}
        for c, typ in TRADE_EXTRA.items():  # ledgers created before the all-markets build
            if c not in tcols:
                self.con.execute(f"ALTER TABLE trades ADD COLUMN {c} {typ}")
        for t in APPEND_ONLY:
            for op in ("UPDATE", "DELETE"):
                self.con.execute(
                    f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                    f"BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END"
                )
        if self.starting_bankroll() is None or self.starting_bankroll() != starting_bankroll:
            self._ins(
                "account",
                key="starting_bankroll",
                value=str(float(starting_bankroll)),
                recorded_at=_ts(),
            )

    # ----- low level -----
    def _ins(self, table: str, **cols: Any) -> int:
        keys = ",".join(cols)
        qs = ",".join("?" for _ in cols)
        cur = self.con.execute(f"INSERT INTO {table} ({keys}) VALUES ({qs})", list(cols.values()))
        return int(cur.lastrowid)

    def q(self, sql: str, args: tuple | list = ()) -> list[sqlite3.Row]:
        return list(self.con.execute(sql, args))

    def starting_bankroll(self) -> float | None:
        r = self.q("SELECT value FROM account WHERE key='starting_bankroll' ORDER BY row_id DESC")
        return float(r[0]["value"]) if r else None

    # ----- Recorder interface -----
    def new_trade(self, strategy: str, mode: str, plan, **meta: Any) -> str:
        tid = f"{strategy}-{uuid.uuid4().hex[:10]}"
        m = dict(plan.meta, **meta)
        venues = sorted({lg.venue for lg in plan.legs}) or m.get("venues") or []
        self._ins(
            "trades",
            trade_id=tid,
            version=1,
            strategy=strategy,
            mode=mode,
            sport=m.get("sport", ""),
            game=m.get("game", ""),
            venue_pair=m.get("venue_pair") or "+".join(venues),
            opp_key=plan.opp_key,
            detected_at=m.get("detected_at") or _ts(),
            edge_gross=m.get("edge_gross"),
            edge_net=m.get("edge_net"),
            intended_size=int(plan.contracts),
            status="open",
            notes="",
            meta_json=json.dumps(m, default=str),
            data_source=m.get("data_source", "live"),
            recorded_at=_ts(),
            category=m.get("category") or m.get("sport", ""),
            venues=",".join(venues) if venues else m.get("venue_pair", "").replace("+", ","),
            match_class=m.get("classification") or ("SAME_VENUE" if strategy == "C" else None),
            settle_at=_ts(m["settle_at"]) if m.get("settle_at") else None,
            days_to_settle=m.get("days_to_settle"),
            annualized=m.get("annualized"),
            hurdle=m.get("hurdle"),
            capital_json=json.dumps(m.get("capital")) if m.get("capital") else None,
        )
        return tid

    def current(self, trade_id: str) -> sqlite3.Row:
        return self.q(
            "SELECT * FROM trades WHERE trade_id=? ORDER BY version DESC LIMIT 1", (trade_id,)
        )[0]

    def set_status(self, trade_id: str, status: str, notes: str = "", **meta: Any) -> None:
        cur = dict(self.current(trade_id))
        m = json.loads(cur["meta_json"] or "{}")
        m.update(meta)
        cur.pop("row_id")
        cur.update(
            version=cur["version"] + 1,
            status=status,
            notes=notes,
            meta_json=json.dumps(m, default=str),
            recorded_at=_ts(),
        )
        self._ins("trades", **cur)

    def record_leg(self, trade_id: str, leg: dict[str, Any], leg_id: str | None = None) -> str:
        snap_id = None
        snap = leg.get("snapshot")
        if snap:
            snap_id = self._ins(
                "book_snapshots",
                venue=snap.get("venue", leg["venue"]),
                market_id=snap.get("market_id", leg["market_id"]),
                side=snap.get("side", leg["side"]),
                book_side=snap.get("book_side", ""),
                taken_at=_ts(snap.get("taken_at")),
                best_bid=snap.get("best_bid"),
                best_ask=snap.get("best_ask"),
                snapshot_json=json.dumps(snap, default=str),
                recorded_at=_ts(),
            )
        version = 1
        if leg_id:
            r = self.q("SELECT max(version) v FROM legs WHERE leg_id=?", (leg_id,))
            version = (r[0]["v"] or 0) + 1
        lid = leg_id or f"L-{uuid.uuid4().hex[:10]}"
        self._ins(
            "legs",
            leg_id=lid,
            version=version,
            trade_id=trade_id,
            mode=self.current(trade_id)["mode"],
            venue=leg["venue"],
            market_id=leg["market_id"],
            side=leg["side"],
            action=leg.get("action", "buy"),
            role=leg.get("role", ""),
            order_type=leg.get("order_type", "taker"),
            tif=leg.get("tif"),
            limit_price=leg.get("limit_price"),
            fill_price=leg.get("fill_price"),
            qty_ordered=leg.get("qty_ordered"),
            qty_filled=int(leg.get("qty_filled") or 0),
            fee=float(leg.get("fee") or 0.0),
            placed_at=_ts(leg.get("placed_at")) if leg.get("placed_at") else None,
            filled_at=_ts(leg.get("filled_at")) if leg.get("filled_at") else None,
            cancelled_at=_ts(leg.get("cancelled_at")) if leg.get("cancelled_at") else None,
            snapshot_id=snap_id,
            status=leg.get("status", ""),
            order_id=leg.get("order_id", ""),
            execution=leg.get("execution", "simulated"),
            recorded_at=_ts(),
        )
        return lid

    def cash(
        self,
        trade_id: str,
        leg_id: str | None,
        kind: str,
        amount: float,
        note: str = "",
        realized: float | None = None,
        venue: str | None = None,
    ) -> None:
        if venue is None and leg_id:
            r = self.q("SELECT venue FROM legs WHERE leg_id=? LIMIT 1", (leg_id,))
            venue = r[0]["venue"] if r else None
        self._ins(
            "ledger_entries",
            trade_id=trade_id,
            leg_id=leg_id,
            kind=kind,
            amount=round(float(amount), 6),
            realized=realized,
            note=note,
            ts=_ts(),
            venue=venue,
        )

    # ----- pre-funded cash per venue (money cannot move between venues mid-trade) -----
    def set_funding(self, venue: str, amount: float) -> None:
        if self.funding().get(venue) != float(amount):
            self._ins(
                "account", key=f"venue_funding:{venue}", value=str(float(amount)), recorded_at=_ts()
            )

    def funding(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for r in self.q(
            "SELECT key, value FROM account WHERE key LIKE 'venue_funding:%' ORDER BY row_id"
        ):
            out[r["key"].split(":", 1)[1]] = float(r["value"])
        return out

    def venue_cash(self) -> dict[str, float]:
        """Funding plus every cash movement recorded on that venue."""
        out = dict(self.funding())
        for r in self.q(
            "SELECT venue, coalesce(sum(amount),0) s FROM ledger_entries "
            "WHERE venue IS NOT NULL GROUP BY venue"
        ):
            out[r["venue"]] = round(out.get(r["venue"], 0.0) + float(r["s"]), 6)
        return out

    def resting_by_venue(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for t in self.open_makers():
            mk = t["meta"].get("maker") or {}
            v = mk.get("venue")
            if v:
                left = max(0, int(t["meta"].get("size", 0)) - int(t["meta"].get("filled", 0)))
                out[v] = out.get(v, 0.0) + left * float(mk.get("limit_price", 0))
        return out

    def current_trades(self, where: str = "1=1", args: tuple = ()) -> list[dict[str, Any]]:
        rows = self.q(
            "SELECT t.* FROM trades t JOIN (SELECT trade_id, max(version) v FROM trades "
            "GROUP BY trade_id) c ON t.trade_id=c.trade_id AND t.version=c.v "
            f"WHERE {where} ORDER BY t.detected_at DESC, t.row_id DESC",
            args,
        )
        out = []
        for r in rows:
            d = dict(r)
            d["meta"] = json.loads(d.pop("meta_json") or "{}")
            out.append(d)
        return out

    def open_makers(self) -> list[dict[str, Any]]:
        return [
            t
            for t in self.current_trades("t.strategy='B' AND t.status='open'")
            if t["meta"].get("maker_order_id") and t["meta"].get("filled", 0) >= 0
        ]

    def has_trade(self, opp_key: str, strategy: str) -> bool:
        return bool(
            self.q(
                "SELECT 1 FROM trades WHERE opp_key=? AND strategy=? LIMIT 1", (opp_key, strategy)
            )
        )

    def exposure_24h(self, mode: str) -> float:
        """Capital in use: cost basis of open positions plus resting maker commitments."""
        basis = self.open_cost_basis()
        return basis + sum(resting_commitment(t["meta"]) for t in self.open_makers())

    # ----- positions, marks, P&L -----
    def positions(self, trade_id: str) -> dict[tuple[str, str, str], int]:
        pos: dict[tuple[str, str, str], int] = defaultdict(int)
        for r in self.q(
            "SELECT venue, market_id, side, action, qty_filled FROM legs WHERE trade_id=?",
            (trade_id,),
        ):
            sign = 1 if r["action"] == "buy" else -1
            pos[(r["venue"], r["market_id"], r["side"])] += sign * int(r["qty_filled"])
        return {k: v for k, v in pos.items() if v}

    def entries_sum(self, trade_ids: list[str] | None = None) -> float:
        if trade_ids is None:
            r = self.q("SELECT coalesce(sum(amount),0) s FROM ledger_entries")
            return float(r[0]["s"])
        if not trade_ids:
            return 0.0
        qs = ",".join("?" for _ in trade_ids)
        r = self.q(
            f"SELECT coalesce(sum(amount),0) s FROM ledger_entries WHERE trade_id IN ({qs})",
            trade_ids,
        )
        return float(r[0]["s"])

    def open_cost_basis(self) -> float:
        ids = [t["trade_id"] for t in self.current_trades(f"t.status IN {OPEN}")]
        return -self.entries_sum(ids)

    def record_mark(self, trade_id: str, key, qty: int, mid, bid, value_mid, value_bid) -> None:
        self._ins(
            "marks",
            trade_id=trade_id,
            venue=key[0],
            market_id=key[1],
            side=key[2],
            qty=qty,
            mid=mid,
            bid=bid,
            value_mid=value_mid,
            value_bid=value_bid,
            marked_at=_ts(),
        )

    def latest_marks(self) -> dict[tuple[str, str, str, str], sqlite3.Row]:
        rows = self.q(
            "SELECT m.* FROM marks m JOIN (SELECT trade_id, venue, market_id, side, "
            "max(row_id) r FROM marks GROUP BY trade_id, venue, market_id, side) l "
            "ON m.row_id=l.r"
        )
        return {(r["trade_id"], r["venue"], r["market_id"], r["side"]): r for r in rows}

    def trade_value(self, trade_id: str, marks=None) -> tuple[float | None, float | None]:
        """Mark-to-market value of a trade's open positions at mid and at the bid."""
        marks = marks if marks is not None else self.latest_marks()
        vm = vb = 0.0
        for key, qty in self.positions(trade_id).items():
            m = marks.get((trade_id, *key))
            if m is None or m["qty"] != qty:
                return None, None
            vm += m["value_mid"] or 0.0
            vb += m["value_bid"] or 0.0
        return vm, vb

    def summary(self) -> dict[str, Any]:
        start = self.starting_bankroll() or 0.0
        trades = self.current_trades()
        closed = [t["trade_id"] for t in trades if t["status"] in CLOSED]
        opened = [t["trade_id"] for t in trades if t["status"] in OPEN]
        realized = self.entries_sum(closed)
        basis = -self.entries_sum(opened)
        marks = self.latest_marks()
        um = ub = 0.0
        unmarked = 0
        for tid in opened:
            vm, vb = self.trade_value(tid, marks)
            if vm is None:  # no current mark: carry at cost (zero unrealized) and flag it
                unmarked += 1
                vm = vb = -self.entries_sum([tid])
            um += vm
            ub += vb
        cash = start + self.entries_sum()
        fees = -float(
            self.q("SELECT coalesce(sum(amount),0) s FROM ledger_entries WHERE kind='fee'")[0]["s"]
        )
        unw = self.q(
            "SELECT coalesce(sum(realized),0) r FROM ledger_entries WHERE kind='unwind_proceeds'"
        )[0]["r"]
        unw_fees = self.q(
            "SELECT coalesce(sum(e.amount),0) s FROM ledger_entries e JOIN legs l "
            "ON e.leg_id=l.leg_id AND l.version=1 WHERE e.kind='fee' AND l.role='unwind'"
        )[0]["s"]
        out = {
            "starting_bankroll": start,
            "cash": round(cash, 2),
            "open_cost_basis": round(basis, 2),
            "open_value_mid": round(um, 2),
            "open_value_bid": round(ub, 2),
            "unmarked_open_trades": unmarked,
            "equity_mid": round(cash + um, 2),
            "equity_bid": round(cash + ub, 2),
            "realized_pnl": round(realized, 2),
            "unrealized_pnl_mid": round(um - basis, 2),
            "unrealized_pnl_bid": round(ub - basis, 2),
            "fees_paid": round(fees, 2),
            "unwind_pnl": round(float(unw) + float(unw_fees), 2),
            "net_pnl_mid": round(realized + um - basis, 2),
            "net_pnl_bid": round(realized + ub - basis, 2),
            "trades": len(trades),
            "open_trades": len(opened),
        }
        return {k: (v + 0.0 if isinstance(v, float) else v) for k, v in out.items()}
