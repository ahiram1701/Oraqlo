"""¿Está mejorando? Compara, sobre lo ya resuelto, distintas formas de predecir.

Solo con previsiones que cuentan (sin preguntas que ya se sabían) y siempre en
validación cruzada cuando algo se aprende del historial: cada caso se puntúa con lo
aprendido de los DEMÁS, así una mejora no es la propia respuesta copiada.

- Por modelo (o comité): tal como salieron, sin recalibrar, con la recalibración
  anterior (Brier solo, sin encoger, desde 30) y con la nueva.
- Por tipo de pregunta: la recalibración con un único factor frente a la que además
  tiene factor propio por grupo (tipo · binaria/múltiple · plazo).
- El comité: cada voz por separado (modelos, mercado, estimación por partes), todos
  con el mismo peso y con los pesos aprendidos (cada pregunta, con los pesos que
  salían sin ella), y la combinación sin las voces extra para ver lo que aportan.
- El mercado en las mismas preguntas de la Práctica, como referencia.
- La mezcla con el mercado, en validación TEMPORAL (solo con lo resuelto hasta entonces).

Cifras: n, Brier medio y «% mejor que el azar» (1 − Brier/azar).
"""

from __future__ import annotations

import math
from collections import defaultdict

from oraqlo.experiments import experiment_report, format_experiments, is_experiment
from oraqlo.forecaster.aggregate import clamp, pool_log_odds, power
from oraqlo.forecaster.committee import (
    answers,
    canonical_model,
    fair_advantages,
    is_extra_voice,
    skill_weights,
)
from oraqlo.forecaster.ensemble import MEMBER_SEP
from oraqlo.memory.blend import learn_share, practice_duels, temporal
from oraqlo.memory.calibration import CalibrationLedger, ResolvedForecast, multiclass_brier
from oraqlo.memory.clusters import mean_interval
from oraqlo.memory.recalibration import (
    GRID,
    MARKET_SOURCE,
    MIN_GROUP,
    MIN_RESOLVED,
    ONE,
    choose,
    counts_for_score,
    decided_markets,
    group_of,
    is_member,
    market_id_of,
    model_of,
    raw_of,
    tables,
)
from oraqlo.memory.scorecard import chance_brier

OLD_MIN = 30  # la recalibración de antes de la 0.14
MAX_CASES = 300  # por grupo, los más recientes (la validación cruzada crece con n²)
MAX_GROUP_CASES = 150  # la versión por tipo reajusta todo en cada caso: más cara


def _row(name: str, briers: list[float], chances: list[float], note: str = "") -> dict:
    n = len(briers)
    brier = sum(briers) / n if n else None
    chance = sum(chances) / n if n else None
    return {
        "name": name,
        "n": n,
        "brier": brier,
        "chance": chance,
        "skill": 1 - brier / chance if brier is not None and chance else None,
        "note": note,
    }


def _loo_recalibration(
    pairs: list[tuple[dict[str, float], str]],
) -> tuple[list[float], list[float]]:
    """Brier de cada caso con la recalibración (anterior, nueva) aprendida sin él."""
    n = len(pairs)
    briers, losses = tables(pairs)
    grid = range(len(GRID))
    tot_b = [sum(row) for row in briers]

    def old_choice(i: int) -> int:
        if n - 1 < OLD_MIN:
            return ONE
        return min(
            grid,
            key=lambda g: (
                (tot_b[g] - briers[g][i]) / (n - 1) + 1e-4 * abs(math.log(GRID[g])),
                abs(GRID[g] - 1.0),
            ),
        )

    old = [briers[old_choice(i)][i] for i in range(n)]
    new = [briers[choose(briers, losses, [j for j in range(n) if j != i])][i] for i in range(n)]
    return old, new


def _loo_groups(pairs: list[tuple[dict[str, float], str]], groups: list[str]) -> list[float]:
    """Brier de cada caso con la recalibración por tipo aprendida sin él."""
    briers, losses = tables(pairs)
    out = []
    for i, (outcomes, actual) in enumerate(pairs):
        # Lo mismo que `fit` sin el caso i, pero sin rehacer las tablas en cada vuelta.
        rest = [j for j in range(len(pairs)) if j != i]
        g = choose(briers, losses, rest)
        own = [j for j in rest if groups[j] == groups[i]]
        if len(rest) >= MIN_RESOLVED and len(own) >= MIN_GROUP:
            g = choose(briers, losses, own, target=g, min_n=MIN_GROUP)
        out.append(multiclass_brier(clamp(power(outcomes, GRID[g])), actual))
    return out


def evaluate(ledger: CalibrationLedger) -> dict:
    resolved = ledger.resolved_forecasts
    decided = decided_markets([*ledger.open_forecasts, *(r.forecast for r in resolved)])
    valid = [r for r in resolved if counts_for_score(r.forecast, decided)]

    # ── por modelo (o comité) ───────────────────────────────────────────
    groups: dict[str, list[ResolvedForecast]] = defaultdict(list)
    for r in valid:
        if (m := model_of(r.forecast.source)) is not None:
            groups[m].append(r)
    models = []
    for model, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        items = [r for r in items if len(r.forecast.distribution.outcomes) >= 2][-MAX_CASES:]
        if len(items) < 5:
            continue
        chances = [chance_brier(r) for r in items]
        pairs = [(raw_of(r.forecast), r.actual_outcome) for r in items]
        old, new = _loo_recalibration(pairs)
        recent = items[-MAX_GROUP_CASES:]
        by_group = _loo_groups(
            [(raw_of(r.forecast), r.actual_outcome) for r in recent],
            [group_of(r.forecast) for r in recent],
        )
        models.append(
            {
                "model": model,
                "rows": [
                    _row("Tal como salieron", [r.brier for r in items], chances),
                    _row(
                        "Sin recalibrar",
                        [multiclass_brier(clamp(o), y) for o, y in pairs],
                        chances,
                    ),
                    _row(
                        "Recalibración anterior",
                        old,
                        chances,
                        f"solo Brier, sin encoger, desde {OLD_MIN} resueltas",
                    ),
                    _row(
                        "Recalibración nueva",
                        new,
                        chances,
                        f"encogida, desde {MIN_RESOLVED} y solo si valida",
                    ),
                    _row(
                        "Recalibración por tipo",
                        by_group,
                        chances[-len(recent) :],
                        f"factor propio por tipo de pregunta (últimas {len(recent)})",
                    ),
                ],
            }
        )

    # ── el comité: cada modelo y la combinación ─────────────────────────
    by_id = {r.forecast.id: r for r in resolved}
    questions: dict[str, dict[str, ResolvedForecast]] = defaultdict(dict)
    for r in resolved:
        if (
            not is_member(r.forecast.source)
            or is_experiment(r.forecast.source)
            or MEMBER_SEP not in r.forecast.id
        ):
            continue
        main_id, model = r.forecast.id.split(MEMBER_SEP, 1)
        main = by_id.get(main_id)
        if main is not None and counts_for_score(main.forecast, decided):
            questions[main_id][model] = r
    committee = None
    if questions:
        member_models = sorted({m for q in questions.values() for m in q})
        totals = {m: [0.0, 0.0, 0] for m in member_models}  # brier, azar, n
        for q in questions.values():
            for m, r in q.items():
                totals[m][0] += r.brier
                totals[m][1] += chance_brier(r)
                totals[m][2] += 1
        # Igual que en la app: en las mismas preguntas y juntando los nombres de un modelo.
        fair = fair_advantages(answers(ledger, decided))
        adv = {v: sum(a for a, _c in rows.values()) for v, rows in fair.items()}
        base = {v: sum(c for _a, c in rows.values()) for v, rows in fair.items()}
        equal, learned, chances = [], [], []
        plain, plain_chances = [], []  # solo modelos, en las preguntas con voces extra
        with_extra = []
        for q in questions.values():
            r0 = next(iter(q.values()))
            labels = list(r0.forecast.distribution.outcomes)
            dists = [
                {k: r.forecast.distribution.outcomes.get(k, 0.0) for k in labels}
                for r in q.values()
            ]
            stats = {}
            key = market_id_of(r0.forecast.question) or r0.forecast.id.split(MEMBER_SEP, 1)[0]
            for m in q:
                v = canonical_model(m)
                a, c = fair.get(v, {}).get(key, (0.0, 0.0))  # sin esta pregunta
                left = base.get(v, 0.0) - c
                n = len(fair.get(v, {})) - (1 if key in fair.get(v, {}) else 0)
                stats[m] = ((adv[v] - a) / left if n and left > 0 else 0.0, n)
            learned_w = skill_weights(stats)  # la misma fórmula que usa la app
            weights = [learned_w[m] for m in q]
            if not any(weights):
                weights = [1.0] * len(weights)
            y = r0.actual_outcome
            equal.append(multiclass_brier(clamp(pool_log_odds(dists)), y))
            pooled = multiclass_brier(clamp(pool_log_odds(dists, weights)), y)
            learned.append(pooled)
            chances.append(chance_brier(r0))
            keep = [i for i, m in enumerate(q) if not is_extra_voice(m)]
            if keep and len(keep) < len(q):
                kw = [weights[i] for i in keep]
                only = pool_log_odds([dists[i] for i in keep], kw if any(kw) else None)
                plain.append(multiclass_brier(clamp(only), y))
                with_extra.append(pooled)
                plain_chances.append(chance_brier(r0))
        rows = []
        for m in member_models:
            b, c, n = totals[m]
            rows.append(
                {
                    "name": m,
                    "n": n,
                    "brier": b / n,
                    "chance": c / n,
                    "skill": 1 - b / c if c else None,
                    "note": "solo",
                }
            )
        rows.append(_row("Comité, mismo peso", equal, chances))
        rows.append(_row("Comité, pesos aprendidos", learned, chances, "validación cruzada"))
        if plain:
            rows.append(
                _row("Sin mercado ni partes", plain, plain_chances, "mismas preguntas, solo IA")
            )
            rows.append(_row("Con mercado y partes", with_extra, plain_chances, "mismas preguntas"))
        committee = {"questions": len(questions), "rows": rows}

    # ── el mercado, en las mismas preguntas ─────────────────────────────
    mine = {
        market_id_of(r.forecast.question): r
        for r in valid
        if market_id_of(r.forecast.question) is not None
    }
    pairs_market = [
        (mine[mid], r)
        for r in resolved
        if r.forecast.source == MARKET_SOURCE and (mid := market_id_of(r.forecast.question)) in mine
    ]
    market = None
    if pairs_market:
        chances = [chance_brier(o) for o, _m in pairs_market]
        market = [
            _row("Oraqlo", [o.brier for o, _m in pairs_market], chances),
            _row("Mercado (Polymarket)", [m.brier for _o, m in pairs_market], chances),
        ]

    return {
        "n": len(valid),
        "models": models,
        "committee": committee,
        "market": market,
        "blend": _blend(ledger),
        "experiments": experiment_report(ledger),
    }


PRICE_BANDS = ((0.0, 0.75, "hasta 75%"), (0.75, 0.9, "75-90%"), (0.9, 1.01, "más de 90%"))


def _blend(ledger: CalibrationLedger) -> dict | None:
    """La mezcla de Oraqlo y el mercado, en validación temporal: cada duelo con la cuota
    que se conocía al predecirlo."""
    duels = practice_duels(ledger)
    tested = temporal(duels)
    if not tested:
        return None

    def rows(items: list) -> list[dict]:
        chances = [
            multiclass_brier({k: 1 / len(d.final) for k in d.final}, d.actual) for d, _ in items
        ]
        keys = [d.template for d, _m in items]
        mixed = [multiclass_brier(m, d.actual) for d, m in items]
        market = [multiclass_brier(d.market, d.actual) for d, _m in items]
        gap = mean_interval([a - b for a, b in zip(mixed, market, strict=True)], keys)
        sure = gap is not None and (gap[0] > 0 or gap[1] < 0)
        note = "cuota de lo ya resuelto entonces" + ("" if sure else "; diferencia no concluyente")
        return [
            _row("Oraqlo", [multiclass_brier(d.final, d.actual) for d, _m in items], chances),
            _row("Mercado (Polymarket)", market, chances),
            _row("Oraqlo + mercado", mixed, chances, note),
        ]

    clean = [(d, m) for d, m in tested if d.clean]
    return {
        "share": learn_share(duels),
        "rows": rows(tested),
        "clean": rows(clean) if clean else None,
        "by_price": [
            {"band": name, "rows": rows(items)}
            for lo, hi, name in PRICE_BANDS
            if (items := [(d, m) for d, m in clean if lo <= d.favorite < hi])
        ],
    }


def format_report(report: dict) -> str:
    def line(row: dict) -> str:
        skill = "—" if row["skill"] is None else f"{row['skill']:+.0%}"
        brier = "—" if row["brier"] is None else f"{row['brier']:.3f}"
        note = f"  ({row['note']})" if row.get("note") else ""
        return f"  {row['name']:<28} n={row['n']:<4} Brier {brier}  frente al azar {skill}{note}"

    out = [f"Predicciones válidas resueltas: {report['n']}"]
    if not report["models"] and not report["committee"] and not report["market"]:
        out.append("Aún no hay suficientes resueltas para comparar (hacen falta 5 de un modelo).")
    for group in report["models"]:
        out.append(f"\n{group['model']}:")
        out += [line(r) for r in group["rows"]]
    if report["committee"]:
        out.append(f"\nComité ({report['committee']['questions']} preguntas):")
        out += [line(r) for r in report["committee"]["rows"]]
    if report["market"]:
        out.append("\nFrente al mercado, en las mismas preguntas:")
        out += [line(r) for r in report["market"]]
    if report.get("blend"):
        b = report["blend"]
        out.append(f"\nMezcla con el mercado (cuota aprendida {b['share']:.0%}), todas:")
        out += [line(r) for r in b["rows"]]
        if b["clean"]:
            out.append("\n… sin las que citan un mercado de predicción:")
            out += [line(r) for r in b["clean"]]
        for group in b["by_price"]:
            out.append(f"\n… favorito del mercado {group['band']}:")
            out += [line(r) for r in group["rows"]]
    if report.get("experiments"):
        out.append("\nExperimentos (variante frente a la base, en las mismas preguntas):")
        out += format_experiments(report["experiments"])
    return "\n".join(out)
