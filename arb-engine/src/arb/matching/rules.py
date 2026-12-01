"""Settlement-rule registry and cross-venue compatibility check.

Any difference in a compared field marks the pair RULES_MISMATCH, which blocks automation.
Values come from docs/research/03_prediction_markets.md (exchanges) and
docs/research/01_arb_mechanics.md / 02_sportsbooks.md (books). Re-verify per market: venues
edit rules, and the stored text on each market (rules_primary etc.) wins over this table.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

RULES_MISMATCH = "RULES_MISMATCH"
TIE_LEAGUES = {"NFL"}  # 2-way markets where a regulation+OT tie is possible


@dataclass(frozen=True)
class RuleSet:
    includes_overtime: bool
    tie: str  # "push" (stake refunded), "no" (all YES lose), "split", "n/a"
    postponement: str  # e.g. "void", "makeup_window", "resolves_no"
    source: str


REGISTRY: dict[str, RuleSet] = {
    # US books: moneyline includes OT (NHL includes shootout); 2-way NFL tie is a push;
    # postponed games beyond the book's window are voided (stakes returned).
    "sportsbook:moneyline": RuleSet(True, "push", "void", "book house rules (research 01/02)"),
    "sportsbook:spread": RuleSet(True, "push", "void", "book house rules"),
    "sportsbook:total": RuleSet(True, "push", "void", "book house rules"),
}


def register(key: str, rules: RuleSet) -> None:
    REGISTRY[key] = rules


def compare_rules(keys: list[str], league: str = "") -> tuple[bool, list[str]]:
    """Return (compatible, notes). Unknown rules are treated as a mismatch."""
    sets = []
    for k in keys:
        r = REGISTRY.get(k)
        if r is None:
            return False, [f"no rules on file for {k}"]
        sets.append((k, r))
    notes = []
    fields = ["includes_overtime", "postponement"]
    if league.upper() in TIE_LEAGUES:
        fields.append("tie")
    for f in fields:
        vals = {k: asdict(r)[f] for k, r in sets}
        if len(set(vals.values())) > 1:
            notes.append(f"{f} differs: " + ", ".join(f"{k}={v}" for k, v in vals.items()))
    return (not notes, notes)
