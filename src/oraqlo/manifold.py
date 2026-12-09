"""Manifold como segundo banco de preguntas de la Práctica (solo lectura, sin cuenta).

Polymarket da sobre todo preguntas de sí/no a pocos días. Manifold trae otros temas, plazos
más largos y preguntas de varias opciones. Es dinero de mentira: su precio es peor rival,
así que su marcador va aparte del de Polymarket.

Esquema comprobado contra la API real: una binaria resuelta lleva `resolution` YES/NO (o
MKT/CANCEL: anulada); una de varias opciones que suman 1, el id de la respuesta ganadora.
"""

from __future__ import annotations

import logging
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime

from oraqlo.blind import MENTION
from oraqlo.forecaster.markets import MANIFOLD_HOST, MIN_MANIFOLD_BETTORS, MarketError, _get_json
from oraqlo.polymarket import DECIDED_PRICE, Market

log = logging.getLogger(__name__)

PREFIX = "manifold:"
MAX_OPTIONS = 8
MAX_DETAILS = 40  # detalles que se piden como mucho por tipo al buscar preguntas
MAX_CHECKS = 60  # no hay consulta por lotes: como mucho estos por pasada


def _parse(data: dict) -> Market | None:
    """El mercado completo, o None si no sirve para practicar."""
    kind = data.get("outcomeType")
    resolution = str(data.get("resolution") or "")
    winner: str | None = None
    if kind == "BINARY":
        p = data.get("probability")
        if not isinstance(p, int | float):
            return None
        outcomes = {"Yes": float(p), "No": 1.0 - float(p)}
        winner = {"YES": "Yes", "NO": "No"}.get(resolution)
    elif kind == "MULTIPLE_CHOICE" and data.get("shouldAnswersSumToOne"):
        answers = [a for a in data.get("answers") or [] if isinstance(a, dict)]
        labels = [" ".join(str(a.get("text") or "").split()) for a in answers]
        if len({x.casefold() for x in labels}) != len(labels) or not all(labels):
            return None  # opciones repetidas o vacías: no se sabría cuál ganó
        outcomes = {
            label: float(a.get("probability") or 0.0)
            for label, a in zip(labels, answers, strict=True)
        }
        winner = next(
            (x for x, a in zip(labels, answers, strict=True) if str(a.get("id")) == resolution),
            None,
        )
    else:
        return None
    close = data.get("closeTime")
    try:
        end = datetime.fromtimestamp(close / 1000, UTC) if close else None
        volume = float(data.get("volume24Hours") or 0.0)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    resolved = bool(data.get("isResolved"))
    return Market(
        id=f"{PREFIX}{data.get('id')}",
        question=str(data.get("question") or "").strip(),
        outcomes=outcomes,
        end_date=end,
        closed=resolved or (end is not None and end <= datetime.now(UTC)),
        resolved=resolved,
        winner=winner if resolved else None,
        volume_24h=volume,
        raw={"slug": data.get("slug"), "description": str(data.get("textDescription") or "")},
    )


def _usable(data: dict, market: Market | None, now: datetime, max_days: int) -> bool:
    if market is None or market.closed or market.end_date is None:
        return False
    if not 1 <= (market.end_date - now).total_seconds() / 86400 <= max_days:
        return False
    if int(data.get("uniqueBettorCount") or 0) < MIN_MANIFOLD_BETTORS:
        return False
    if not 2 <= len(market.outcomes) <= MAX_OPTIONS:
        return False
    if len(market.outcomes) > 2 or data.get("outcomeType") == "MULTIPLE_CHOICE":
        # Si se pueden añadir opciones, podría ganar una que Oraqlo no vio.
        if data.get("addAnswersMode") not in (None, "DISABLED"):
            return False
        if abs(sum(market.outcomes.values()) - 1.0) > 0.05:
            return False
    # Las preguntas sobre los propios mercados no se parecen a nada que se le pregunte.
    return max(market.outcomes.values()) < DECIDED_PRICE and not MENTION.search(market.question)


class ManifoldPractice:
    name = "manifold"

    def __init__(self, host: str = MANIFOLD_HOST, fetch: Callable = _get_json) -> None:
        self.host = host.rstrip("/")
        self.fetch = fetch

    def _search(self, contract_type: str, limit: int) -> list[dict]:
        params = {
            "term": "",
            "filter": "open",
            "sort": "24-hour-vol",
            "contractType": contract_type,
            "limit": limit,
        }
        data = self.fetch(f"{self.host}/v0/search-markets?{urllib.parse.urlencode(params)}")
        return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []

    def _full(self, raw_id: str) -> dict:
        data = self.fetch(f"{self.host}/v0/market/{urllib.parse.quote(raw_id, safe='')}")
        return data if isinstance(data, dict) else {}

    def list_open(
        self,
        exclude: set[str] | frozenset[str] = frozenset(),
        max_days: int = 183,
        binaries: int = 6,
        multiples: int = 4,
    ) -> list[Market]:
        """Mercados abiertos con gente detrás, de los más movidos (varias opciones y sí/no)."""
        now = datetime.now(UTC)
        out: list[Market] = []
        for kind, want in (("DEPENDENT_MULTIPLE_CHOICE", multiples), ("BINARY", binaries)):
            usable = asked = 0
            for lite in self._search(kind, 100):
                if usable >= want or asked >= MAX_DETAILS:
                    break
                raw_id = str(lite.get("id") or "")
                if not raw_id or PREFIX + raw_id in exclude:
                    continue
                if int(lite.get("uniqueBettorCount") or 0) < MIN_MANIFOLD_BETTORS:
                    continue
                close = lite.get("closeTime")
                days = (close / 1000 - now.timestamp()) / 86400 if close else 0
                if not 1 <= days <= max_days:
                    continue
                if kind == "BINARY" and not _usable(lite, _parse(lite), now, max_days):
                    continue  # sin pedir el detalle (las reglas) de los que no valen
                asked += 1
                data = self._full(raw_id)
                market = _parse(data)
                if market is not None and _usable(data, market, now, max_days):
                    out.append(market)
                    usable += 1
        return out

    def get_markets(self, market_ids: list[str]) -> dict[str, Market]:
        """Uno a uno (no hay consulta por lotes); el que falla se salta."""
        found: dict[str, Market] = {}
        for mid in market_ids[:MAX_CHECKS]:
            try:
                market = _parse(self._full(mid.removeprefix(PREFIX)))
            except MarketError as e:
                log.debug("Mercado ilegible, se salta: %s", e)
                continue
            if market is not None:
                found[mid] = market
        return found
