"""Corrección de la mezcla con el mercado: logit' = a·logit, aprendida de la Práctica.

La recalibración de cada modelo (ver `recalibration`) no se aplica cuando entra el
precio de un mercado. Pero la MEZCLA de Oraqlo y el mercado también sale poco extrema:
en el historial de la Práctica, concentrarla (a > 1) acierta más que dejarla tal cual.

Medido sin mirar el futuro (scripts/backtest.py, cada duelo con lo ya resuelto antes):
esta corrección mejoró la mezcla en las dos mitades del historial, mientras que un
término aparte para el sesgo al «Sí» y una cuota del mercado por plazo no aguantaron
fuera de muestra, así que no están.

Para no aprender ruido:

- solo preguntas de dos escenarios (las de más se dejan como están);
- la pérdida es Brier + log-pérdida/4 (castiga los fallos muy seguros);
- se encoge hacia a=1 con fuerza, contando GRUPOS de preguntas casi iguales;
- y solo se usa si mejora en validación dejando fuera un grupo entero cada vez.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from oraqlo.forecaster.aggregate import clamp, mix

A_GRID = [round(0.7 + 0.05 * i, 2) for i in range(31)]  # 0,70 … 2,20
SHRINK = 8.0  # penalización (ln a)² · SHRINK / grupos (el más estable en el backtest)
LOG_WEIGHT = 0.25
MIN_GROUPS = 25  # grupos de preguntas distintas para aprender algo
EDGE = 1e-3


class _Case(Protocol):
    @property
    def oraqlo(self) -> dict[str, float]: ...
    @property
    def market(self) -> dict[str, float]: ...
    @property
    def actual(self) -> str: ...
    @property
    def template(self) -> str: ...


def _logit(p: float) -> float:
    p = min(max(p, EDGE), 1 - EDGE)
    return math.log(p / (1 - p))


def _sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-x)) if x >= 0 else math.exp(x) / (1 + math.exp(x))


def _reference(outcomes: dict[str, float]) -> str:
    """Un escenario fijo de los dos (da igual cuál: a·logit es simétrico)."""
    return sorted(outcomes)[0]


@dataclass(frozen=True)
class Correction:
    a: float = 1.0
    n: int = 0
    groups: int = 0
    brier_before: float | None = None
    brier_after: float | None = None

    @property
    def active(self) -> bool:
        return self.a != 1.0

    def apply(self, outcomes: dict[str, float]) -> dict[str, float]:
        if not self.active or len(outcomes) != 2:
            return dict(outcomes)
        ref = _reference(outcomes)
        other = next(k for k in outcomes if k != ref)
        total = sum(outcomes.values()) or 1.0
        p = _sigmoid(self.a * _logit(outcomes[ref] / total))
        return clamp({ref: p, other: 1 - p})

    def describe(self) -> str:
        if not self.active:
            return (
                f"Sin corrección: con {self.groups} grupos de preguntas no mejora fuera de muestra."
                if self.groups
                else "Sin corrección: aún hay poco historial."
            )
        how = "concentra" if self.a > 1 else "suaviza"
        return (
            f"La mezcla con el mercado se {how} (×{self.a:.2f} en log-odds): así acertó más "
            f"en {self.groups} grupos de preguntas de la Práctica."
        )

    def note(self) -> str:
        return (
            f"Mezcla corregida con el historial de la Práctica (a={self.a:.2f}): {self.describe()}"
        )

    def as_dict(self) -> dict:
        return {
            "a": self.a,
            "n": self.n,
            "groups": self.groups,
            "active": self.active,
            "brier_before": self.brier_before,
            "brier_after": self.brier_after,
            "summary": self.describe(),
        }


def _pairs(cases: Iterable[_Case], share: float) -> list[tuple[float, int, str]]:
    """(logit del de referencia, ¿pasó?, grupo) de los casos binarios."""
    out = []
    for c in cases:
        base = mix(c.oraqlo, c.market, share) if share > 0 else c.oraqlo
        if len(base) != 2 or c.actual not in base:
            continue
        ref = _reference(base)
        total = sum(base.values()) or 1.0
        out.append((_logit(base[ref] / total), int(c.actual == ref), c.template))
    return out


def _tables(
    pairs: Sequence[tuple[float, int, str]],
) -> tuple[list[float], list[list[float]], list[list[float]]]:
    grid = list(A_GRID)
    briers, losses = [], []
    for a in grid:
        br, lo = [], []
        for x, y, _g in pairs:
            p = _sigmoid(a * x)
            p = min(max(p, EDGE), 1 - EDGE)
            brier = 2 * (p - y) ** 2  # Brier multiclase de dos escenarios
            br.append(brier)
            lo.append(brier - LOG_WEIGHT * math.log(p if y else 1 - p))
        briers.append(br)
        losses.append(lo)
    return grid, briers, losses


def fit_correction(cases: Iterable[_Case], share: float = 0.0) -> Correction:
    """La corrección que enseñan estos casos sobre su mezcla con cuota `share` del
    mercado (0 = Oraqlo solo, a ciegas)."""
    pairs = _pairs(cases, share)
    n = len(pairs)
    by_group: dict[str, list[int]] = defaultdict(list)
    for i, (*_rest, g) in enumerate(pairs):
        by_group[g].append(i)
    k = len(by_group)
    if k < MIN_GROUPS:
        return Correction(n=n, groups=k)
    grid, briers, losses = _tables(pairs)
    identity = grid.index(1.0)
    penalty = [SHRINK * math.log(a) ** 2 for a in grid]
    group_loss = [{g: sum(row[i] for i in idx) for g, idx in by_group.items()} for row in losses]
    totals = [sum(row.values()) for row in group_loss]

    def best(excluded: str | None, m: int, groups: int) -> int:
        scores = [
            (totals[j] - (group_loss[j][excluded] if excluded else 0.0)) / m + penalty[j] / groups
            for j in range(len(grid))
        ]
        low = min(scores)
        return next(j for j in range(len(grid)) if scores[j] == low)

    chosen = best(None, n, k)
    before = sum(briers[identity]) / n
    if chosen == identity:
        return Correction(n=n, groups=k, brier_before=before, brier_after=before)
    # Validación dejando fuera un grupo entero: lo que se aprende de los demás, ¿acierta
    # en el que no vio?
    cv = 0.0
    for g, idx in by_group.items():
        j = best(g, n - len(idx), k - 1)
        cv += sum(briers[j][i] for i in idx)
    if cv / n >= before:
        return Correction(n=n, groups=k, brier_before=before, brier_after=before)
    return Correction(grid[chosen], n, k, before, sum(briers[chosen]) / n)
