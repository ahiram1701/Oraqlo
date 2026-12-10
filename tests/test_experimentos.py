"""Experimentos emparejados: la variante se prueba en las mismas preguntas que la base."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from oraqlo.autopractice import PracticeEngine, duels
from oraqlo.evaluate import evaluate, format_report
from oraqlo.experiments import (
    Trial,
    Variant,
    experiment_report,
    is_experiment,
)
from oraqlo.forecaster.base import Distribution, Forecast
from oraqlo.forecaster.committee import answers
from oraqlo.forecaster.ensemble import MEMBER_SEP, resolve_group
from oraqlo.memory.calibration import CalibrationLedger
from oraqlo.memory.scorecard import committee_members
from test_practica_diversa import Model, Poly


class Shift:
    """Una variante que empuja hacia «Yes» (o la primera etiqueta)."""

    name = "empuje"

    def __init__(self) -> None:
        self.trials: list[Trial] = []

    def run(self, trial: Trial) -> Variant | None:
        self.trials.append(trial)
        first = trial.labels[0]
        rest = (1 - 0.8) / (len(trial.labels) - 1)
        return Variant(
            outcomes={k: 0.8 if k == first else rest for k in trial.labels},
            voices={"supervisor": {k: 1 / len(trial.labels) for k in trial.labels}},
            notes=["empujada"],
        )


class Never:
    name = "nunca"

    def run(self, trial: Trial) -> Variant | None:
        return None


class Broken:
    name = "rota"

    def run(self, trial: Trial) -> Variant | None:
        raise RuntimeError("sin red")


def _engine(ledger, experiments):
    return PracticeEngine(
        Poly(),  # type: ignore[arg-type]
        Model(),
        "m",
        ledger,
        markets_per_run=1,
        experiments=experiments,
    )


def test_la_variante_se_registra_aparte_y_no_rompe_nada():
    ledger = CalibrationLedger()
    shift = Shift()
    predicted = _engine(ledger, [shift, Never(), Broken()]).predict_new(research=False)
    assert len(predicted) == 1
    _market, forecast = predicted[0]
    rows = {f.id: f for f in ledger.open_forecasts}
    exp = rows[f"{forecast.id}{MEMBER_SEP}exp:empuje"]
    assert is_experiment(exp.source)
    assert f"{forecast.id}{MEMBER_SEP}supervisor" in rows  # su voz, para aprender su peso
    assert not any("nunca" in fid or "rota" in fid for fid in rows)
    # La base no cambia por la variante.
    assert max(forecast.distribution.outcomes.values()) < 0.8
    # Sin investigación, la variante también se templa (mismo acabado que la base).
    assert max(exp.distribution.outcomes.values()) < 0.8
    trial = shift.trials[0]
    assert trial.labels == list(forecast.distribution.outcomes)
    assert trial.answers and trial.baseline


def _pair(ledger, i, base_yes, variant_yes, actual="Yes", template="t"):
    now = datetime.now(UTC)
    question = f"[polymarket:{i}] ¿{template} {i}?"
    main = Forecast(
        id=f"q{i}",
        question=question,
        distribution=Distribution(outcomes={"Yes": base_yes, "No": 1 - base_yes}),
        horizon=timedelta(days=3),
        source="llm:comite",
        created_at=now,
    )
    variant = Forecast(
        id=f"q{i}{MEMBER_SEP}exp:supervisor",
        question=question,
        distribution=Distribution(outcomes={"Yes": variant_yes, "No": 1 - variant_yes}),
        horizon=timedelta(days=3),
        source="llm:exp:supervisor:miembro",
        created_at=now,
    )
    model = Forecast(
        id=f"q{i}{MEMBER_SEP}m",
        question=question,
        distribution=Distribution(outcomes={"Yes": base_yes, "No": 1 - base_yes}),
        horizon=timedelta(days=3),
        source="llm:m:miembro",
        created_at=now,
    )
    for f in (main, variant, model):
        ledger.record(f)
    resolve_group(ledger, main.id, actual)


def test_el_informe_compara_en_las_mismas_preguntas():
    ledger = CalibrationLedger()
    for i in range(30):
        _pair(ledger, i, 0.6, 0.8, template="tema " + "abcdefghij"[i % 10] * 3)
    rows = experiment_report(ledger)
    assert len(rows) == 1
    row = rows[0]
    assert row["name"] == "supervisor" and row["n"] == 30 and row["clusters"] == 10
    assert row["variant_brier"] < row["base_brier"]
    assert row["diff_high"] < 0 and row["verdict"] == "mejor la variante"
    assert row["won"] == 30 and row["lost"] == 0
    text = format_report(evaluate(ledger))
    assert "Experimentos" in text and "supervisor" in text


def test_la_variante_no_cuenta_en_pesos_boletin_ni_duelos():
    ledger = CalibrationLedger()
    for i in range(5):
        _pair(ledger, i, 0.6, 0.9)
    voices = {v for q in answers(ledger, set()).values() for v in q}
    assert voices == {"m"}
    assert all(
        not is_experiment(r.forecast.source) for r in committee_members(ledger.resolved_forecasts)
    )
    assert all("exp:" not in d["market_id"] for d in duels(ledger)["items"])
    report = evaluate(ledger)
    assert report["n"] == 5  # solo las previsiones de Oraqlo


# ── replay offline de la combinación ───────────────────────────────────────


def _committee_case(ledger, i, voices, actual="Yes"):
    from oraqlo.memory.recalibration import llm_source

    now = datetime.now(UTC)
    question = f"[polymarket:{i}] ¿pregunta {'abcdefghij'[i % 10] * 2}?"
    main = Forecast(
        id=f"c{i}",
        question=question,
        distribution=Distribution(outcomes={"Yes": 0.5, "No": 0.5}),
        horizon=timedelta(days=3),
        source="llm:comite",
        created_at=now,
    )
    ledger.record(main)
    for j, p in enumerate(voices):
        ledger.record(
            Forecast(
                id=f"c{i}{MEMBER_SEP}m{j}",
                question=question,
                distribution=Distribution(outcomes={"Yes": p, "No": 1 - p}),
                horizon=timedelta(days=3),
                source=llm_source(f"m{j}", "miembro"),
                created_at=now,
            )
        )
    resolve_group(ledger, main.id, actual)


def test_el_replay_reproduce_la_combinacion_de_siempre():
    from oraqlo.forecaster.aggregate import pool_log_odds
    from oraqlo.memory.replay import cases, replay

    ledger = CalibrationLedger()
    for i in range(12):
        _committee_case(ledger, i, [0.7, 0.65, 0.75, 0.05])  # una voz disparatada
    items = cases(ledger)
    assert len(items) == 12 and all(len(c.voices) == 4 for c in items)
    report = replay(ledger, rules={"igual": pool_log_odds})
    assert report["rules"][0]["diff"] == 0  # misma regla, mismo Brier
    report = replay(ledger)
    trimmed = next(r for r in report["rules"] if r["name"] == "media recortada")
    # Sin la voz disparatada, la recortada acierta más cuando pasa «Yes».
    assert trimmed["brier"] < report["base"] and trimmed["better"]


def test_el_replay_sin_comite_no_falla():
    from oraqlo.memory.replay import format_replay, replay

    report = replay(CalibrationLedger())
    assert report["n"] == 0 and "Sin preguntas" in format_replay(report)
