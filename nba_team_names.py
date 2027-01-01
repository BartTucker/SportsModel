"""Canonical ESPN names for known NBA aliases used by sportsbooks."""

NBA_TEAMS = {
    "Atlanta Hawks": ("atl",),
    "Boston Celtics": ("bos",),
    "Brooklyn Nets": ("bkn", "brk"),
    "Charlotte Hornets": ("cha", "cho"),
    "Chicago Bulls": ("chi",),
    "Cleveland Cavaliers": ("cle",),
    "Dallas Mavericks": ("dal",),
    "Denver Nuggets": ("den",),
    "Detroit Pistons": ("det",),
    "Golden State Warriors": ("gs", "gsw"),
    "Houston Rockets": ("hou",),
    "Indiana Pacers": ("ind",),
    "LA Clippers": ("lac", "la", "los angeles"),
    "Los Angeles Lakers": ("lal",),
    "Memphis Grizzlies": ("mem",),
    "Miami Heat": ("mia",),
    "Milwaukee Bucks": ("mil",),
    "Minnesota Timberwolves": ("min",),
    "New Orleans Pelicans": ("no", "nop", "nola"),
    "New York Knicks": ("ny", "nyk"),
    "Oklahoma City Thunder": ("okc",),
    "Orlando Magic": ("orl",),
    "Philadelphia 76ers": ("phi", "phl"),
    "Phoenix Suns": ("phx", "pho"),
    "Portland Trail Blazers": ("por",),
    "Sacramento Kings": ("sac",),
    "San Antonio Spurs": ("sa", "sas"),
    "Toronto Raptors": ("tor",),
    "Utah Jazz": ("utah", "uta"),
    "Washington Wizards": ("wsh", "was"),
}

_ALIASES = {}
for _name, _prefixes in NBA_TEAMS.items():
    _low = _name.lower()
    _nickname = "trail blazers" if _name == "Portland Trail Blazers" else _low.rsplit(" ", 1)[1]
    _ALIASES[_low] = _name
    for _prefix in _prefixes:
        _ALIASES[f"{_prefix} {_nickname}"] = _name
_ALIASES["philadelphia sixers"] = "Philadelphia 76ers"
_ALIASES["phi sixers"] = "Philadelphia 76ers"


def canonical_nba_team(name):
    """Return the ESPN name for a known alias; preserve unrecognized names."""
    text = str(name or "")
    return _ALIASES.get(" ".join(text.lower().split()), text)
