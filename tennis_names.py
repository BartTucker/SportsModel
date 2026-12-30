"""Strict tennis player name normalization and matching.

Shared by build_tennis_ratings.py, update_tennis.py, and grade_results.py.
Never guesses when an initial or partial name matches more than one player.
"""
import re
import unicodedata

_NON_WORD_RE = re.compile(r"[^a-z0-9\s]+")
_SPACE_RE = re.compile(r"\s+")
_DOUBLES_RE = re.compile(r"(?:/|\s&\s|\band\b)", re.I)


def is_doubles_name(name: str) -> bool:
    s = str(name or "").strip()
    if not s:
        return False
    return "/" in s or " & " in s


def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def reorder_comma_name(name: str) -> str:
    """Convert 'Last, First' to 'First Last'."""
    s = str(name or "").strip()
    if "," in s:
        parts = [p.strip() for p in s.split(",", 1)]
        if parts[0] and parts[1]:
            return f"{parts[1]} {parts[0]}"
    return s


def norm_player(name: str) -> str:
    """Canonical lowercase ASCII name key: 'First Last'."""
    s = reorder_comma_name(name)
    s = strip_accents(s).lower()
    # Replace hyphens and apostrophes with spaces so 'De Minaur' / 'O'Connell'
    # / 'Auger-Aliassime' normalize consistently across feeds.
    s = _NON_WORD_RE.sub(" ", s)
    return _SPACE_RE.sub(" ", s).strip()


def _name_tokens(norm_name: str):
    return [t for t in norm_name.split() if t]


class PlayerMatcher:
    """Strict matcher against a dict of {canonical_key: player_record}."""

    def __init__(self, players: dict):
        self.players = players or {}
        self.exact = {}
        self.no_space = {}
        self.by_last_initial = {}  # (last_token, first_initial) -> set of keys
        self.by_multi_last_initial = {}  # (multi_last, first_initial) -> set of keys

        for key, rec in self.players.items():
            ck = norm_player(key)
            if not ck:
                continue
            self.exact[ck] = key
            display = norm_player(rec.get("name", "")) if isinstance(rec, dict) else ""
            if display and display not in self.exact:
                self.exact[display] = key

            compact = ck.replace(" ", "")
            self.no_space.setdefault(compact, set()).add(key)

            toks = _name_tokens(ck)
            if len(toks) >= 2:
                first_init = toks[0][0]
                last_tok = toks[-1]
                self.by_last_initial.setdefault((last_tok, first_init), set()).add(key)
                if len(toks) >= 3:
                    # Handle compound surnames like 'de minaur', 'auger aliassime', 'van de zandschulp'
                    multi_last = " ".join(toks[1:])
                    self.by_multi_last_initial.setdefault((multi_last, first_init), set()).add(key)

    def match(self, raw_name: str):
        """Return canonical key in self.players, or None if unmatched/ambiguous."""
        if not raw_name or is_doubles_name(raw_name):
            return None
        s = str(raw_name).strip()
        if not s:
            return None

        # 1. Exact normalized match (handles 'First Last' and 'Last, First')
        nk = norm_player(s)
        if nk in self.exact:
            return self.exact[nk]

        # 2. Compact (no-space) exact match if unambiguous (e.g. 'De Minaur' vs 'Deminaur')
        compact = nk.replace(" ", "")
        c_hits = self.no_space.get(compact)
        if c_hits and len(c_hits) == 1:
            return next(iter(c_hits))

        # 3. Initial forms: 'F. Last', 'F Last', 'Last F.', 'Last F' (strictly unambiguous)
        toks = _name_tokens(nk)
        if len(toks) >= 2:
            # Case A: first token is a single initial ('c alcaraz', 'a de minaur')
            if len(toks[0]) == 1:
                init = toks[0]
                rest = " ".join(toks[1:])
                hits = self.by_multi_last_initial.get((rest, init)) or self.by_last_initial.get((rest, init))
                if hits and len(hits) == 1:
                    return next(iter(hits))
            # Case B: last token is a single initial ('alcaraz c', 'de minaur a')
            if len(toks[-1]) == 1:
                init = toks[-1]
                rest = " ".join(toks[:-1])
                hits = self.by_multi_last_initial.get((rest, init)) or self.by_last_initial.get((rest, init))
                if hits and len(hits) == 1:
                    return next(iter(hits))

        return None
