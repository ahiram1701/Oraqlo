"""Banco Mundial: indicadores por país (PIB, inflación, población…), sin clave.

Su API no busca por texto, así que la serie la propone el modelo por su código
(«MEX/FP.CPI.TOTL.ZG» = inflación de México) y aquí se comprueba que existe y tiene
datos. Son series anuales: sirven para preguntas a años vista, no a semanas.
"""

from __future__ import annotations

import math
import re
import urllib.parse

from oraqlo.data.base import Fetch, Series, SeriesError, SeriesMeta, http_json, parse_date

WB_HOST = "https://api.worldbank.org/v2"
PREFIX = "worldbank:"
_COUNTRY = re.compile(r"^[A-Za-z0-9]{2,3}$")
_INDICATOR = re.compile(r"^[A-Za-z0-9_.]{3,40}$")


def series_id(country: str, indicator: str) -> str | None:
    """El id de la serie, o None si el país o el indicador no tienen forma de código."""
    country, indicator = country.strip().upper(), indicator.strip().upper()
    if not _COUNTRY.match(country) or not _INDICATOR.match(indicator):
        return None
    return f"{PREFIX}{country}/{indicator}"


class WorldBankSource:
    name = "worldbank"

    def __init__(self, fetch: Fetch = http_json) -> None:
        self.fetch_json = fetch

    def is_available(self) -> bool:
        return True

    def search(self, text: str, limit: int = 5) -> list[SeriesMeta]:
        return []  # no hay búsqueda por texto: ver `lookup`

    def lookup(self, country: str, indicator: str) -> SeriesMeta | None:
        """La serie si existe (con su nombre), o None."""
        sid = series_id(country, indicator)
        if sid is None:
            return None
        try:
            series = self.fetch(sid)
        except SeriesError:
            return None
        return series.meta if series.points else None

    def fetch(self, series_id: str) -> Series:
        raw = series_id.removeprefix(PREFIX)
        if "/" not in raw:
            raise SeriesError(f"Serie del Banco Mundial sin país: {series_id}")
        country, indicator = raw.split("/", 1)
        quoted = "/".join(urllib.parse.quote(p, safe="") for p in (country, indicator))
        country_path, indicator_path = quoted.split("/", 1)
        data = self.fetch_json(
            f"{WB_HOST}/country/{country_path}/indicator/{indicator_path}?format=json&per_page=80"
        )
        if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
            raise SeriesError(f"El Banco Mundial no tiene la serie {raw}.")
        rows = [r for r in data[1] if isinstance(r, dict)]
        points = []
        for row in rows:
            when = parse_date(str(row.get("date", "")))
            value = row.get("value")
            if when is None or value is None:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(number):
                points.append((when, number))
        points.sort()
        first = rows[0] if rows else {}
        name = (first.get("indicator") or {}).get("value", indicator)
        place = (first.get("country") or {}).get("value", country)
        return Series(
            SeriesMeta(
                id=f"{PREFIX}{country.upper()}/{indicator.upper()}",
                title=f"{name} — {place}",
                frequency="Annual",
                last=points[-1][0].isoformat()[:4] if points else "",
            ),
            points,
        )
