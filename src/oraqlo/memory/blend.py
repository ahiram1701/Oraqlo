"""Cuánto pesa el mercado frente a los modelos: se aprende de los duelos de la Práctica.

La Práctica predice a ciegas, así que cada duelo resuelto dice qué habría acertado más:
Oraqlo, el mercado o una mezcla. De ahí sale la CUOTA del mercado (0-1) que se usa cuando,
al predecir de verdad, existe un mercado que pregunta lo mismo.

- Solo duelos limpios: sin preguntas ya sabidas ni previsiones que citan un mercado.
- Se elige en una rejilla y se acerca a `PRIOR_SHARE` con `PRIOR_N` casos ficticios,
  contando grupos de preguntas distintas: diez casi iguales no son diez casos.
- Las plataformas sin historial empiezan en `NEW_SHARE`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import cached_property

from oraqlo.blind import contaminated
from oraqlo.forecaster.aggregate import mix
from oraqlo.memory.calibration import CalibrationLedger, ResolvedForecast, multiclass_brier
from oraqlo.memory.clusters import template_key
from oraqlo.memory.correction import Correction, fit_correction
from oraqlo.memory.recalibration import (
    counts_for_score,
    decided_markets,
    market_id_of,
    market_source,
    raw_of,
)

SHARES = [round(0.3 + 0.05 * i, 2) for i in range(13)]  # 0,30 … 0,90
PRIOR_SHARE = 0.6
PRIOR_N = 30
NEW_SHARE = 0.5
MIN_HISTORY = 20  # duelos previos para probar la cuota aprendida (ver `temporal`)


@dataclass(frozen=True)
class Duel:
    oraqlo: dict[str, float]  # antes de recalibrar, como al mezclar de verdad
    market: dict[str, float]
    actual: str
    final: dict[str, float]  # lo que Oraqlo publicó
    created_at: datetime | None
    resolved_at: datetime
    template: str
    clean: bool

    @property
    def favorite(self) -> float:
        return max(self.market.values(), default=0.0)

    @cached_property
    def losses(self) -> list[float]:
        """Brier de la mezcla con cada cuota de la rejilla."""
        return [multiclass_brier(mix(self.oraqlo, self.market, s), self.actual) for s in SHARES]


def practice_duels(ledger: CalibrationLedger, platform: str = "polymarket") -> list[Duel]:
    """Los duelos resueltos que cuentan con una plataforma, del más antiguo al más reciente."""
    source = market_source(platform)
    resolved = ledger.resolved_forecasts
    decided = decided_markets([*ledger.open_forecasts, *(r.forecast for r in resolved)])
    markets = {
        market_id_of(r.forecast.question): r for r in resolved if r.forecast.source == source
    }
    out = []
    for r in resolved:
        mid = market_id_of(r.forecast.question)
        rival: ResolvedForecast | None = markets.get(mid) if mid else None
        if rival is None or not counts_for_score(r.forecast, decided):
            continue
        out.append(
            Duel(
                oraqlo=raw_of(r.forecast),
                market=dict(rival.forecast.distribution.outcomes),
                actual=r.actual_outcome,
                final=dict(r.forecast.distribution.outcomes),
                created_at=r.forecast.created_at,
                resolved_at=r.resolved_at,
                template=template_key(r.forecast.question),
                clean=not contaminated(r.forecast),
            )
        )
    out.sort(key=lambda d: d.created_at or d.resolved_at)
    return out


def learn_share(duels: list[Duel], prior: float = PRIOR_SHARE) -> float:
    """La cuota del mercado que enseñan estos duelos (los limpios)."""
    clean = [d for d in duels if d.clean]
    if not clean:
        return prior
    losses = [d.losses for d in clean]
    totals = {s: sum(row[i] for row in losses) for i, s in enumerate(SHARES)}
    best = min(SHARES, key=lambda s: (totals[s], abs(s - prior)))
    n = len({d.template for d in clean})
    return (best * n + prior * PRIOR_N) / (n + PRIOR_N)


def market_share(ledger: CalibrationLedger, platform: str) -> float:
    """La cuota de un mercado al predecir de verdad."""
    prior = PRIOR_SHARE if platform == "polymarket" else NEW_SHARE
    return learn_share(practice_duels(ledger, platform), prior)


def mix_correction(ledger: CalibrationLedger, platform: str, share: float) -> Correction:
    """La corrección de la mezcla con esa plataforma y esa cuota (ver memory.correction)."""
    return fit_correction([d for d in practice_duels(ledger, platform) if d.clean], share)


def temporal(duels: list[Duel]) -> list[tuple[Duel, dict[str, float]]]:
    """(duelo, mezcla) con la cuota que se conocía al predecir: solo los duelos ya
    resueltos entonces. Es la prueba más dura: nada del futuro."""
    out = []
    for d in duels:
        if d.created_at is None:
            continue
        past = [p for p in duels if p is not d and p.resolved_at < d.created_at]
        if len(past) < MIN_HISTORY:
            continue
        out.append((d, mix(d.oraqlo, d.market, learn_share(past))))
    return out
