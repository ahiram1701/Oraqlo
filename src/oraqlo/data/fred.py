"""FRED (Reserva Federal de St. Louis): unas 800.000 series económicas, gratis con clave.

La clave se consigue en https://fred.stlouisfed.org/docs/api/api_key.html y se guarda
como FRED_API_KEY (en Ajustes o en el .env). Sin clave, la fuente no está disponible.
"""

from __future__ import annotations

import math
import os
import urllib.parse

from oraqlo.data.base import Fetch, Series, SeriesError, SeriesMeta, http_json, parse_date

FRED_KEY_ENV = "FRED_API_KEY"
FRED_HOST = "https://api.stlouisfed.org"
MAX_POINTS = 120  # las más recientes: lo viejo apenas dice nada de la tendencia actual
PREFIX = "fred:"


class FredSource:
    name = "fred"

    def __init__(self, api_key: str | None = None, fetch: Fetch = http_json) -> None:
        self._key = api_key
        self.fetch_json = fetch

    @property
    def api_key(self) -> str | None:
        return self._key if self._key is not None else os.environ.get(FRED_KEY_ENV) or None

    def is_available(self) -> bool:
        return bool(self.api_key)

    def _get(self, path: str, **params) -> dict:
        if not self.api_key:
            raise SeriesError("Falta la clave de FRED (FRED_API_KEY).")
        query = urllib.parse.urlencode({**params, "api_key": self.api_key, "file_type": "json"})
        data = self.fetch_json(f"{FRED_HOST}/fred/{path}?{query}")
        if not isinstance(data, dict):
            raise SeriesError("FRED devolvió algo que no es JSON de objeto.")
        return data

    def search(self, text: str, limit: int = 5) -> list[SeriesMeta]:
        data = self._get(
            "series/search", search_text=text, limit=limit, order_by="popularity", sort_order="desc"
        )
        out = []
        for s in data.get("seriess") or []:
            if not isinstance(s, dict) or not s.get("id"):
                continue
            out.append(
                SeriesMeta(
                    id=f"{PREFIX}{s['id']}",
                    title=str(s.get("title", "")),
                    units=str(s.get("units", "")),
                    frequency=str(s.get("frequency", "")),
                    last=str(s.get("observation_end", "")),
                )
            )
        return out

    def fetch(self, series_id: str) -> Series:
        raw = series_id.removeprefix(PREFIX)
        info = self._get("series", series_id=raw).get("seriess") or [{}]
        meta = info[0] if isinstance(info[0], dict) else {}
        data = self._get("series/observations", series_id=raw, sort_order="desc", limit=MAX_POINTS)
        points = []
        for obs in data.get("observations") or []:
            when = parse_date(str(obs.get("date", "")))
            try:
                value = float(obs.get("value"))  # «.» = sin dato
            except (TypeError, ValueError):
                continue
            if when is not None and math.isfinite(value):
                points.append((when, value))
        points.sort()
        return Series(
            SeriesMeta(
                id=f"{PREFIX}{raw}",
                title=str(meta.get("title", raw)),
                units=str(meta.get("units", "")),
                frequency=str(meta.get("frequency", "")),
                last=points[-1][0].isoformat() if points else "",
            ),
            points,
        )
