"""Classificação, pontuação e expansão de busca por idioma de áudio (só Animes).

Totalmente isolado do Modo Cinema. Garante que termos de legenda como ``EngSub``,
``English Sub``, ``Multi-Sub`` ou ``Legendado PT-BR`` nunca sejam confundidos com áudio dublado.
"""
from __future__ import annotations

import re

AUDIO_PREFERENCES: tuple[str, ...] = ("any", "ja", "dual", "en", "pt-br")
AUDIO_BADGES: dict[str, str] = {
    "pt-br": "PT-BR",
    "dual": "Dual",
    "en": "EN Dub",
    "ja": "JP",
}

# Primeiro mascaramos expressões exclusivas de legenda para evitar falsos positivos de dublagem.
_SUB_ONLY_PATTERNS = (
    re.compile(
        r"\b(?:eng(?:lish)?|en|jpn?|japanese|pt[\s._-]?br|por(?:tuguese)?|multi|dual|soft|hard|raw|cc|sdh)"
        r"[\s._-]*subs?(?:titled|bed)?\b",
        re.I,
    ),
    re.compile(
        r"\bsubs?(?:titled|bed)?[\s._:-]*(?:eng(?:lish)?|en|jpn?|japanese|pt[\s._-]?br|por(?:tuguese)?|multi|dual)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:leg(?:endado)?|legendas?)[\s._:-]*(?:pt[\s._-]?br|por(?:tuguese)?|en|eng)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:pt[\s._-]?br|por(?:tuguese)?)[\s._:-]*(?:leg(?:endado)?|legendas?)\b",
        re.I,
    ),
)

_PT_BR_PATTERNS = (
    re.compile(r"\bpt[\s._-]?br\b", re.I),
    re.compile(r"\bdublado\b", re.I),
    re.compile(r"\b(?:portuguese|br)[\s._-]?dub(?:bed)?\b", re.I),
    re.compile(r"\b(?:audio|áudio)[\s._-]*(?:pt[\s._-]?br|portugues|português|dublado)\b", re.I),
    re.compile(r"\bdub(?:bed)?[\s._-]*pt[\s._-]?br\b", re.I),
)

_PT_DUB_MASK = (
    re.compile(r"\b(?:portuguese|br|pt[\s._-]?br)[\s._-]?dub(?:bed)?\b", re.I),
    re.compile(r"\bdub(?:bed)?[\s._-]*pt[\s._-]?br\b", re.I),
)

_DUAL_PATTERNS = (
    re.compile(r"\bdual[\s._-]?audio\b", re.I),
    re.compile(r"\bmulti[\s._-]?audio\b", re.I),
    re.compile(r"(?:^|[\[\(\s._-])dual(?![\s._-]*sub)(?:$|[\]\)\s._-])", re.I),
    re.compile(r"(?:^|[\[\(\s._-])multi(?![\s._-]*sub)(?:$|[\]\)\s._-])", re.I),
)

_EN_PATTERNS = (
    re.compile(r"\b(?:english|eng|en)[\s._-]?dub(?:bed)?\b", re.I),
    re.compile(r"\b(?:english|eng)[\s._-]?audio\b", re.I),
    re.compile(r"(?:^|[\[\(\s._-])dub(?:bed)?(?:$|[\]\)\s._-])", re.I),
    re.compile(r"(?:^|[\[\(\s._+/,|-])eng(?:$|[\]\)\s._+/,|-])", re.I),
)

_JA_PATTERNS = (
    re.compile(r"(?:^|[\[\(\s._+/,|-])(?:jpn|japanese|jap)(?:$|[\]\)\s._+/,|-])", re.I),
)

_SEARCH_TERMS: dict[str, tuple[str, ...]] = {
    "dual": ("Dual Audio", "Multi Audio"),
    "en": ("Dual Audio", "Dub"),
    "pt-br": ("Dublado", "PT-BR"),
}


def normalize_preference(value: str | None) -> str:
    """Normaliza ``audio_preference`` para ``any | ja | dual | en | pt-br``."""
    raw = str(value or "").strip().lower().replace("_", "-")
    if raw in AUDIO_PREFERENCES:
        return raw
    if raw in ("ptbr", "pt", "dublado", "portuguese"):
        return "pt-br"
    if raw in ("jp", "jpn", "japanese", "jap"):
        return "ja"
    if raw in ("eng", "english", "dub", "en-dub"):
        return "en"
    if raw in ("multi", "dual-audio", "multi-audio"):
        return "dual"
    return "any"


def classify_audio(title: str) -> dict[str, object]:
    """Extrai ``audio_tags`` e ``audio_badge`` de um título de release ou stream."""
    cleaned = str(title or "")
    for pat in _SUB_ONLY_PATTERNS:
        cleaned = pat.sub(" ", cleaned)

    found: set[str] = set()
    if any(p.search(cleaned) for p in _PT_BR_PATTERNS):
        found.add("pt-br")
    if any(p.search(cleaned) for p in _DUAL_PATTERNS):
        found.add("dual")

    en_text = cleaned
    for pat in _PT_DUB_MASK:
        en_text = pat.sub(" ", en_text)
    if any(p.search(en_text) for p in _EN_PATTERNS):
        found.add("en")

    explicit_ja = any(p.search(cleaned) for p in _JA_PATTERNS)
    if explicit_ja:
        found.add("ja")
        if "en" in found or "pt-br" in found:
            found.add("dual")

    if "dual" in found or not (found & {"pt-br", "en"}):
        found.add("ja")

    tags = [t for t in ("dual", "pt-br", "en", "ja") if t in found]
    if "pt-br" in found:
        badge = AUDIO_BADGES["pt-br"]
    elif "dual" in found:
        badge = AUDIO_BADGES["dual"]
    elif "en" in found:
        badge = AUDIO_BADGES["en"]
    else:
        badge = AUDIO_BADGES["ja"]
    return {"audio_tags": tags, "audio_badge": badge}


def matches_preference(audio_tags: list[str] | tuple[str, ...] | set[str], pref: str | None) -> bool:
    p = normalize_preference(pref)
    tags = set(audio_tags or ())
    if p == "any":
        return True
    if p == "ja":
        return "ja" in tags or "dual" in tags
    if p == "dual":
        return "dual" in tags
    if p == "en":
        return "en" in tags or "dual" in tags
    if p == "pt-br":
        return "pt-br" in tags
    return True


def audio_bonus(audio_tags: list[str] | tuple[str, ...] | set[str], pref: str | None) -> int:
    """Bônus de ranqueamento (sempre ``0`` quando ``pref == 'any'`` para preservar a ordem atual)."""
    p = normalize_preference(pref)
    if p == "any":
        return 0
    tags = set(audio_tags or ())
    if p == "ja":
        if "ja" in tags and not (tags & {"en", "pt-br", "dual"}):
            return 2
        return 1 if "dual" in tags else 0
    if p == "dual":
        return 2 if "dual" in tags else 0
    if p == "en":
        if "en" in tags and "dual" in tags:
            return 3
        if "en" in tags:
            return 2
        return 1 if "dual" in tags else 0
    if p == "pt-br":
        if "pt-br" in tags and "dual" in tags:
            return 3
        return 2 if "pt-br" in tags else 0
    return 0


def audio_queries(
    media: dict,
    episode: int | None,
    pref: str | None,
    tried: list[str] | None = None,
) -> list[str]:
    """Consultas ampliadas com termos de áudio quando a busca padrão não trouxe o idioma desejado."""
    from .providers import matcher

    p = normalize_preference(pref)
    terms = _SEARCH_TERMS.get(p)
    if not terms:
        return []
    titles = matcher.canonical_titles(media)[:2]
    if not titles:
        return []
    done = {q.casefold() for q in (tried or ())}
    out: list[str] = []
    for term in terms:
        candidates = (
            [f"{titles[0]} {episode:02d} {term}", f"{titles[0]} {term}"]
            if episode is not None
            else [f"{titles[0]} {term}"]
        )
        if len(titles) > 1 and episode is not None:
            candidates.insert(1, f"{titles[1]} {episode:02d} {term}")
        for q in candidates:
            key = q.casefold()
            if key not in done:
                done.add(key)
                out.append(q)
                if len(out) >= 4:
                    return out
    return out
