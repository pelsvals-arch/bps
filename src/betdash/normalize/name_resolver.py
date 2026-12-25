"""Resolve bookmaker participant names to canonical player names."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any

from betdash.normalize.registry import normalize_name

_CYR_TO_LAT = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
    "і": "i",
    "ї": "yi",
    "є": "ye",
    "ґ": "g",
}
_LAT_TO_CYR = {
    # common reverse hints for matching; not used for generation, but for token normalization
}


def translit_cyrillic(text: str) -> str:
    out = []
    for ch in str(text).lower():
        out.append(_CYR_TO_LAT.get(ch, ch))
    return "".join(out)


def _clean_name(value: str) -> str:
    text = str(value or "").strip()
    for pfx in ("name:", "unresolved:", "ambiguous:", "resolved:"):
        if text.startswith(pfx):
            return text[len(pfx) :].strip()
    return text


# Fuzzy resolution scans the whole candidate corpus per query; a 512-entry
# cache thrashes on real 8k+ name corpuses and costs minutes per linker pass.
@lru_cache(maxsize=32768)
def _norm_forms(text: str) -> tuple[str, ...]:
    t = normalize_name(text)
    t = translit_cyrillic(t)
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    forms = {t}
    base = t
    for a, b in [
        ("dzh", "j"),
        ("dzh", "dj"),
        ("kh", "h"),
        ("zh", "j"),
        ("ts", "c"),
        ("ch", "c"),
        ("sh", "s"),
        ("yo", "io"),
        ("yu", "iu"),
        ("ya", "ia"),
        ("ya", "ja"),
        ("ya", "j"),
        ("yu", "ju"),
        ("yo", "jo"),
        ("iy", "i"),
        ("yy", "y"),
        ("v", "w"),
        ("w", "v"),
    ]:
        forms.add(base.replace(a, b))
    # second pass
    f2 = set()
    for f in forms:
        f2.add(f.replace("c", "k").replace("z", "s").replace("v", "f"))
        f2.add(f.replace("j", "i").replace("y", "i"))
        f2.add(f.replace("dzh", "dj").replace("kh", "h").replace("ch", "c"))
    forms |= f2
    out = []
    seen = set()
    # Keep the plain normalized form first: callers treat out[0] as the
    # primary form, and set iteration order is not stable across processes.
    for f in [t, *forms]:
        f = re.sub(r"\s+", " ", f).strip()
        if f and f not in seen:
            seen.add(f)
            out.append(f)
    return tuple(out)


def norm_tokens(text: str) -> list[str]:
    forms = _norm_forms(text)
    # primary form
    t = forms[0]
    return [p for p in t.split() if p]


def _all_token_sets(text: str) -> list[set[str]]:
    out = []
    for f in _norm_forms(text):
        toks = [p for p in f.split() if p]
        if toks:
            out.append(set(toks))
    return out


_FUZZY_THRESHOLD = 0.86
# SequenceMatcher ratio <= 2*min(len)/(len(a)+len(b)); skip pairs whose length
# spread alone makes the fuzzy threshold unreachable.
_MAX_LEN_SPREAD = 2.0 / _FUZZY_THRESHOLD - 1.0


@lru_cache(maxsize=131072)
def _token_ratio(a: str, b: str) -> float:
    """Cached SequenceMatcher ratio; queries repeat heavily across corpuses."""
    return SequenceMatcher(None, a, b).ratio()


def _fuzzy_token_equal(a: str, b: str) -> bool:
    if a == b:
        return True
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    if len(long) > _MAX_LEN_SPREAD * len(short):
        return False
    return _token_ratio(short, long) >= _FUZZY_THRESHOLD


def _initial_compatible(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a[0] == b[0]:
        return True
    groups = ({"c", "k", "q"}, {"i", "j", "y"}, {"s", "z"}, {"v", "w"}, {"f", "p", "h"})
    return any(a[0] in group and b[0] in group for group in groups)


def _surname_initial(toks: list[str]) -> tuple[str, str] | None:
    if len(toks) == 2:
        a, b = toks
        if len(b) == 1:
            return a, b
        if len(a) == 1:
            return b, a
    return None


@dataclass(slots=True)
class ResolvedPlayer:
    canonical_name: str
    score: float
    method: str


def _token_keys(tok: str) -> set[str]:
    keys = {tok, tok[:4], tok[:3]}
    keys.add(tok.replace("z", "s").replace("j", "y").replace("c", "k").replace("v", "w"))
    keys.add(tok.replace("dzh", "dj").replace("kh", "h"))
    return {k for k in keys if len(k) >= 3}


class SackmannNameResolver:
    def __init__(self, names: list[str]):
        cleaned: list[str] = []
        seen_names: set[str] = set()
        for raw in names:
            name = _clean_name(str(raw))
            if name and name not in seen_names:
                seen_names.add(name)
                cleaned.append(name)
        self.names = cleaned
        self.by_norm: dict[str, str] = {}
        self.by_last: dict[str, list[str]] = {}
        self.by_key: dict[str, list[str]] = {}
        self.tokens: dict[str, set[str]] = {}
        for name in cleaned:
            n = normalize_name(name)
            if n:
                self.by_norm[n] = name
            toks = norm_tokens(name)
            self.tokens[name] = set(toks).union(*_all_token_sets(name))
            for tok in set(toks):
                for k in _token_keys(tok):
                    self.by_key.setdefault(k, []).append(name)
            if toks:
                last = toks[-1]
                self.by_last.setdefault(last, []).append(name)
                first = toks[0]
                if first != last:
                    self.by_last.setdefault(first, []).append(name)

    @classmethod
    def from_db(cls, db_path: str | Path) -> SackmannNameResolver:
        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute(
                "SELECT name, COUNT(*) c FROM (SELECT winner_name name FROM sackmann_matches UNION ALL SELECT loser_name name FROM sackmann_matches) WHERE name IS NOT NULL AND TRIM(name)<>'' GROUP BY name ORDER BY c DESC"
            ).fetchall()
        finally:
            conn.close()
        return cls([str(r[0]) for r in rows])

    @classmethod
    def from_event_names(cls, names: list[str]) -> SackmannNameResolver:
        """Build a resolver from canonical event participant names (recent results)."""
        return cls([str(name) for name in names if str(name or "").strip()])

    @classmethod
    def from_canonical_events(cls, db_path: str | Path) -> SackmannNameResolver:
        """Build a resolver from names already stored in canonical_events."""
        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute(
                """
                SELECT value
                FROM canonical_events, json_each(canonical_events.participant_ids)
                WHERE sport = 'tennis'
                """
            ).fetchall()
        finally:
            conn.close()
        names = sorted({str(r[0]) for r in rows if str(r[0] or "").strip()})
        return cls(names)

    @classmethod
    def from_espn_events(cls, db_path: str | Path) -> SackmannNameResolver:
        """Build a resolver only from recent ESPN-sourced canonical events."""
        return cls.from_recent_events(db_path, prefixes=("espn:",))

    @classmethod
    def from_recent_events(
        cls, db_path: str | Path, *, prefixes: tuple[str, ...] = ("espn:", "te:")
    ) -> SackmannNameResolver:
        """Build a resolver from recent-results canonical events (ESPN/TE)."""
        if not prefixes:
            return cls([])
        clauses = " OR ".join("event_uid LIKE ?" for _ in prefixes)
        params = tuple(f"{prefix}%" for prefix in prefixes)
        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute(
                f"""
                SELECT value
                FROM canonical_events, json_each(canonical_events.participant_ids)
                WHERE sport = 'tennis' AND ({clauses})
                """,
                params,
            ).fetchall()
        finally:
            conn.close()
        names = sorted({str(r[0]) for r in rows if str(r[0] or "").strip()})
        return cls(names)

    def resolve(self, raw_name: str, min_score: float = 0.72) -> ResolvedPlayer | None:
        name = str(raw_name or "")
        for pfx in ("name:", "unresolved:", "ambiguous:", "resolved:"):
            if name.startswith(pfx):
                name = name[len(pfx) :]
        n = normalize_name(name)
        if not n:
            return None
        if n in self.by_norm:
            return ResolvedPlayer(self.by_norm[n], 1.0, "exact_norm")

        q_sets = _all_token_sets(name)
        if not q_sets:
            return None
        cand_names: list[str] = []
        seen: set[str] = set()
        for qset in q_sets:
            for t in qset:
                for c in self.by_last.get(t, []):
                    if c not in seen:
                        seen.add(c)
                        cand_names.append(c)
                for k in _token_keys(t):
                    for c in self.by_key.get(k, []):
                        if c not in seen:
                            seen.add(c)
                            cand_names.append(c)
        # if still small, try prefix scan over keys
        if len(cand_names) < 5:
            for qset in q_sets:
                for t in qset:
                    pfx = t[:3]
                    if len(pfx) >= 3:
                        for k, clist in self.by_key.items():
                            if k.startswith(pfx) or pfx.startswith(k):
                                for c in clist:
                                    if c not in seen:
                                        seen.add(c)
                                        cand_names.append(c)
        if not cand_names:
            return None

        best_name = None
        best_score = 0.0
        for cand in cand_names:
            cset = self.tokens.get(cand, set())
            if not cset:
                continue  # pragma: no cover - indexed candidates always have tokens
            ctoks = norm_tokens(cand)
            score = 0.0
            # Cyrillic full name vs Latin surname/initial result name:
            # transliterate the query and compare exact surname to candidate
            # first/last token. This is deliberately limited to mixed-script
            # queries so Latin/Latin tests remain strict.
            if any("а" <= ch <= "я" or ch == "ё" for ch in name.casefold()):
                cyr_surname = translit_cyrillic(normalize_name(name)).split()
                for candidate_token in ctoks:
                    if cyr_surname and cyr_surname[0] == candidate_token:
                        score = 0.94
                        break
            for qset in q_sets:
                qtoks = sorted(qset)
                # Fuzzy token matching handles transliteration and typo variants
                # such as "sanches martines" vs "sanchez martinez".
                matched = sum(
                    1
                    for qt in qset
                    if any(
                        _fuzzy_token_equal(qt, ct)
                        or (len(qt) == 1 and len(ct) == 1 and _initial_compatible(qt, ct))
                        for ct in cset
                    )
                )
                has_initial = any(len(token) == 1 for token in qset)
                multi_q = [token for token in qset if len(token) > 1]
                matched_multi = sum(
                    1 for qt in multi_q if any(_fuzzy_token_equal(qt, ct) for ct in cset)
                )
                if multi_q and matched_multi == 0:
                    continue
                if len(multi_q) >= 2 and matched_multi < 2:
                    continue
                if len(qset) >= 2 and matched < (1 if has_initial else 2):
                    continue  # pragma: no cover - a found candidate always matches one token
                overlap = matched / max(1, len(qset) + len(cset) - matched)
                sm = _token_ratio(" ".join(sorted(qset)), " ".join(sorted(cset)))
                s0 = max(sm, overlap)
                # surname/initial heuristics
                if len(qtoks) == 2 and len(ctoks) == 2:
                    c1, c2 = ctoks
                    matched_surname = False
                    for q_surname, q_initial in ((qtoks[0], qtoks[1]), (qtoks[1], qtoks[0])):
                        for c_surname, c_other in ((c1, c2), (c2, c1)):
                            if not _fuzzy_token_equal(q_surname, c_surname):
                                continue
                            if (
                                len(q_initial) == 1
                                and c_other
                                and not _initial_compatible(q_initial, c_other[0])
                            ):
                                continue
                            matched_surname = True
                            break
                        if matched_surname:
                            break
                    if matched_surname:
                        s0 = max(s0, 0.95)
                # single surname
                if len(qtoks) == 1 and any(
                    qtoks[0] == ct or SequenceMatcher(None, qtoks[0], ct).ratio() >= 0.86
                    for ct in cset
                ):
                    s0 = max(s0, 0.82)
                if len(qtoks) >= 3 and matched >= 2:
                    s0 = max(s0, 0.9)
                # last token match bonus
                if qtoks and ctoks and qtoks[-1] == ctoks[-1]:
                    s0 += 0.04
                if qtoks and ctoks and qtoks[0] == ctoks[-1]:
                    s0 += 0.04
                score = max(score, s0)
            if score > best_score:
                best_score, best_name = score, cand
        if best_name and best_score >= min_score:
            return ResolvedPlayer(best_name, min(best_score, 0.99), "fuzzy")
        return None


def resolve_event_ids(
    event: Any, resolver: SackmannNameResolver, min_score: float = 0.72
) -> Any | None:
    """Return a copy of ``event`` whose participant ids use canonical names.

    Returns None when either participant cannot be resolved, so callers never
    train/predict on a half-mapped match.
    """
    from betdash.normalize.models import CanonicalEvent

    names = []
    for raw in tuple(getattr(event, "participant_ids", ()) or ()):
        text = str(raw or "")
        for pfx in ("name:", "unresolved:", "ambiguous:", "resolved:"):
            if text.startswith(pfx):
                text = text[len(pfx) :]
                break
        resolved = resolver.resolve(text, min_score=min_score)
        if resolved is None:
            return None
        names.append(f"name:{resolved.canonical_name}")
    if len(names) != 2:
        return None
    start_at = getattr(event, "start_at", None)
    if not isinstance(start_at, datetime):
        return None
    return CanonicalEvent(
        event_uid=str(getattr(event, "event_uid", "")),
        sport=str(getattr(event, "sport", "tennis")),
        league=str(getattr(event, "league", "tennis")),
        participant_ids=tuple(names),
        start_at=start_at,
        mapping_confidence=float(getattr(event, "mapping_confidence", 0.9)),
    )
