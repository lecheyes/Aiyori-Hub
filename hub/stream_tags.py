"""Idioma de áudio/legenda a partir do texto livre dos addons (Torrentio, Brazuca etc.) e limpeza de emojis."""
from __future__ import annotations

import re

FLAGS = {"BR": "pt", "PT": "pt", "US": "en", "GB": "en", "JP": "ja", "ES": "es", "MX": "es"}
_FLAG = re.compile("([\U0001F1E6-\U0001F1FF])([\U0001F1E6-\U0001F1FF])")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍⃣]")

_SEP = r"[ ._\-/]{0,3}"
_B, _E = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])"


def _rx(body: str, flags: int = re.I) -> re.Pattern:
    return re.compile(f"{_B}(?:{body}){_E}", flags)


# frases de legenda são lidas primeiro e removidas, para "PT-BR SUB" não contar como áudio
_SUBS = [
    (_rx(f"multi{_SEP}subs?(?:titles?)?|m-?subs?"), ("multi",)),
    (_rx(f"(?:pt{_SEP}br|ptbr|pt|por|portuguese){_SEP}subs?(?:titles?)?|subs?{_SEP}(?:pt{_SEP}br|ptbr)|legendad[oa]s?|legendas?"),
     ("pt", "subbed")),
    (_rx(f"(?:eng|en|english){_SEP}subs?(?:titles?)?|e-?subs?"), ("en", "subbed")),
    (_rx(f"subbed|subs?|subtitles?|hardsubs?|hard{_SEP}coded|hc"), ("subbed",)),
]
_AUDIO = [
    ("pt", _rx(f"dublad[oa]|nacional|pt{_SEP}br|ptbr|portuguese|portugu[eê]s")),
    ("pt", _rx(f"PT|BR(?!{_SEP}(?:rip|disk|disc))", 0)),
    ("en", _rx("eng|english|ingl[eê]s")),
    ("en", _rx("EN", 0)),
    ("ja", _rx("jpn|japanese|jap|japon[eê]s")),
    ("ja", _rx("JP", 0)),
    ("es", _rx("esp|spa|spanish|espa[nñ]ol|castellano|latino")),
    ("es", _rx("ES", 0)),
    ("dual", _rx(f"dual(?:{_SEP}audio)?")),
    ("multi", _rx(f"multi(?:{_SEP}audio)?")),
]


def _country(m: re.Match) -> str:
    return "".join(chr(ord(c) - 0x1F1E6 + ord("A")) for c in m.groups())


def classify(stream: dict) -> dict:
    """{audio: [...], subs: [...], quality} — listas vazias quando o addon não informa."""
    text = "\n".join(str(stream.get(k) or "") for k in ("name", "title", "filename"))
    audio: set[str] = set()
    subs: set[str] = set()
    for line in text.split("\n"):
        # Torrentio: as bandeiras valem para o áudio, salvo na linha de "Multi Subs"
        target = subs if _SUBS[0][0].search(line) else audio
        target.update(FLAGS[c] for c in map(_country, _FLAG.finditer(line)) if c in FLAGS)
    rest = _FLAG.sub(" ", text)
    for rx, tags in _SUBS:
        rest, n = rx.subn(" | ", rest)
        if n:
            subs.update(tags)
    audio.update(tag for tag, rx in _AUDIO if rx.search(rest))
    if "dual" in audio or len(audio - {"multi"}) > 1:
        audio.add("multi")
    quality = re.search(r"2160p|1080p|720p|480p|\b4k\b", text, re.I)
    q = quality.group(0).lower() if quality else ""
    return {"audio": sorted(audio), "subs": sorted(subs), "quality": "2160p" if q == "4k" else q}


def clean(text: str) -> str:
    """Sem emojis na UI: bandeiras viram a sigla do país e os ícones do Torrentio viram texto."""
    out = _FLAG.sub(_country, str(text or ""))
    out = out.replace("\U0001F464", "Seeds").replace("\U0001F4BE", "·").replace("⚙", "·")
    out = _EMOJI.sub("", out)
    return "\n".join(re.sub(r"[ \t]{2,}", " ", line).strip() for line in out.split("\n"))
