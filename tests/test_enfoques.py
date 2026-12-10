"""Búsqueda propia por enfoque: la visión interna y el abogado del diablo buscan lo suyo."""

from __future__ import annotations

import json
from datetime import timedelta

from oraqlo.experiments import Trial
from oraqlo.forecaster.angles import ANGLES, AnglesExperiment
from oraqlo.forecaster.committee import LENSES
from oraqlo.llm.base import LLMProvider, LLMResponse
from oraqlo.research import Researcher
from test_smoke import FakeWebClient

LABELS = ["Sí", "No"]


class Investigator(LLMProvider):
    def __init__(self):
        self.angle_prompts: list[str] = []

    def chat(self, messages, model, temperature=0.7, json_mode=False, **kwargs):
        system, user = messages[0].content, messages[-1].content
        if "enfoque concreto" in system:
            self.angle_prompts.append(user)
            out = {"queries": ["por qué no", "calendario"]}
        else:
            out = {"facts": [{"text": "Se aplazó la votación.", "source": "https://x.example"}]}
        return LLMResponse(content=json.dumps(out), model=model)


def _trial(ask_again, context="HECHOS: algo", lenses=None):
    lenses = lenses or list(LENSES)
    answers = [(f"m{i}", {"Sí": 0.6, "No": 0.4}, {}) for i in range(len(lenses))]
    return Trial(
        question="¿Se aprobará?",
        labels=LABELS,
        horizon=timedelta(days=20),
        system="s",
        user="u",
        context=context,
        answers=answers,
        weights=None,
        baseline={"Sí": 0.6, "No": 0.4},
        lenses=lenses,
        ask_again=ask_again,
    )


def test_solo_vuelven_a_estimar_los_dos_enfoques_con_lo_suyo():
    model = Investigator()
    web = FakeWebClient()
    asked: list[tuple[int, str]] = []

    def again(i, extra):
        asked.append((i, extra))
        return {"Sí": 0.3, "No": 0.7}

    variant = AnglesExperiment(Researcher(web, model, "m")).run(_trial(again))  # type: ignore[arg-type]
    assert variant is not None
    assert sorted(i for i, _ in asked) == [LENSES.index(a) for a in ANGLES]
    assert all("Se aplazó la votación" in extra for _, extra in asked)
    assert web.queries[:2] == ["por qué no", "calendario"]
    assert all("Lo ya investigado:\nHECHOS: algo" in p for p in model.angle_prompts)
    assert variant.outcomes["Sí"] < 0.6  # dos de cuatro bajaron


def test_sin_investigacion_comun_o_sin_esos_enfoques_no_aplica():
    exp = AnglesExperiment(Researcher(FakeWebClient(), Investigator(), "m"))  # type: ignore[arg-type]
    assert exp.run(_trial(lambda i, e: {"Sí": 0.5, "No": 0.5}, context=None)) is None
    only_outside = _trial(lambda i, e: {"Sí": 0.5, "No": 0.5}, lenses=[LENSES[0], LENSES[3]])
    assert exp.run(only_outside) is None
    no_ask = _trial(None)
    assert exp.run(no_ask) is None


def test_si_un_miembro_falla_se_queda_con_lo_suyo():
    def again(i, extra):
        raise RuntimeError("caído")

    exp = AnglesExperiment(Researcher(FakeWebClient(), Investigator(), "m"))  # type: ignore[arg-type]
    assert exp.run(_trial(again)) is None


def test_en_la_practica_vuelve_a_preguntar_al_mismo_miembro():
    from oraqlo.autopractice import PracticeEngine
    from oraqlo.memory.calibration import CalibrationLedger
    from test_practica_diversa import Model, Poly

    seen: list[Trial] = []

    class Spy:
        name = "espia"

        def run(self, trial):
            seen.append(trial)
            return None

    ledger = CalibrationLedger()
    engine = PracticeEngine(Poly(), Model(), "m", ledger, markets_per_run=1, experiments=[Spy()])  # type: ignore[arg-type]
    engine.predict_new(research=False)
    trial = seen[0]
    assert len(trial.lenses) == len(trial.answers)
    assert trial.ask_again is not None
    again = trial.ask_again(0, "DATOS NUEVOS")
    assert set(again) == set(trial.labels)
