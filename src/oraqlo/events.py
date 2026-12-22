"""Cuándo ocurre el evento de una pregunta.

Una previsión hecha cuando el evento ya pudo haber terminado no mide nada: el resultado
puede estar en las noticias. Se guarda y se enseña, pero con `Forecast.post_hoc` (columna
propia en la base), que la deja fuera de la calibración.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, timezone

_MONTHS = {
    name: i + 1
    for i, names in enumerate(
        (
            "january jan enero ene",
            "february feb febrero",
            "march mar marzo",
            "april apr abril abr",
            "may mayo",
            "june jun junio",
            "july jul julio",
            "august aug agosto ago",
            "september sep sept septiembre setiembre",
            "october oct octubre",
            "november nov noviembre",
            "december dec diciembre dic",
        )
    )
    for name in names.split()
}
# Desfase fijo (sin base de zonas horarias: Windows no la trae). «ET» no dice si es horario
# de verano: se toma el de invierno, que como mucho da el evento por pasado 1 h tarde.
_ZONES = {
    "utc": 0, "gmt": 0, "z": 0,
    "et": -5, "est": -5, "edt": -4,
    "ct": -6, "cst": -6, "cdt": -5,
    "mt": -7, "mst": -7, "mdt": -6,
    "pt": -8, "pst": -8, "pdt": -7,
    "cet": 1, "cest": 2,
}  # fmt: skip
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_TIME = (
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<half>[ap]\.?\s?m\b\.?)?"
    rf"(?:\s*(?:h|hrs?|horas)\b)?(?:\s*\(?(?P<zone>{'|'.join(_ZONES)})\b)?"
)
_GAP = r"(?:\s*,)?\s+(?:(?:at|a\s+las?)\s+)?"
_PATTERNS = tuple(
    re.compile(date + _TIME, re.IGNORECASE)
    for date in (
        rf"\b(?P<month>{_MONTH})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<year>20\d\d){_GAP}",
        rf"\b(?P<day>\d{{1,2}})\s+(?:de\s+)?(?P<month>{_MONTH})\.?,?\s+(?:del?\s+)?(?P<year>20\d\d){_GAP}",
        rf"\b(?P<year>20\d\d)-(?P<month>\d{{2}})-(?P<day>\d{{2}})(?:T|{_GAP})",
    )
)
# «desde el 1 de enero…» es el principio de un periodo, no cuándo se decide.
_START = re.compile(r"\b(?:desde|since|after|despu[eé]s\s+del?|from)\s+(?:el\s+)?$", re.IGNORECASE)


def _moment(match: re.Match[str]) -> datetime | None:
    if match["minute"] is None and not match["half"]:
        return None  # un número suelto tras la fecha no es una hora
    hour, minute = int(match["hour"]), int(match["minute"] or 0)
    if match["half"]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match["half"][0].lower() == "p" else 0)
    raw = match["month"].lower()
    month = int(raw) if raw.isdigit() else _MONTHS[raw]
    try:
        when = datetime(int(match["year"]), month, int(match["day"]), hour, minute)
    except ValueError:
        return None
    if match["zone"]:
        return when.replace(tzinfo=timezone(timedelta(hours=_ZONES[match["zone"].lower()])))
    return when.astimezone()  # sin zona: la del PC del usuario


def event_time(question: str) -> datetime | None:
    """Fecha y hora del evento si la pregunta las dice las dos; si no, None. Con solo el
    día no basta: puede ser un plazo o un dato de contexto. Si hay varias, la última."""
    found = [
        when.astimezone(UTC)
        for pattern in _PATTERNS
        for match in pattern.finditer(question)
        if not _START.search(question[: match.start()]) and (when := _moment(match)) is not None
    ]
    return max(found, default=None)


def event_passed(question: str, now: datetime | None = None) -> bool:
    when = event_time(question)
    return when is not None and (now or datetime.now(UTC)) >= when


def is_price_reading(source: str) -> bool:
    """Lo que marcaba un mercado (`polymarket:mercado`, `llm:mercado:…`): es una lectura de
    precio, no una previsión de Oraqlo."""
    return source.endswith(":mercado") or source.startswith("llm:mercado:")


def predicted_late(question: str, source: str, created_at: datetime | None) -> bool:
    """La regla de `post_hoc`: se predijo cuando el evento ya pudo haber terminado. Solo mira
    la hora que dice la pregunta: el estado de un mercado se conoce hoy, no el de entonces."""
    if is_price_reading(source):
        return False
    if created_at is not None and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    return event_passed(question, created_at)
