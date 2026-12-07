"""Casamento genérico release ↔ obra ativa.

Nenhuma regra por anime: tudo parte dos metadados da obra aberta (romaji, english, native, synonyms,
seasonYear, relations). O título do release precisa ter a MESMA sequência de tokens de algum título da
obra (acentos, pontuação, algarismos romanos e "Season N"/"S2" normalizados); qualquer palavra a mais ou
a menos muda a identidade e rejeita o release. Temporada, ano e episódio/intervalo desempatam.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .. import scanner

ROMAN = {"ii": 2, "iii": 3, "iv": 4, "vi": 6, "vii": 7, "viii": 8, "ix": 9}
STOP = {"the", "tv"}
TV_FORMATS = {"TV", "TV_SHORT", "ONA"}
_ORD = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)$")
_SXX = re.compile(r"^s(\d{1,2})$")
_COMBINING = re.compile("[̀-ͯ]")
_SUBTITLE_SPLIT = re.compile(r"\s*(?::|\s-\s|\s~\s)\s*")
_BATCH = re.compile(r"\b(batch|complete|completa|season\s*pack|full\s*season)\b", re.I)
_RANGE = re.compile(r"(?<![\w.])(\d{1,4})(?:-|\s?~\s?)(\d{1,4})(?![\w])")   # "01-24" colado; " - 05" nunca é intervalo
_EXPLICIT_EP = re.compile(r"\bS\d{1,2}\s*E\d{1,4}\b|\b(?:ep|episode|episodio|episódio)\.?\s*\d|\s-\s\d{1,4}(?:v\d)?(?:\s|$)", re.I)


# ------------------------------------------------------------------ normalização
def tokens(text: str) -> list[str]:
    """Minúsculas, sem acentos latinos/pontuação; romanos II–IX viram dígitos (nunca no 1º token)."""
    t = _COMBINING.sub("", unicodedata.normalize("NFKD", text or "")).lower()
    t = re.sub(r"[^\w\s]|_", " ", t)
    out: list[str] = []
    for w in t.split():
        if w in STOP:
            continue
        if w in ROMAN and out:
            w = str(ROMAN[w])
        out.append(w)
    return out


def split_season(toks: list[str]) -> tuple[list[str], int | None]:
    """Remove marcadores de temporada (`season N`, `Nth season`, `S2`) e de parte (`part N`, `cour N`)."""
    out: list[str] = []
    season = None
    i = 0
    while i < len(toks):
        w, nxt = toks[i], (toks[i + 1] if i + 1 < len(toks) else "")
        if w == "season" and nxt.isdigit():
            season, i = int(nxt), i + 2
            continue
        m = _ORD.match(w)
        if m and nxt == "season":
            season, i = int(m[1]), i + 2
            continue
        if w in ("part", "cour") and nxt.isdigit():
            if int(nxt) >= 2:                  # "Part 2" é outra obra/cour: entra na identidade (Part 1 = sem marcador)
                out += [w, nxt]
            i += 2
            continue
        m = _SXX.match(w)
        if m and i > 0:
            season, i = int(m[1]), i + 1
            continue
        out.append(w)
        i += 1
    return out, season


def variants(toks: list[str], hint: int | None = None) -> list[tuple[tuple[str, ...], int | None]]:
    """(tokens-base, temporada). Número final 2–9 vale como título inteiro E como temporada ("Overlord 4")."""
    base, season = split_season(toks)
    season = season or hint
    out = [(tuple(base), season)]
    if season is None and len(base) > 1 and base[-1].isdigit() and 2 <= int(base[-1]) <= 9:
        out.append((tuple(base[:-1]), int(base[-1])))
    return [v for v in out if v[0]]


# ------------------------------------------------------------------ obra ativa
@dataclass
class WorkForm:
    variants: list
    main_only: bool = False      # só a parte antes de ":" / " - " (subtítulo omitido pelo fansub)


def _has_tv_prequel(media: dict) -> bool:
    rel = media.get("relations") or {}
    edges = rel.get("edges") if isinstance(rel, dict) else None
    for e in edges or []:
        node = e.get("node") or {}
        if e.get("relationType") == "PREQUEL" and node.get("format") in TV_FORMATS:
            return True
    return False


@dataclass
class Judgement:
    ok: bool
    score: float = 0.0
    title: str = ""
    episode: int | None = None
    season: int | None = None
    year: int | None = None
    is_batch: bool = False
    ep_start: int | None = None
    ep_end: int | None = None
    resolution: str | None = None
    group: str | None = None
    reason: str = ""


class ActiveWork:
    """Metadados canônicos da obra aberta + julgamento de nomes de release."""

    def __init__(self, media: dict):
        self.media = media or {}
        self.year = self.media.get("seasonYear")
        self.prequel = _has_tv_prequel(self.media)
        self.forms: list[WorkForm] = []
        seen: set = set()
        for raw in scanner.media_titles(self.media):
            for form in self._forms_for(raw):
                key = (tuple(form.variants), form.main_only)
                if key not in seen:
                    seen.add(key)
                    self.forms.append(form)

    @staticmethod
    def _forms_for(raw: str) -> list[WorkForm]:
        out = []
        full = variants(tokens(raw))
        if full:
            out.append(WorkForm(full))
        parts = _SUBTITLE_SPLIT.split(raw, maxsplit=1)
        if len(parts) == 2:
            main = variants(tokens(parts[0]))
            if main and len(main[0][0]) >= 3:          # prefixo curto (1–2 palavras) é ambíguo: nunca casa sozinho
                out.append(WorkForm(main, main_only=True))
        return out

    def _season_ok(self, rel_season: int | None, work_season: int | None, main_only: bool) -> bool:
        if work_season is not None:
            return rel_season == work_season or (work_season == 1 and rel_season is None)
        if main_only and self.prequel:                 # subtítulo omitido + há temporada anterior: identidade ambígua
            return False
        return rel_season in (None, 1)

    def _year_ok(self, rel_year: int | None, rel_season: int | None) -> bool:
        if not rel_year or not self.year:
            return True
        if self.prequel and rel_season is None:
            return rel_year == self.year               # título igual ao da temporada anterior: ano decide
        return abs(rel_year - int(self.year)) <= 1

    def judge(self, name: str) -> Judgement:
        scrub, rng = _strip_range(name)
        rel = scanner.parse_release(scrub)
        batch_word = bool(_BATCH.search(name))
        ep = rel.episode
        is_batch = ep is None or batch_word or rng is not None
        j = Judgement(ok=False, title=rel.title or name, season=rel.season, year=rel.year, is_batch=is_batch,
                      episode=None if is_batch else ep, ep_start=rng[0] if rng else None,
                      ep_end=rng[1] if rng else None, resolution=rel.resolution, group=rel.group)
        if not self.forms:                                  # obra sem títulos: não há como filtrar
            j.ok, j.score = True, 0.5
            return j
        cands = [(tokens(rel.title), rel.season, False)]
        if ep is not None and not _EXPLICIT_EP.search(scrub) and not _zero_padded(scrub, ep):
            cands.append((tokens(rel.title) + [str(ep)], rel.season, True))    # o número era parte do título
        best = 0.0
        for toks, rseason, number_in_title in cands:
            for rt, rs in variants(toks, rseason):
                for wf in self.forms:
                    for wt, ws in wf.variants:
                        if rt == wt and self._season_ok(rs, ws, wf.main_only) and self._year_ok(rel.year, rs):
                            score = 0.9 if wf.main_only else 1.0
                            if score > best:
                                best = score
                                j.season = rs if rs is not None else rel.season
                                if number_in_title:
                                    j.is_batch, j.episode = True, None
        if best:
            j.ok, j.score = True, best
        else:
            j.reason = "título/temporada diferentes"
        return j

    @staticmethod
    def wants(j: Judgement, episode: int | None) -> bool:
        """Release serve ao episódio pedido? Episódio exato, ou pack cujo intervalo (se houver) o contém."""
        if episode is None:
            return True
        if not j.is_batch:
            return j.episode == episode
        if j.ep_start is not None and j.ep_end is not None:
            return j.ep_start <= episode <= j.ep_end
        return True


def _zero_padded(text: str, ep: int) -> bool:
    return bool(re.search(rf"(?<!\d)0+{ep}(?!\d)", text)) if ep < 100 else False


def _strip_range(name: str) -> tuple[str, tuple[int, int] | None]:
    """Acha `01-24`/`1~12` (nunca ano nem codec) e o remove do nome antes do parse."""
    for m in _RANGE.finditer(name):
        a, b = int(m[1]), int(m[2])
        if b > a and a < 1900 and b < 3000 and not (1900 <= b <= 2049 and len(m[2]) == 4):
            return name[:m.start()] + " " + name[m.end():], (a, b)
    return name, None


# ------------------------------------------------------------------ consultas
def clean_query(text: str) -> str:
    """Sem pontuação que atrapalha o busca dos indexadores (`:`, `!`, `?`, aspas), preservando letras/dígitos."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s-]", " ", text or "")).strip()


def _latin(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(c < "ɐ" for c in letters) / len(letters) > 0.8


def canonical_titles(media: dict) -> list[str]:
    """romaji, english e sinônimos latinos, sem repetir (comparados pelos tokens)."""
    t = media.get("title") or {}
    out: list[str] = []
    seen: set = set()
    for name in [t.get("romaji"), t.get("english"), *(media.get("synonyms") or [])]:
        if not name or not _latin(name):
            continue
        key = tuple(tokens(name))
        if key and key not in seen:
            seen.add(key)
            out.append(clean_query(name))
    return out


def primary_queries(media: dict, episode: int | None) -> list[str]:
    titles = canonical_titles(media)[:2]               # romaji + english
    return [f"{x} {episode:02d}" for x in titles] if episode is not None else titles


def fallback_queries(media: dict, episode: int | None, tried: list[str]) -> list[str]:
    """Só usada quando a busca principal não achou nada válido: pack da temporada e sinônimos."""
    titles = canonical_titles(media)
    out: list[str] = []
    if titles:
        out.append(titles[0])                           # pack/batch
    for syn in titles[2:4]:
        out.append(f"{syn} {episode:02d}" if episode is not None else syn)
    done = {q.casefold() for q in tried}
    res: list[str] = []
    for q in out:
        if q.casefold() not in done and q.casefold() not in {r.casefold() for r in res}:
            res.append(q)
    return res
