"""Memoria + calibración: el bucle de aprendizaje del oráculo.

Registra cada predicción; cuando llega el resultado real la puntúa (Brier /
log-loss) por fuente, y esos históricos alimentan los pesos del ensamble y la
recalibración. Sin cerrar predicciones con resultados, el sistema no aprende.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from oraqlo.events import predicted_late
from oraqlo.forecaster.base import Forecast


def brier_score(predicted_p: float, outcome: bool) -> float:
    """Brier score de un evento binario: (p − o)². 0 = perfecto; 0.25 = azar con p=0.5."""
    if not 0.0 <= predicted_p <= 1.0:
        raise ValueError(f"Probabilidad fuera de [0,1]: {predicted_p}")
    return (predicted_p - (1.0 if outcome else 0.0)) ** 2


def log_loss(predicted_p: float, outcome: bool, eps: float = 1e-12) -> float:
    """Log-loss (entropía cruzada) de un evento binario. Penaliza fuerte la sobreconfianza."""
    if not 0.0 <= predicted_p <= 1.0:
        raise ValueError(f"Probabilidad fuera de [0,1]: {predicted_p}")
    p = min(max(predicted_p, eps), 1.0 - eps)
    return -(math.log(p) if outcome else math.log(1.0 - p))


def multiclass_brier(outcomes: dict[str, float], actual: str) -> float:
    """Brier multiclase: Σ_k (p_k − 1[k=actual])².

    Si `actual` no está entre los outcomes predichos, cuenta como p=0 para el
    resultado real (la peor sorpresa posible: el oráculo ni lo contempló).
    Rango: 0 (perfecto) a 2 (certeza total en el outcome equivocado).
    """
    score = sum((p - (1.0 if label == actual else 0.0)) ** 2 for label, p in outcomes.items())
    if actual not in outcomes:
        score += 1.0  # (0 − 1)² por el outcome real no contemplado
    return score


def normalize_label(label: str) -> str:
    """Forma canónica para comparar etiquetas: sin mayúsculas ni espacios extra."""
    return " ".join(str(label).split()).casefold()


def canonical_outcome(outcomes: dict[str, float], actual: str) -> str:
    """Devuelve la etiqueta predicha que coincide con `actual` ignorando mayúsculas
    y espacios ("SÍ " ≡ "Sí"); si no hay coincidencia, `actual` tal cual.

    Sin esto, un resultado tecleado con otra capitalización contaba como "no
    contemplado" y sumaba +1.0 de Brier: un castigo por un error de formato.
    """
    if actual in outcomes:
        return actual
    target = normalize_label(actual)
    for label in outcomes:
        if normalize_label(label) == target:
            return label
    return actual.strip()


@dataclass
class ResolvedForecast:
    """Predicción cerrada: lo que se predijo + lo que realmente pasó."""

    forecast: Forecast
    actual_outcome: str
    brier: float
    resolved_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class CalibrationLedger:
    """Libro mayor de predicciones: abiertas hasta que llega el resultado real.

    - `record(forecast)` registra una predicción abierta (idempotente por id).
    - `resolve(forecast_id, actual_outcome)` la cierra con Brier multiclase.
    - `reliability(source)` es el Brier medio de una fuente — el peso que usa
      el comité de modelos para ponderar fuentes (menor = más fiable).
    """

    def __init__(self) -> None:
        self._open: dict[str, Forecast] = {}
        self._resolved: list[ResolvedForecast] = []
        # Sube con cada cambio: quien calcula algo caro sobre el ledger lo cachea por versión.
        self.version = 0

    def record(self, forecast: Forecast) -> None:
        forecast.distribution.validate()
        # Aquí y no en quien predice: por aquí pasan todas y ninguna vía puede olvidarlo.
        if predicted_late(forecast.question, forecast.source, forecast.created_at):
            forecast.post_hoc = True
        self._open[forecast.id] = forecast
        self.version += 1

    def resolve(self, forecast_id: str, actual_outcome: str) -> ResolvedForecast:
        """Cierra la predicción `forecast_id` con el resultado real observado."""
        forecast = self._open.pop(forecast_id, None)
        if forecast is None:
            raise KeyError(
                f"No hay predicción abierta con id '{forecast_id}' ({len(self._open)} abiertas)."
            )
        if not forecast.distribution.outcomes:
            raise ValueError(
                f"La predicción '{forecast_id}' es numérica (intervalo), no de escenarios; "
                f"la resolución de intervalos llegará con el QuantForecaster."
            )
        actual_outcome = canonical_outcome(forecast.distribution.outcomes, actual_outcome)
        resolved = ResolvedForecast(
            forecast=forecast,
            actual_outcome=actual_outcome,
            brier=multiclass_brier(forecast.distribution.outcomes, actual_outcome),
        )
        self._resolved.append(resolved)
        self.version += 1
        return resolved

    def discard(self, forecast_id: str) -> Forecast:
        """Elimina una predicción abierta SIN puntuarla (no afecta a la calibración).

        Distinto de resolve: descartar es "esta predicción ya no interesa";
        resolver es "esto fue lo que pasó".
        """
        forecast = self._open.pop(forecast_id, None)
        if forecast is None:
            raise KeyError(
                f"No hay predicción abierta con id '{forecast_id}' ({len(self._open)} abiertas)."
            )
        self.version += 1
        return forecast

    def delete_resolved(self, forecast_id: str) -> ResolvedForecast:
        """Elimina una predicción resuelta. OJO: borra historial de calibración —
        la fiabilidad de su fuente se recalcula sin ella."""
        for i, resolved in enumerate(self._resolved):
            if resolved.forecast.id == forecast_id:
                self.version += 1
                return self._resolved.pop(i)
        raise KeyError(f"No hay predicción resuelta con id '{forecast_id}'.")

    def reliability(self, source: str) -> float | None:
        """Brier medio histórico de `source` (None si no tiene predicciones cerradas)."""
        scores = [r.brier for r in self.scored_resolved if r.forecast.source == source]
        if not scores:
            return None
        return sum(scores) / len(scores)

    @property
    def open_forecasts(self) -> list[Forecast]:
        return list(self._open.values())

    @property
    def resolved_forecasts(self) -> list[ResolvedForecast]:
        return list(self._resolved)

    @property
    def scored_resolved(self) -> list[ResolvedForecast]:
        """Las resueltas que pueden puntuar: sin las que se predijeron después del evento.
        Lo que mida o aprenda parte de aquí, no de `resolved_forecasts`."""
        return [r for r in self._resolved if not r.forecast.post_hoc]

    def late_resolved(self) -> list[ResolvedForecast]:
        """Resueltas sin marcar que, según la regla de `post_hoc`, deberían estarlo."""
        return [
            r
            for r in self._resolved
            if not r.forecast.post_hoc
            and predicted_late(r.forecast.question, r.forecast.source, r.forecast.created_at)
        ]

    def mark_late(self) -> list[ResolvedForecast]:
        """Marca las de `late_resolved` y las devuelve. Repetirlo no cambia nada."""
        late = self.late_resolved()
        ids = {r.forecast.id for r in late}
        if ids:
            self._resolved = [
                replace(r, forecast=replace(r.forecast, post_hoc=True))
                if r.forecast.id in ids
                else r
                for r in self._resolved
            ]
            self.version += 1
        return late
