"""La interfaz común de las fuentes de series y sus tipos."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

from oraqlo.net import get_json

Fetch = Callable[[str], object]


class SeriesError(RuntimeError):
    """La fuente no respondió o la serie no existe."""


@dataclass(frozen=True)
class SeriesMeta:
    id: str  # «fred:UNRATE», «worldbank:MEX/NY.GDP.MKTP.KD.ZG»
    title: str
    units: str = ""
    frequency: str = ""  # «Monthly», «Annual»…
    last: str = ""  # fecha de la última observación, si la fuente la da

    @property
    def source(self) -> str:
        return self.id.split(":", 1)[0]

    def describe(self) -> str:
        bits = [
            b for b in (self.units, self.frequency, f"hasta {self.last}" if self.last else "") if b
        ]
        return f"{self.id}: {self.title}" + (f" ({'; '.join(bits)})" if bits else "")


@dataclass
class Series:
    meta: SeriesMeta
    points: list[tuple[date, float]] = field(default_factory=list)  # en orden de fecha

    def tail(self, n: int = 6) -> str:
        return ", ".join(f"{d.isoformat()}: {v:g}" for d, v in self.points[-n:])


class SeriesSource(Protocol):
    name: str

    def is_available(self) -> bool: ...

    def search(self, text: str, limit: int = 5) -> list[SeriesMeta]: ...

    def fetch(self, series_id: str) -> Series: ...


def http_json(url: str) -> object:
    """GET de JSON con los reintentos de siempre, traduciendo los fallos a SeriesError."""
    host = urllib.parse.urlparse(url).hostname
    try:
        return get_json(url, {"User-Agent": "oraqlo"}, timeout_s=20.0)
    except urllib.error.HTTPError as e:
        raise SeriesError(f"HTTP {e.code} en {host}") from e
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
        raise SeriesError(f"No se pudo consultar {host}: {e}") from e


def parse_date(text: str) -> date | None:
    """«2026-11-01», «2026-11» o «2026» (el primer día del periodo)."""
    text = (text or "").strip()
    try:
        if len(text) == 4:
            return date(int(text), 1, 1)
        if len(text) == 7:
            return date(int(text[:4]), int(text[5:7]), 1)
        return date.fromisoformat(text[:10])
    except ValueError:
        return None
