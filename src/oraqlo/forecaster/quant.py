"""QuantForecaster: el oráculo cuantitativo para variables numéricas con historia.

Modelo: suavizado exponencial de Holt (nivel + tendencia), con α y β elegidos
por mínimo error cuadrático de un paso. El intervalo de predicción sale de la
dispersión de esos errores y se ensancha con √h (más horizonte, más
incertidumbre — invariante del oráculo honesto).

Dos modos:
- Sin umbral: Distribution con `point` + `interval` (al nivel pedido).
- Con umbral: Distribution binaria {"> u", "≤ u"} vía la normal predictiva.
  Es la forma *resoluble* en el ledger: cuando llegue el dato, se sabe cuál pasó.
"""

from __future__ import annotations

import itertools
import math
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from statistics import NormalDist, median

from oraqlo.forecaster.base import Distribution, Forecast, Forecaster
from oraqlo.world_model import WorldModel, WorldState

_GRID = [i / 10 for i in range(1, 10)]


def holt_fit(values: list[float]) -> tuple[float, float, float, float, float]:
    """Ajusta Holt por rejilla. Devuelve (nivel, tendencia, α, β, σ de errores a 1 paso)."""
    if len(values) < 3:
        raise ValueError("Se necesitan al menos 3 observaciones para ajustar una tendencia")
    best: tuple[float, float, float, float, float] | None = None
    best_sse = math.inf
    for alpha in _GRID:
        for beta in _GRID:
            level, trend = values[0], values[1] - values[0]
            sse = 0.0
            for y in values[1:]:
                pred = level + trend
                sse += (y - pred) ** 2
                new_level = alpha * y + (1 - alpha) * pred
                trend = beta * (new_level - level) + (1 - beta) * trend
                level = new_level
            if sse < best_sse:
                best_sse = sse
                sigma = math.sqrt(sse / max(len(values) - 2, 1))
                best = (level, trend, alpha, beta, sigma)
    assert best is not None
    return best


def series_from_history(
    model: WorldModel, entity_id: str, variable: str
) -> list[tuple[datetime, float]]:
    """Serie temporal (timestamp, valor numérico) de una variable a lo largo del historial."""
    out: list[tuple[datetime, float]] = []
    seen: set[datetime] = set()
    for state in model._history:  # el historial es la fuente de verdad versionada
        entity = state.entities.get(entity_id)
        var = entity.variables.get(variable) if entity else None
        if var is None or var.updated_at in seen:
            continue
        try:
            value = float(var.value)
        except (TypeError, ValueError):
            continue
        seen.add(var.updated_at)
        out.append((var.updated_at, value))
    return sorted(out)


class QuantForecaster(Forecaster):
    def __init__(
        self,
        world_model: WorldModel,
        entity_id: str,
        variable: str,
        threshold: float | None = None,
        level: float = 0.9,
        source: str = "quant:holt",
    ) -> None:
        self.world_model = world_model
        self.entity_id = entity_id
        self.variable = variable
        self.threshold = threshold
        self.level = level
        self.source = source

    def forecast(self, state: WorldState, question: str, horizon: timedelta) -> Forecast:
        series = series_from_history(self.world_model, self.entity_id, self.variable)
        if len(series) < 3:
            raise ValueError(
                f"{self.entity_id}.{self.variable}: {len(series)} observaciones numéricas; "
                f"se necesitan al menos 3."
            )
        times = [t for t, _ in series]
        values = [v for _, v in series]
        step = median((b - a).total_seconds() for a, b in itertools.pairwise(times))
        steps = max(1.0, horizon.total_seconds() / step) if step > 0 else 1.0

        level, trend, alpha, beta, sigma = holt_fit(values)
        point = level + trend * steps
        spread = max(sigma, 1e-9) * math.sqrt(steps)
        z = NormalDist().inv_cdf(0.5 + self.level / 2)
        assumptions = [
            f"Holt α={alpha:.1f} β={beta:.1f} sobre {len(values)} observaciones",
            f"La tendencia reciente ({trend:+.3g} por paso) continúa {steps:.1f} pasos",
            "Errores aproximadamente normales e independientes",
        ]

        if self.threshold is None:
            distribution = Distribution(
                point=point,
                interval=(point - z * spread, point + z * spread),
                interval_level=self.level,
            )
        else:
            p_above = 1.0 - NormalDist(point, spread).cdf(self.threshold)
            p_above = min(max(p_above, 0.001), 0.999)  # nunca certeza absoluta
            u = f"{self.threshold:g}"
            distribution = Distribution(outcomes={f"> {u}": p_above, f"≤ {u}": 1.0 - p_above})
        return Forecast(
            id=str(uuid.uuid4()),
            question=question,
            distribution=distribution,
            horizon=horizon,
            assumptions=assumptions,
            source=self.source,
            created_at=datetime.now(UTC),
        )


# ── proyección de una serie con fechas (la usa forecaster.series) ──────────

MAX_FIT_POINTS = 60  # las más recientes: Holt sigue la tendencia actual, no la de hace años
MAX_FIT_YEARS = 15  # y de los últimos 15 años: en una serie anual, 60 puntos son 60 años


@dataclass(frozen=True)
class Projection:
    """La cifra esperada en `target` y su desviación (normal predictiva)."""

    point: float
    sigma: float
    steps: float  # pasos de la serie desde la última observación
    n: int
    alpha: float
    beta: float
    known: bool = False  # la cifra de esa fecha ya está publicada

    def interval(self, level: float = 0.9) -> tuple[float, float]:
        z = NormalDist().inv_cdf(0.5 + level / 2)
        return self.point - z * self.sigma, self.point + z * self.sigma

    def prob_between(self, low: float | None, high: float | None) -> float:
        dist = NormalDist(self.point, max(self.sigma, 1e-12))
        hi = 1.0 if high is None else dist.cdf(high)
        lo = 0.0 if low is None else dist.cdf(low)
        return max(hi - lo, 0.0)


def project(points: list[tuple[date, float]], target: date) -> Projection:
    """Holt sobre las últimas observaciones, proyectado hasta `target`. Si la cifra de
    esa fecha ya existe, se devuelve casi sin incertidumbre (solo por revisiones)."""
    points = sorted(points)[-MAX_FIT_POINTS:]
    if points:
        last = points[-1][0]
        cutoff = last.replace(year=last.year - MAX_FIT_YEARS, day=1)
        points = [(d, v) for d, v in points if d >= cutoff]
    if len(points) < 3:
        raise ValueError("Se necesitan al menos 3 observaciones para proyectar")
    values = [v for _d, v in points]
    level, trend, alpha, beta, sigma = holt_fit(values)
    # Suelo: una serie que encaja perfecta con Holt no da certeza. Al menos una cuarta
    # parte de lo que se mueve de una observación a la siguiente.
    moves = [b - a for a, b in itertools.pairwise(values)]
    mean_move = sum(moves) / len(moves)
    move_sd = math.sqrt(sum((m - mean_move) ** 2 for m in moves) / len(moves))
    sigma = max(sigma, 0.25 * move_sd, 0.25 * abs(mean_move), 1e-6 * abs(level), 1e-9)
    known = [v for d, v in points if d == target]
    if known:
        return Projection(known[-1], sigma * 0.05, 0.0, len(points), alpha, beta, known=True)
    step = median((b - a).days for (a, _x), (b, _y) in itertools.pairwise(points)) or 1
    steps = max(1.0, (target - points[-1][0]).days / step)
    return Projection(
        level + trend * steps, sigma * math.sqrt(steps), steps, len(points), alpha, beta
    )
