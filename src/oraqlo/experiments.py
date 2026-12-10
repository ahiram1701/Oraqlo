"""Experimentos emparejados: ¿predice mejor una variante que lo de siempre?

Con unas pocas centenas de preguntas, comparar dos versiones de Oraqlo en preguntas
DISTINTAS no dice nada: la diferencia se la come la suerte de qué preguntas tocaron.
Aquí cada pregunta de la Práctica se predice con lo de siempre (la base) y, además,
con cada variante activa, con la misma investigación y las mismas respuestas del
comité cuando la variante no las cambia. La diferencia de Brier se mide pregunta a
pregunta y su margen se calcula remuestreando plantillas (ver memory.clusters).

La predicción de cada variante se registra como una voz más del comité,
`<id>::exp:<nombre>` con fuente `llm:exp:<nombre>:miembro`: se resuelve sola con la
pregunta, pero NO cuenta en el boletín, ni en los pesos del comité, ni en la
recalibración ni en la mezcla con el mercado. Solo aparece aquí.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:  # importarlos aquí crearía un ciclo memory → forecaster → memory
    from oraqlo.memory.calibration import CalibrationLedger, ResolvedForecast

EXPERIMENT_PREFIX = "exp:"
MEMBER_SEP = "::"  # el mismo que forecaster.ensemble (sin importarlo: evita un ciclo)
TIE = 0.005  # diferencias de Brier menores son un empate (como en los duelos)


def experiment_voice(name: str) -> str:
    return f"{EXPERIMENT_PREFIX}{name}"


def is_experiment_voice(voice: str) -> bool:
    return voice.startswith(EXPERIMENT_PREFIX)


def is_experiment(source: str) -> bool:
    """La fuente es la de una variante en prueba (`llm:exp:<nombre>:miembro`)."""
    from oraqlo.memory.recalibration import model_of

    model = model_of(source)
    return model is not None and is_experiment_voice(model)


@dataclass
class Trial:
    """Todo lo que una variante necesita para predecir la misma pregunta que la base."""

    question: str
    labels: list[str]
    horizon: timedelta
    system: str  # el prompt de sistema de la base
    user: str  # el mensaje de la base (sin el enfoque de cada miembro)
    context: str | None  # lo investigado, si lo hubo
    # (modelo, distribución, JSON completo) de cada respuesta del comité.
    answers: list[tuple[str, dict[str, float], dict]]
    weights: dict[str, float] | None
    baseline: dict[str, float]  # lo que dijo la base, ya combinado (sin recalibrar)
    progress: Callable[[str], None] = lambda msg: None
    # El enfoque de cada respuesta (mismo orden que `answers`), y cómo volver a preguntar
    # a ese miembro con más contexto: `ask_again(i, extra) -> distribución`.
    lenses: list[str] = field(default_factory=list)
    ask_again: Callable[[int, str], dict[str, float]] | None = None


@dataclass
class Variant:
    """Lo que dijo una variante: su previsión combinada (cruda, como la base antes de
    recalibrar) y, si las hay, voces nuevas que también se registran para que aprendan
    su peso (p. ej. la del supervisor)."""

    outcomes: dict[str, float]
    voices: dict[str, dict[str, float]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


class Experiment(Protocol):
    name: str

    def run(self, trial: Trial) -> Variant | None:
        """La previsión de la variante, o None si no aplica a esta pregunta (entonces
        coincide con la base y no se registra: no aportaría nada a la comparación)."""
        ...


# ── el informe ─────────────────────────────────────────────────────────────


def _pairs(ledger: CalibrationLedger) -> dict[str, list[tuple[ResolvedForecast, ResolvedForecast]]]:
    """{nombre: [(base, variante)]} de las preguntas resueltas que cuentan."""
    from oraqlo.memory.recalibration import counts_for_score, decided_markets

    resolved = ledger.resolved_forecasts
    decided = decided_markets([*ledger.open_forecasts, *(r.forecast for r in resolved)])
    by_id = {r.forecast.id: r for r in resolved}
    out: dict[str, list[tuple[ResolvedForecast, ResolvedForecast]]] = {}
    for r in resolved:
        if not is_experiment(r.forecast.source) or MEMBER_SEP not in r.forecast.id:
            continue
        main_id, voice = r.forecast.id.split(MEMBER_SEP, 1)
        base = by_id.get(main_id)
        if base is None or not counts_for_score(base.forecast, decided):
            continue
        out.setdefault(voice.removeprefix(EXPERIMENT_PREFIX), []).append((base, r))
    return out


def experiment_report(ledger: CalibrationLedger) -> list[dict]:
    """Por variante: n, Brier de la base y de la variante en las MISMAS preguntas, la
    diferencia (variante − base; < 0 es mejor la variante) con su intervalo del 95% y
    si ya es concluyente."""
    from oraqlo.memory.clusters import mean_interval, template_key

    rows = []
    for name, pairs in sorted(_pairs(ledger).items()):
        diffs = [v.brier - b.brier for b, v in pairs]
        keys = [template_key(b.forecast.question) for b, _v in pairs]
        interval = mean_interval(diffs, keys)
        n = len(pairs)
        diff = sum(diffs) / n
        verdict = "sin datos suficientes"
        if interval is not None:
            if interval[1] < 0:
                verdict = "mejor la variante"
            elif interval[0] > 0:
                verdict = "mejor la base"
            else:
                verdict = "aún no concluyente"
        rows.append(
            {
                "name": name,
                "n": n,
                "clusters": len(set(keys)),
                "base_brier": sum(b.brier for b, _v in pairs) / n,
                "variant_brier": sum(v.brier for _b, v in pairs) / n,
                "diff": diff,
                "diff_low": interval[0] if interval else None,
                "diff_high": interval[1] if interval else None,
                "won": sum(d < -TIE for d in diffs),
                "lost": sum(d > TIE for d in diffs),
                "verdict": verdict,
            }
        )
    return rows


def format_experiments(rows: list[dict]) -> list[str]:
    out = []
    for row in rows:
        margin = (
            f"[{row['diff_low']:+.3f}, {row['diff_high']:+.3f}]"
            if row["diff_low"] is not None
            else "[—]"
        )
        out.append(
            f"  {row['name']:<20} n={row['n']:<4} base {row['base_brier']:.3f} · variante "
            f"{row['variant_brier']:.3f} · diferencia {row['diff']:+.3f} {margin} "
            f"({row['verdict']})"
        )
    return out
