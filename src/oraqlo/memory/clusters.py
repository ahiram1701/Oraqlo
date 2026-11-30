"""Cuánta evidencia hay de verdad: preguntas casi iguales no son casos independientes.

Diez «¿Bitcoin por encima de X el día Y?» aciertan o fallan juntas. Para decir si Oraqlo
va mejor o peor que el mercado se agrupan por plantilla (la pregunta sin cifras ni fechas)
y el margen se calcula remuestreando grupos enteros, no preguntas sueltas.
"""

from __future__ import annotations

import random
import re
import unicodedata
from collections import defaultdict

_TAG = re.compile(r"^\[[^\]]*\]\s*")
_MONTHS = re.compile(
    r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december"
    r"|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec"
    r"|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)\b"
)
_NUMBER = re.compile(r"[$€£]?\d[\d.,:/%]*(?:st|nd|rd|th|k|m|bn)?\b%?")
_JUNK = re.compile(r"[^a-z#]+")
RESAMPLES = 1000


def template_key(question: str) -> str:
    """La pregunta sin etiqueta, cifras ni fechas («will bitcoin be above # on #»)."""
    text = unicodedata.normalize("NFKD", _TAG.sub("", question.strip()).casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = _NUMBER.sub(" # ", _MONTHS.sub(" # ", text))
    return re.sub(r"(?:# ?)+", "# ", _JUNK.sub(" ", text)).strip()


def mean_interval(
    values: list[float], keys: list[str], resamples: int = RESAMPLES, seed: int = 7
) -> tuple[float, float] | None:
    """Intervalo del 95% de la media, remuestreando grupos (siempre el mismo resultado
    para los mismos datos). None con menos de dos grupos: no hay con qué estimarlo."""
    groups: dict[str, list[float]] = defaultdict(list)
    for value, key in zip(values, keys, strict=True):
        groups[key].append(value)
    sums = [(sum(g), len(g)) for g in groups.values()]
    if len(sums) < 2:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(resamples):
        pick = rng.choices(sums, k=len(sums))
        means.append(sum(s for s, _n in pick) / sum(n for _s, n in pick))
    means.sort()
    return means[int(0.025 * resamples)], means[min(resamples - 1, int(0.975 * resamples))]
