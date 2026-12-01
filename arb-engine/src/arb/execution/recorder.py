"""In-process Recorder used by tests and as a fallback. Keeps every row in memory, append-only."""

from __future__ import annotations

import itertools
from typing import Any

from arb.storage.db import now


def resting_commitment(meta: dict[str, Any]) -> float:
    """Capital a resting maker order (plus its planned hedge) would use if it filled."""
    mk, tk = meta.get("maker") or {}, meta.get("taker") or {}
    left = max(0, int(meta.get("size", 0)) - int(meta.get("filled", 0)))
    return left * (float(mk.get("limit_price", 0)) + float(tk.get("limit_price", 0)))


class MemoryRecorder:
    def __init__(self):
        self.trades: dict[str, dict[str, Any]] = {}
        self.legs: list[dict[str, Any]] = []
        self.entries: list[dict[str, Any]] = []
        self._ids = itertools.count(1)

    def new_trade(self, strategy: str, mode: str, plan, **meta: Any) -> str:
        tid = f"T{next(self._ids)}"
        self.trades[tid] = {
            "trade_id": tid,
            "strategy": strategy,
            "mode": mode,
            "opp_key": plan.opp_key,
            "intended_size": plan.contracts,
            "status": "open",
            "notes": "",
            "meta": dict(plan.meta, **meta),
            "history": [],
        }
        return tid

    def record_leg(self, trade_id: str, leg: dict[str, Any], leg_id: str | None = None) -> str:
        lid = leg_id or f"L{next(self._ids)}"
        self.legs.append(dict(leg, leg_id=lid, trade_id=trade_id, ts=now()))
        return lid

    def cash(self, trade_id, leg_id, kind, amount, note="", realized=None, venue=None) -> None:
        self.entries.append(
            {
                "trade_id": trade_id,
                "leg_id": leg_id,
                "kind": kind,
                "amount": amount,
                "note": note,
                "realized": realized,
                "ts": now(),
            }
        )

    def set_status(self, trade_id: str, status: str, notes: str = "", **meta: Any) -> None:
        t = self.trades[trade_id]
        t["history"].append((t["status"], status))
        t["status"], t["notes"] = status, notes
        t["meta"].update(meta)

    def open_makers(self) -> list[dict[str, Any]]:
        return [
            {"trade_id": k, "meta": v["meta"]}
            for k, v in self.trades.items()
            if v["strategy"] == "B" and v["status"] == "open" and "maker_order_id" in v["meta"]
        ]

    def has_trade(self, opp_key: str, strategy: str) -> bool:
        return any(
            t["opp_key"] == opp_key and t["strategy"] == strategy for t in self.trades.values()
        )

    def exposure_24h(self, mode: str) -> float:
        open_ids = {k for k, t in self.trades.items() if t["status"] in {"open", "hedged"}}
        spent = -sum(
            e["amount"]
            for e in self.entries
            if e["trade_id"] in open_ids and e["kind"] in {"stake", "fee"}
        )
        return spent + sum(resting_commitment(t["meta"]) for t in self.open_makers())

    def cash_total(self, trade_id: str) -> float:
        return sum(e["amount"] for e in self.entries if e["trade_id"] == trade_id)
