import re
import unicodedata
from dataclasses import dataclass, field

from rapidfuzz import fuzz

MIN_SUBSTRING_LEN = 2
FUZZY_MIN_LEN = 3
FUZZY_CUTOFF = 75
AMBIGUOUS_GAP = 5


@dataclass
class MatchResult:
    status: str
    product: dict | None = None
    candidates: list[dict] = field(default_factory=list) 


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[\s\-_·.,，。!！?？、'\"「」]+", "", text)


def _keys(product: dict) -> list[str]:
    raw = [product["name"], *re.split(r"[,，、;；]", product.get("aliases") or "")]
    return [k for k in (normalize(x) for x in raw) if k]


def _matched(product: dict) -> MatchResult:
    return MatchResult("matched", product=product)


def _ambiguous_or_matched(found: list[dict]) -> MatchResult:
    if len(found) == 1:
        return _matched(found[0])
    return MatchResult("ambiguous", candidates=sorted(found, key=lambda p: p["id"]))


def match_product(name: str, products: list[dict]) -> MatchResult:

    q = normalize(name)
    if not q or not products:
        return MatchResult("not_found")


    exact = [p for p in products if q in _keys(p)]
    if exact:
        return _ambiguous_or_matched(exact)


    if len(q) >= MIN_SUBSTRING_LEN:
        contains = [
            p for p in products
            if any(len(k) >= MIN_SUBSTRING_LEN and (q in k or k in q) for k in _keys(p))
        ]
        if contains:
            return _ambiguous_or_matched(contains)


    if len(q) >= FUZZY_MIN_LEN:
        scored = sorted(
            ((max(fuzz.ratio(q, k) for k in _keys(p)), p) for p in products),
            key=lambda x: -x[0],
        )
        top_score = scored[0][0]
        if top_score >= FUZZY_CUTOFF:
            close = [p for score, p in scored if score >= top_score - AMBIGUOUS_GAP]
            return _ambiguous_or_matched(close)

    return MatchResult("not_found")