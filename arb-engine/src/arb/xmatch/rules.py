"""Rules-text features, structured diff and rules-only classification for cross-venue pairs.

Fields compared (what the brief asks for): resolution source, deadline and time zone,
what counts as YES (comparator + threshold), and how ties, cancellations, delays and
ambiguous outcomes are handled.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

EXACT, EQUIVALENT, MISMATCH, UNSURE = "EXACT", "EQUIVALENT", "MISMATCH", "UNSURE"

MONTHS = {
    m: i + 1
    for i, m in enumerate(
        [
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ]
    )
}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9

KNOWN_SOURCES = {
    "associated press": "ap",
    "the ap": "ap",
    " ap ": "ap",
    "federal reserve": "federal reserve",
    "fomc": "federal reserve",
    "bureau of labor statistics": "bls",
    "bls": "bls",
    "bureau of economic analysis": "bea",
    "bea": "bea",
    "cf benchmarks": "cf benchmarks",
    "coingecko": "coingecko",
    "coinmarketcap": "coinmarketcap",
    "coinbase": "coinbase",
    "binance": "binance",
    "noaa": "noaa",
    "national weather service": "nws",
    "nws": "nws",
    "national hurricane center": "nhc",
    "wikipedia": "wikipedia",
    "rotten tomatoes": "rotten tomatoes",
    "billboard": "billboard",
    "box office mojo": "box office mojo",
    "decision desk": "decision desk",
    "fox news": "fox news",
    "nbc": "nbc",
    "cnn": "cnn",
    "congress.gov": "congress.gov",
    "senate.gov": "senate.gov",
    "house.gov": "house.gov",
    "white house": "white house",
    "supreme court": "supreme court",
    "treasury": "treasury",
    "s&p dow jones": "s&p",
    "cme": "cme",
    "nasdaq": "nasdaq",
    "nyse": "nyse",
    "spotify": "spotify",
    "youtube": "youtube",
    "x.com": "x.com",
    "twitter": "x.com",
    "apple": "apple",
}

TZ_RE = r"(ET|EST|EDT|Eastern|UTC|GMT|PT|PST|PDT|Pacific|CT|CST|CDT|Central|MT)"
TIME_RE = r"(\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)|\d{1,2}:\d{2}|noon|midnight)"
DATE_RE = re.compile(
    r"(?P<pre>by|before|on or before|no later than|prior to|on|as of|at|through|until|after)?\s*"
    r"(?P<mon>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+"
    r"(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<year>20\d\d)"
    r"(?:,?\s*(?:at\s*)?" + TIME_RE + r")?(?:\s*" + TZ_RE + r")?",
    re.I,
)
NUM = r"\$?\s?(-?\d[\d,]*(?:\.\d+)?)\s*(k|m|mm|million|b|bn|billion|t|trillion|%|percent|bps)?"
CMP_PATTERNS = [
    (r"(?:at least|greater than or equal to|or more|or higher|or above|≥|>=)", ">="),
    (r"(?:at most|less than or equal to|or less|or lower|or below|≤|<=)", "<="),
    (r"(?:above|over|greater than|more than|exceeds?|exceeding|higher than|>)", ">"),
    (r"(?:below|under|less than|fewer than|lower than|<)", "<"),
    (r"(?:between)", "between"),
]
CLAUSES = {
    "tie": r"\btie[sd]?\b|\bdead heat\b|\bdraw\b",
    "cancellation": r"cancel|called off|does not take place|not held|withdraw",
    "delay": r"postpone|delay|reschedul|suspend",
    "ambiguous": r"ambigu|unclear|disput|fair (?:market )?price|last traded price|"
    r"discretion|resolves? (?:to )?(?:no|\$?0)\b|no data is available|data (?:is )?unavailable",
}


def num_value(s: str, unit: str | None) -> float:
    v = float(s.replace(",", ""))
    u = (unit or "").lower()
    mult = {
        "k": 1e3,
        "m": 1e6,
        "mm": 1e6,
        "million": 1e6,
        "b": 1e9,
        "bn": 1e9,
        "billion": 1e9,
        "t": 1e12,
        "trillion": 1e12,
    }.get(u, 1.0)
    return v * mult


@dataclass
class RulesFacts:
    sources: list[str] = field(default_factory=list)
    deadline: str | None = None  # ISO date
    deadline_tz: str | None = None
    deadline_kind: str | None = None  # by / on / after ...
    comparator: str | None = None
    thresholds: list[float] = field(default_factory=list)
    clauses: dict[str, str] = field(default_factory=dict)
    scope: dict[str, str] = field(default_factory=dict)  # what is measured, where, when

    def as_dict(self) -> dict:
        return asdict(self)


def _norm_tz(tz: str | None) -> str | None:
    if not tz:
        return None
    t = tz.upper()
    if t in {"ET", "EST", "EDT", "EASTERN"}:
        return "ET"
    if t in {"PT", "PST", "PDT", "PACIFIC"}:
        return "PT"
    if t in {"CT", "CST", "CDT", "CENTRAL"}:
        return "CT"
    if t in {"UTC", "GMT"}:
        return "UTC"
    return t


def _numbers_in(text: str) -> list[float]:
    nums = []
    bare = DATE_RE.sub(" ", f" {text} ")
    bare = re.sub(TIME_RE, " ", bare, flags=re.I)
    bare = re.sub(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b", " ", bare)
    for m in re.finditer(NUM, bare, re.I):
        raw = m.group(1)
        if re.fullmatch(r"20\d\d", raw.replace(",", "")):  # a year, not a threshold
            continue
        unit = m.group(2)
        try:
            v = num_value(raw, unit)
        except ValueError:
            continue
        if unit or "$" in m.group(0) or "," in raw or "." in raw or v >= 10:
            nums.append(round(v, 6))
    return sorted(set(nums))[:8]


def extract(rules: str, source_field: str = "", title: str = "") -> RulesFacts:
    text = f" {title} . {rules} "
    low = text.lower()
    f = RulesFacts()
    srcs = set()
    for k, v in KNOWN_SOURCES.items():
        if k in f" {low} " or k in source_field.lower():
            srcs.add(v)
    for u in re.findall(r"https?://(?:www\.)?([a-z0-9.-]+)", (rules + " " + source_field).lower()):
        srcs.add(u)
    f.sources = sorted(srcs)
    dates = []
    for m in DATE_RE.finditer(text):
        try:
            d = date(int(m["year"]), MONTHS[m["mon"].lower()[:3]], int(m["day"]))
        except (KeyError, ValueError):
            continue
        tz = None
        for g in m.groups()[::-1]:
            if g and re.fullmatch(TZ_RE, g, re.I):
                tz = g
                break
        if tz is None:  # "12:00 AM ET on January 1": the zone can sit before the date
            tz_m = re.findall(TZ_RE + r"\b", text[max(0, m.start() - 25) : m.start()])
            tz = tz_m[-1] if tz_m else None
        pre = (m["pre"] or "").lower()
        before = text[max(0, m.start() - 45) : m.start()].lower()
        w = re.findall(r"\b(on or before|no later than|prior to|before|by|until|through)\b", before)
        if w and pre in {"", "on", "at"}:
            pre = w[-1]  # e.g. "before 12:00 AM ET on January 1" is a window, not a point
        dates.append((d, pre, _norm_tz(tz)))
    if dates:
        # the deadline is the latest date stated with a deadline word, else the latest date
        dl = [
            x
            for x in dates
            if x[1]
            in {
                "by",
                "before",
                "on or before",
                "no later than",
                "prior to",
                "through",
                "until",
                "on",
            }
        ]
        d, kind, tz = max(dl or dates, key=lambda x: x[0])
        if re.search(r"at any (?:point|time)|any time", low):
            kind = kind if kind in WINDOW else "before"
        if kind in {"before", "prior to"}:  # "before Jan 1" is the same deadline as "by Dec 31"
            d, kind = d - timedelta(days=1), "by"
        f.deadline, f.deadline_kind = d.isoformat(), kind or None
        f.deadline_tz = tz or next((x[2] for x in dates if x[2]), None)
    for pat, op in CMP_PATTERNS:
        m = re.search(pat + r"\s*" + NUM, text, re.I) or re.search(NUM + r"\s*" + pat, text, re.I)
        if m:
            f.comparator = op
            break
    # Thresholds come from the market's own title and outcome when they state numbers
    # (e.g. "$73 to $73.99"); the rules text often carries unrelated numbers ("trimmed 20%").
    f.thresholds = _numbers_in(title) or _numbers_in(rules)
    f.scope = scope_of(title)
    sentences = re.split(r"(?<=[.!?])\s+", rules)
    for k, pat in CLAUSES.items():
        hit = next((s.strip() for s in sentences if re.search(pat, s, re.I)), None)
        if hit:
            f.clauses[k] = hit[:300]
    return f


INVERSE = {">": "<=", ">=": "<", "<": ">=", "<=": ">"}

# ----- scope: the thing being measured, read from the title and outcome only -----
STATES = [
    "alabama",
    "alaska",
    "arizona",
    "arkansas",
    "california",
    "colorado",
    "connecticut",
    "delaware",
    "florida",
    "georgia",
    "hawaii",
    "idaho",
    "illinois",
    "indiana",
    "iowa",
    "kansas",
    "kentucky",
    "louisiana",
    "maine",
    "maryland",
    "massachusetts",
    "michigan",
    "minnesota",
    "mississippi",
    "missouri",
    "montana",
    "nebraska",
    "nevada",
    "ohio",
    "oklahoma",
    "oregon",
    "pennsylvania",
    "tennessee",
    "texas",
    "utah",
    "vermont",
    "virginia",
    "washington",
    "wisconsin",
    "wyoming",
] + [
    "new hampshire",
    "new jersey",
    "new mexico",
    "new york",
    "north carolina",
    "north dakota",
    "rhode island",
    "south carolina",
    "south dakota",
    "west virginia",
]
STATE_RE = re.compile(r"\b(" + "|".join(sorted(STATES, key=len, reverse=True)) + r")\b")
COMMODITIES = {
    "diesel": r"\bdiesel\b",
    "gasoline": r"\bgas(?:oline)?\b(?! station)",
    "bitcoin": r"\b(?:bitcoin|btc)\b",
    "ethereum": r"\b(?:ethereum|eth)\b",
    "solana": r"\b(?:solana|sol)\b",
    "xrp": r"\bxrp\b",
    "core_cpi": r"\bcore (?:cpi|inflation)\b",
    "cpi": r"(?<!core )\b(?:cpi|inflation)\b",
    "pce": r"\bpce\b",
    "fed_rate": r"\bfed(?:eral)? (?:funds )?rate\b|\bfomc\b",
    "unemployment": r"\bunemployment\b",
    "gdp": r"\bgdp\b",
}
AGG = [
    ("max", r"\bhow high\b|\bhighest\b|\bmax(?:imum)?\b|\bpeak\b"),
    ("min", r"\bhow low\b|\blowest\b|\bmin(?:imum)?\b"),
    ("end", r"\bend of\b|\byear-end\b|\bat year end\b|\bclose of\b"),
]
PERIOD = [
    ("week", r"\bthis week\b|\bweekly\b"),
    (
        "month",
        r"\bthis month\b|\bmonthly\b|\bin (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* \d{4}\b",
    ),
    ("year", r"\bthis year\b|\bin \d{4}\b|\byear-end\b|\bend of \d{4}\b"),
    (
        "day",
        r"\btoday\b|\btomorrow\b|\bon (?:mon|tue|wed|thu|fri|sat|sun)|\bon (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* \d",
    ),
]


def _clock(t: str) -> str | None:
    t = t.lower().replace(".", "").replace(" ", "")
    if t == "noon":
        return "12:00"
    if t == "midnight":
        return "00:00"
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(am|pm)?", t)
    if not m:
        return None
    h, mi = int(m[1]), int(m[2] or 0)
    if m[3] == "pm" and h != 12:
        h += 12
    if m[3] == "am" and h == 12:
        h = 0
    return f"{h:02d}:{mi:02d}" if h < 24 and mi < 60 else None


def scope_of(title: str) -> dict[str, str]:
    """Geography, commodity, aggregation, period and clock time named in the title.

    Two markets with the same threshold and end date still differ when one is New Jersey gas and
    the other US diesel, or one is the 4pm print and the other the 5pm print."""
    low = title.lower()
    out: dict[str, str] = {}
    geo = sorted(set(STATE_RE.findall(low)))
    out["geo"] = ",".join(geo) if geo else "national"
    com = sorted(k for k, pat in COMMODITIES.items() if re.search(pat, low))
    if com:
        out["commodity"] = ",".join(com)
    agg = [k for k, pat in AGG if re.search(pat, low)]
    if agg:
        out["aggregation"] = agg[0]
    per = [k for k, pat in PERIOD if re.search(pat, low)]
    if per:
        out["period"] = per[0]
    clocks = [c for c in (_clock(t) for t in re.findall(TIME_RE, title, re.I)) if c]
    if clocks:
        out["clock"] = ",".join(sorted(set(clocks)))
    return out


def scope_status(a: dict[str, str], b: dict[str, str]) -> tuple[str, list[str]]:
    """'different' when a field is named on both sides with different values."""
    diffs, gaps = [], []
    for k in ("geo", "commodity", "aggregation", "period", "clock"):
        x, y = a.get(k), b.get(k)
        if x and y and x != y:
            diffs.append(f"{k}: {x} vs {y}")
        elif bool(x) != bool(y) and k in ("aggregation", "clock"):
            gaps.append(f"{k} on one side only ({x or y})")
    if diffs:
        return "different", diffs
    if gaps:
        return "missing_one", gaps
    return "same", []


def diff(a: RulesFacts, b: RulesFacts) -> dict[str, dict]:
    def cmp(x, y) -> str:
        if x in (None, [], {}) and y in (None, [], {}):
            return "missing_both"
        if x in (None, [], {}) or y in (None, [], {}):
            return "missing_one"
        return "same" if x == y else "different"

    out = {
        "resolution_source": {
            "a": a.sources,
            "b": b.sources,
            "status": (
                "missing_one"
                if bool(a.sources) != bool(b.sources)
                else "missing_both"
                if not a.sources
                else ("same" if set(a.sources) & set(b.sources) else "different")
            ),
        },
        "deadline": {"a": a.deadline, "b": b.deadline, "status": cmp(a.deadline, b.deadline)},
        "deadline_kind": {
            "a": a.deadline_kind,
            "b": b.deadline_kind,
            "status": _kind_status(a.deadline_kind, b.deadline_kind),
        },
        "time_zone": {
            "a": a.deadline_tz,
            "b": b.deadline_tz,
            "status": cmp(a.deadline_tz, b.deadline_tz),
        },
        "yes_condition": {
            "a": {"comparator": a.comparator, "thresholds": a.thresholds},
            "b": {"comparator": b.comparator, "thresholds": b.thresholds},
            "status": _yes_status(a, b),
        },
    }
    sst, sreasons = scope_status(a.scope, b.scope)
    out["scope"] = {"a": a.scope, "b": b.scope, "status": sst, "detail": sreasons}
    for k in CLAUSES:
        out[k] = {
            "a": a.clauses.get(k),
            "b": b.clauses.get(k),
            "status": cmp(bool(a.clauses.get(k)) or None, bool(b.clauses.get(k)) or None),
        }
    return out


POINT = {"on", "as of", "at"}
WINDOW = {"by", "before", "on or before", "no later than", "prior to", "through", "until"}


def _kind_status(a: str | None, b: str | None) -> str:
    """'on Dec 31' is a point in time; 'by Dec 31' is any time up to it. Those differ."""
    if not a or not b:
        return "missing_one" if (a or b) else "missing_both"
    ga = "point" if a in POINT else "window" if a in WINDOW else a
    gb = "point" if b in POINT else "window" if b in WINDOW else b
    return "same" if ga == gb else "different"


def _yes_status(a: RulesFacts, b: RulesFacts) -> str:
    ta, tb = set(a.thresholds), set(b.thresholds)
    if ta and tb and ta != tb:
        return "different"  # e.g. "$73 to $73.99" vs "$73 to $73.2499": different ranges
    if a.comparator and b.comparator:
        if a.comparator == b.comparator:
            return "same"
        if INVERSE.get(a.comparator) == b.comparator:
            return "inverse"
        return "different"
    if a.comparator or b.comparator:
        return "missing_one"
    return "same" if (ta & tb) else "missing_both"


def classify(d: dict[str, dict]) -> tuple[str, list[str], str]:
    """Rules-only classification. Returns (class, reasons, orientation 'same'|'inverse')."""
    reasons: list[str] = []
    orient = "inverse" if d["yes_condition"]["status"] == "inverse" else "same"
    if d["yes_condition"]["status"] == "different":
        reasons.append("YES condition differs (threshold or comparator)")
    if d["deadline"]["status"] == "different":
        reasons.append(f"deadline differs: {d['deadline']['a']} vs {d['deadline']['b']}")
    if d["deadline_kind"]["status"] == "different":
        reasons.append(
            f"point in time vs any time before: '{d['deadline_kind']['a']}' vs "
            f"'{d['deadline_kind']['b']}'"
        )
    sc = d.get("scope", {"status": "same", "detail": []})
    if sc["status"] == "different":
        reasons.append("measures something else: " + "; ".join(sc["detail"]))
    if reasons:
        return MISMATCH, reasons, orient
    if d["time_zone"]["status"] == "different":
        reasons.append(f"time zone differs: {d['time_zone']['a']} vs {d['time_zone']['b']}")
        return MISMATCH, reasons, orient
    if d["resolution_source"]["status"] == "different":
        reasons.append("resolution sources differ")
    unknown = [k for k in ("deadline", "yes_condition") if d[k]["status"].startswith("missing")]
    if unknown:
        reasons.append("not stated on both sides: " + ", ".join(unknown))
    clause_gaps = [k for k in CLAUSES if d[k]["status"] == "missing_one"]
    if clause_gaps:
        reasons.append("handled on one side only: " + ", ".join(clause_gaps))
    core_same = d["deadline"]["status"] == "same" and d["yes_condition"]["status"] in {
        "same",
        "inverse",
    }
    if sc["status"] == "missing_one":
        return UNSURE, reasons + sc["detail"], orient
    if not core_same:
        return UNSURE, reasons or ["deadline or YES condition not confirmed"], orient
    if (
        d["resolution_source"]["status"] == "same"
        and d["time_zone"]["status"] == "same"
        and not clause_gaps
    ):
        return EXACT, reasons or ["same source, deadline, time zone and YES condition"], orient
    if d["resolution_source"]["status"] != "different":
        return EQUIVALENT, reasons or ["same deadline and YES condition"], orient
    return UNSURE, reasons, orient


def rules_hash(a: str, b: str) -> str:
    return hashlib.sha1((a or "").encode() + b"\x00" + (b or "").encode()).hexdigest()[:16]
