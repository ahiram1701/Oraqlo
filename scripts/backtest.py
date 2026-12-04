"""Backtest de la Práctica: ¿qué forma de combinar Oraqlo y el mercado acierta más?

Cada duelo resuelto se predice SOLO con lo que ya estaba resuelto cuando se hizo
(walk-forward): nada del futuro. Así se compara el método actual con los candidatos sin
engañarse con mejoras que solo existen dentro de la muestra.

Uso (nunca toca la base de datos real: copia primero):

    python scripts/backtest.py --db "%LOCALAPPDATA%\\Oraqlo\\data\\oraqlo.db"

Brier multiclase (0 = perfecto, 2 = el peor; en binarias 0.5 es responder 50%).
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import statistics
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from oraqlo.forecaster.aggregate import mix
from oraqlo.memory.blend import Duel, learn_share, practice_duels
from oraqlo.memory.calibration import multiclass_brier
from oraqlo.memory.correction import Correction, fit_correction
from oraqlo.store import Store

MIN_HISTORY = 40  # duelos ya resueltos antes de empezar a puntuar
REFIT = 10


def copy_db(src: Path) -> Path:
    """Copia consistente (API de backup) abriendo el original en solo lectura."""
    dest = Path(tempfile.mkdtemp(prefix="oraqlo-backtest-")) / "oraqlo.db"
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    target = sqlite3.connect(str(dest))
    try:
        source.backup(target)
    finally:
        source.close()
        target.close()
    return dest


Method = Callable[[Duel, list[Duel]], dict[str, float]]


def methods() -> dict[str, Method]:
    def corrected(blind: bool) -> Method:
        cache: dict[int, tuple[float, Correction]] = {}

        def run(d: Duel, past: list[Duel]) -> dict[str, float]:
            # Se reajusta cada REFIT duelos nuevos (como haría la app entre pasadas).
            key = len(past) // REFIT
            if key not in cache:
                share = 0.0 if blind else learn_share(past)
                cache[key] = (share, fit_correction(past, share))
            share, c = cache[key]
            base = d.oraqlo if blind else mix(d.oraqlo, d.market, share)
            return c.apply(base)

        return run

    return {
        "mercado solo": lambda d, past: d.market,
        "Oraqlo publicado (ciego)": lambda d, past: d.final,
        "Oraqlo crudo (ciego)": lambda d, past: d.oraqlo,
        "ciego + corrección nueva": corrected(blind=True),
        "mezcla actual": lambda d, past: mix(d.oraqlo, d.market, learn_share(past)),
        "mezcla + corrección nueva": corrected(blind=False),
    }


def walk_forward(duels: list[Duel]) -> dict[str, list[float]]:
    scores: dict[str, list[float]] = {name: [] for name in methods()}
    for d in duels:
        if d.created_at is None or not d.clean:
            continue
        past = [p for p in duels if p is not d and p.resolved_at < d.created_at and p.clean]
        if len(past) < MIN_HISTORY:
            continue
        for name, method in methods().items():
            scores[name].append(multiclass_brier(method(d, past), d.actual))
    return scores


def report(scores: dict[str, list[float]]) -> None:
    n = len(next(iter(scores.values())))
    print(f"\n{n} duelos puntuados (walk-forward, sin mirar el futuro)\n")
    base = statistics.fmean(scores["mercado solo"]) if n else 0.0
    for name, values in scores.items():
        if not values:
            continue
        mean = statistics.fmean(values)
        print(f"  {name:<28} Brier {mean:.4f}   vs mercado {mean - base:+.4f}")
    if n:
        halves = (scores["mezcla actual"][: n // 2], scores["mezcla actual"][n // 2 :])
        new = (
            scores["mezcla + corrección nueva"][: n // 2],
            scores["mezcla + corrección nueva"][n // 2 :],
        )
        print("\n  Por mitades (estabilidad):")
        for i in range(2):
            print(
                f"    mitad {i + 1}: actual {statistics.fmean(halves[i]):.4f} · "
                f"nueva {statistics.fmean(new[i]):.4f}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", type=Path, required=True, help="oraqlo.db (se copia antes)")
    parser.add_argument("--platform", default="polymarket")
    args = parser.parse_args(argv)
    if not args.db.exists():
        print(f"No existe {args.db}", file=sys.stderr)
        return 2
    copy = copy_db(args.db)
    try:
        store = Store(copy)
        duels = practice_duels(store.ledger, args.platform)
        print(f"{len(duels)} duelos con {args.platform}")
        report(walk_forward(duels))
        fitted: Correction = fit_correction(
            [d for d in duels if d.clean], learn_share([d for d in duels if d.clean])
        )
        print(f"\n  Corrección con todo el historial: {fitted.describe()}")
        store.db.close()
    finally:
        shutil.rmtree(copy.parent, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
