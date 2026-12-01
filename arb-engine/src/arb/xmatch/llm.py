"""Optional LLM classifier for cross-venue pairs (used only when ANTHROPIC_API_KEY is set).

One Messages API call per pair via the official SDK, with a Pydantic schema for the
output. Refusals fall back server-side to another model; a final refusal or any error
returns None and the pair stays with the rules-based class for manual review.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Literal

from pydantic import BaseModel

log = logging.getLogger(__name__)
MODEL = "claude-opus-5-5"

SYSTEM = (
    "You compare the settlement rules of two prediction-market contracts listed on different "
    "exchanges. Decide whether a YES on contract A pays out in exactly the same states of the "
    "world as a YES on contract B (orientation 'same'), or exactly when B pays NO "
    "(orientation 'inverse'). Compare: resolution source, deadline and time zone, what counts "
    "as YES (thresholds, inclusive or strict comparison, point in time vs any time before), "
    "and how ties, cancellations, delays and ambiguous outcomes settle.\n"
    "EXACT: every field matches. EQUIVALENT: wording or source differs but no realistic "
    "outcome settles the two differently. MISMATCH: some realistic outcome settles them "
    "differently. UNSURE: the texts do not say enough to decide. When in doubt, choose "
    "MISMATCH or UNSURE: a wrong EXACT or EQUIVALENT loses money."
)


class PairVerdict(BaseModel):
    classification: Literal["EXACT", "EQUIVALENT", "MISMATCH", "UNSURE"]
    orientation: Literal["same", "inverse"]
    differences: list[str]
    reasoning: str


def available() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY"))


def classify_pair(a: dict, b: dict, diff: dict) -> PairVerdict | None:
    """a / b: {venue, title, outcome, rules, source, close}. diff: the structured rules diff."""
    if not available():
        return None
    try:
        import anthropic
    except ImportError:
        log.warning("ANTHROPIC_API_KEY is set but the anthropic package is not installed")
        return None
    client = anthropic.Anthropic()
    prompt = (
        f"Contract A ({a['venue']}):\nTitle: {a['title']}\nYES outcome: {a['outcome']}\n"
        f"Close: {a.get('close')}\nResolution source: {a.get('source')}\nRules:\n{a['rules']}\n\n"
        f"Contract B ({b['venue']}):\nTitle: {b['title']}\nYES outcome: {b['outcome']}\n"
        f"Close: {b.get('close')}\nResolution source: {b.get('source')}\nRules:\n{b['rules']}\n\n"
        f"Automated field diff (may be incomplete):\n{json.dumps(diff, default=str)[:4000]}"
    )
    try:
        resp = client.beta.messages.parse(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            output_format=PairVerdict,
            output_config={"effort": "high"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.RateLimitError:
        log.warning("LLM rate limited; pair left for manual review")
        return None
    except anthropic.APIStatusError as e:
        log.warning("LLM error %s; pair left for manual review", e.status_code)
        return None
    except anthropic.APIConnectionError:
        log.warning("LLM unreachable; pair left for manual review")
        return None
    if resp.stop_reason == "refusal":
        return None
    return resp.parsed_output
