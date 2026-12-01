"""Team-name normalization. Pro leagues use an explicit table; college uses fuzzy matching."""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

# "City|Nickname|ABBR[|extra alias...]"
_PRO = {
    "NFL": """Arizona|Cardinals|ARI
Atlanta|Falcons|ATL
Baltimore|Ravens|BAL
Buffalo|Bills|BUF
Carolina|Panthers|CAR
Chicago|Bears|CHI
Cincinnati|Bengals|CIN
Cleveland|Browns|CLE
Dallas|Cowboys|DAL
Denver|Broncos|DEN
Detroit|Lions|DET
Green Bay|Packers|GB
Houston|Texans|HOU
Indianapolis|Colts|IND
Jacksonville|Jaguars|JAX|JAC
Kansas City|Chiefs|KC
Las Vegas|Raiders|LV
Los Angeles|Chargers|LAC|LA Chargers
Los Angeles|Rams|LAR|LA Rams
Miami|Dolphins|MIA
Minnesota|Vikings|MIN
New England|Patriots|NE
New Orleans|Saints|NO
New York|Giants|NYG|NY Giants
New York|Jets|NYJ|NY Jets
Philadelphia|Eagles|PHI
Pittsburgh|Steelers|PIT
San Francisco|49ers|SF
Seattle|Seahawks|SEA
Tampa Bay|Buccaneers|TB
Tennessee|Titans|TEN
Washington|Commanders|WAS|WSH""",
    "NBA": """Atlanta|Hawks|ATL
Boston|Celtics|BOS
Brooklyn|Nets|BKN|BRK
Charlotte|Hornets|CHA
Chicago|Bulls|CHI
Cleveland|Cavaliers|CLE
Dallas|Mavericks|DAL
Denver|Nuggets|DEN
Detroit|Pistons|DET
Golden State|Warriors|GSW|GS
Houston|Rockets|HOU
Indiana|Pacers|IND
Los Angeles|Clippers|LAC|LA Clippers
Los Angeles|Lakers|LAL|LA Lakers
Memphis|Grizzlies|MEM
Miami|Heat|MIA
Milwaukee|Bucks|MIL
Minnesota|Timberwolves|MIN
New Orleans|Pelicans|NOP|NO
New York|Knicks|NYK|NY
Oklahoma City|Thunder|OKC
Orlando|Magic|ORL
Philadelphia|76ers|PHI|Sixers
Phoenix|Suns|PHX
Portland|Trail Blazers|POR|Blazers
Sacramento|Kings|SAC
San Antonio|Spurs|SAS|SA
Toronto|Raptors|TOR
Utah|Jazz|UTA
Washington|Wizards|WAS""",
    "NHL": """Anaheim|Ducks|ANA
Boston|Bruins|BOS
Buffalo|Sabres|BUF
Calgary|Flames|CGY
Carolina|Hurricanes|CAR
Chicago|Blackhawks|CHI
Colorado|Avalanche|COL
Columbus|Blue Jackets|CBJ
Dallas|Stars|DAL
Detroit|Red Wings|DET
Edmonton|Oilers|EDM
Florida|Panthers|FLA
Los Angeles|Kings|LAK|LA Kings
Minnesota|Wild|MIN
Montreal|Canadiens|MTL|Montréal Canadiens
Nashville|Predators|NSH
New Jersey|Devils|NJ|NJD
New York|Islanders|NYI|NY Islanders
New York|Rangers|NYR|NY Rangers
Ottawa|Senators|OTT
Philadelphia|Flyers|PHI
Pittsburgh|Penguins|PIT
San Jose|Sharks|SJ|SJS
Seattle|Kraken|SEA
St. Louis|Blues|STL|St Louis Blues
Tampa Bay|Lightning|TB|TBL
Toronto|Maple Leafs|TOR
Utah|Mammoth|UTA|Utah Hockey Club
Vancouver|Canucks|VAN
Vegas|Golden Knights|VGK
Washington|Capitals|WSH|WAS
Winnipeg|Jets|WPG""",
    "MLB": """Arizona|Diamondbacks|ARI|AZ
Atlanta|Braves|ATL
Baltimore|Orioles|BAL
Boston|Red Sox|BOS
Chicago|Cubs|CHC|Chicago C
Chicago|White Sox|CWS|CHW|Chicago WS
Cincinnati|Reds|CIN
Cleveland|Guardians|CLE
Colorado|Rockies|COL
Detroit|Tigers|DET
Houston|Astros|HOU
Kansas City|Royals|KC
Los Angeles|Angels|LAA|LA Angels
Los Angeles|Dodgers|LAD|LA Dodgers
Miami|Marlins|MIA
Milwaukee|Brewers|MIL
Minnesota|Twins|MIN
New York|Mets|NYM|New York M
New York|Yankees|NYY|New York Y
Athletics|Athletics|ATH|OAK|Oakland Athletics
Philadelphia|Phillies|PHI
Pittsburgh|Pirates|PIT
San Diego|Padres|SD
San Francisco|Giants|SF
Seattle|Mariners|SEA
St. Louis|Cardinals|STL
Tampa Bay|Rays|TB
Texas|Rangers|TEX
Toronto|Blue Jays|TOR
Washington|Nationals|WSH|WAS""",
}

_MULTI_CITY = {"los angeles", "new york", "chicago", "la", "ny"}


def clean(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = s.lower().replace("&", " and ")
    s = re.sub(r"\bst\.?\b", "st", s)
    s = re.sub(r"\bstate\b", "st", s)
    s = re.sub(r"\buniversity\b|\bthe\b", " ", s)
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _build() -> dict[str, dict[str, str]]:
    idx: dict[str, dict[str, str]] = {}
    for league, block in _PRO.items():
        m: dict[str, str] = {}
        for line in block.splitlines():
            city, nick, abbr, *extra = line.split("|")
            canon = f"{city} {nick}" if city != nick else nick
            for alias in [canon, nick, abbr, *extra]:
                m[clean(alias)] = canon
            if clean(city) not in _MULTI_CITY:
                m.setdefault(clean(city), canon)
        idx[league] = m
    return idx


_INDEX = _build()


def canonical(name: str, league: str) -> tuple[str, float]:
    """Return (canonical name, confidence in [0,1])."""
    c = clean(name)
    table = _INDEX.get(league.upper())
    if table is None:  # college or unknown: cleaned string is the key
        return c, 0.9
    if c in table:
        return table[c], 1.0
    best, score = c, 0.0
    for alias, canon in table.items():
        if len(alias) < 4:
            continue
        r = SequenceMatcher(None, c, alias).ratio()
        if alias in c or c in alias:
            r = max(r, 0.9)
        if r > score:
            best, score = canon, r
    return (best, score) if score >= 0.75 else (c, 0.0)


def same_team(a: str, b: str, league: str) -> float:
    ca, sa = canonical(a, league)
    cb, sb = canonical(b, league)
    if league.upper() in _INDEX:
        return min(sa, sb) if ca == cb and sa > 0 and sb > 0 else 0.0
    # college: fuzzy on cleaned names, mascot-insensitive prefix match
    if ca == cb:
        return 0.95
    if ca.startswith(cb) or cb.startswith(ca):
        return 0.85
    return SequenceMatcher(None, ca, cb).ratio() * 0.9
