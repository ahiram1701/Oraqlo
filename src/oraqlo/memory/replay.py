"""Replay offline: otras formas de combinar al comité, sin gastar ni una llamada.

Lo que dijo cada modelo del comité ya está guardado (`<id>::<modelo>`). Con eso se
recombinan las preguntas ya resueltas con varias reglas y se mide cuál habría acertado
más, pregunta a pregunta frente a la regla de siempre, con el margen por plantillas.

Solo modelos (sin mercado ni estimación por partes) y todos con el mismo peso: lo que
se compara es la regla, no los pesos (eso ya lo mide oraqlo.evaluate).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable
from dataclasses import dataclass

from oraqlo.forecaster.aggregate import clamp, pool_log_odds
from oraqlo.memory.calibration import CalibrationLedger, multiclass_brier
from oraqlo.memory.clusters import mean_interval, template_key

Rule = Callable[[list[dict[str, float]]], dict[str, float]]
MIN_VOICES = 3  # con menos, recortar o tomar la mediana no cambia nada


@dataclass
class Case:
    question: str
    actual: str
    voices: list[dict[str, float]]  # una por modelo, sobre los mismos escenarios


def _logs(samples: list[dict[str, float]]) -> tuple[list[str], dict[str, list[float]]]:
    labels = list(samples[0])
    safe = [clamp(s) for s in samples]
    return labels, {k: [math.log(s[k]) for s in safe] for k in labels}


def _normalize(logs: dict[str, float]) -> dict[str, float]:
    top = max(logs.values())
    exp = {k: math.exp(v - top) for k, v in logs.items()}
    total = sum(exp.values())
    return clamp({k: v / total for k, v in exp.items()})


def trimmed_pool(samples: list[dict[str, float]]) -> dict[str, float]:
    """Media geométrica sin la voz más alta ni la más baja de cada escenario (con 4 o
    más voces): una sola respuesta disparatada ya no arrastra a las demás."""
    if len(samples) < 4:
        return pool_log_odds(samples)
    labels, logs = _logs(samples)
    return _normalize({k: statistics.fmean(sorted(logs[k])[1:-1]) for k in labels})


def median_pool(samples: list[dict[str, float]]) -> dict[str, float]:
    """La mediana (en logaritmos) de cada escenario, renormalizada."""
    labels, logs = _logs(samples)
    return _normalize({k: statistics.median(logs[k]) for k in labels})


def shrunk_pool(samples: list[dict[str, float]], keep: float = 0.8) -> dict[str, float]:
    """La combinación de siempre, acercada un poco al reparto igual: los LLM tienden a
    pasarse de seguros y, si el comité se equivoca junto, esto amortigua el golpe."""
    pooled = pool_log_odds(samples)
    n = len(pooled)
    return pool_log_odds([pooled, {k: 1 / n for k in pooled}], [keep, 1 - keep])


RULES: dict[str, Rule] = {
    "media recortada": trimmed_pool,
    "mediana": median_pool,
    "encogida al reparto igual": shrunk_pool,
}


def cases(ledger: CalibrationLedger) -> list[Case]:
    """Las preguntas resueltas que cuentan, con lo que dijo cada modelo del comité."""
    from oraqlo.experiments import MEMBER_SEP, is_experiment
    from oraqlo.forecaster.committee import is_extra_voice
    from oraqlo.memory.recalibration import counts_for_score, decided_markets, is_member

    resolved = ledger.resolved_forecasts
    decided = decided_markets([*ledger.open_forecasts, *(r.forecast for r in resolved)])
    by_id = {r.forecast.id: r for r in resolved}
    voices: dict[str, list[dict[str, float]]] = {}
    for r in resolved:
        source = r.forecast.source
        if not is_member(source) or is_experiment(source) or MEMBER_SEP not in r.forecast.id:
            continue
        main_id, voice = r.forecast.id.split(MEMBER_SEP, 1)
        if is_extra_voice(voice):
            continue
        voices.setdefault(main_id, []).append(r.forecast.distribution.outcomes)
    out = []
    for main_id, dists in voices.items():
        main = by_id.get(main_id)
        if main is None or not counts_for_score(main.forecast, decided):
            continue
        labels = set(main.forecast.distribution.outcomes)
        same = [d for d in dists if set(d) == labels]
        if len(same) >= MIN_VOICES:
            out.append(Case(main.forecast.question, main.actual_outcome, same))
    return out


def replay(ledger: CalibrationLedger, rules: dict[str, Rule] | None = None) -> dict:
    """Brier de la regla de siempre y de cada alternativa, en las mismas preguntas."""
    rules = RULES if rules is None else rules
    items = cases(ledger)
    if not items:
        return {"n": 0, "base": None, "rules": []}
    keys = [template_key(c.question) for c in items]
    base = [multiclass_brier(pool_log_odds(c.voices), c.actual) for c in items]
    rows = []
    for name, rule in rules.items():
        briers = [multiclass_brier(rule(c.voices), c.actual) for c in items]
        diffs = [a - b for a, b in zip(briers, base, strict=True)]
        interval = mean_interval(diffs, keys)
        rows.append(
            {
                "name": name,
                "brier": statistics.fmean(briers),
                "diff": statistics.fmean(diffs),
                "diff_low": interval[0] if interval else None,
                "diff_high": interval[1] if interval else None,
                "better": interval is not None and interval[1] < 0,
            }
        )
    return {
        "n": len(items),
        "clusters": len(set(keys)),
        "base": statistics.fmean(base),
        "rules": rows,
    }


def format_replay(report: dict) -> str:
    if not report["n"]:
        return "Sin preguntas resueltas con al menos 3 modelos del comité."
    out = [
        f"{report['n']} preguntas ({report['clusters']} plantillas). "
        f"Combinación de siempre (log-odds, mismo peso): Brier {report['base']:.4f}"
    ]
    for row in report["rules"]:
        margin = (
            f"[{row['diff_low']:+.4f}, {row['diff_high']:+.4f}]"
            if row["diff_low"] is not None
            else "[—]"
        )
        verdict = "MEJOR" if row["better"] else "no concluyente o peor"
        out.append(
            f"  {row['name']:<28} Brier {row['brier']:.4f}  diferencia {row['diff']:+.4f} "
            f"{margin}  {verdict}"
        )
    return "\n".join(out)
