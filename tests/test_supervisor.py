"""El supervisor: solo con desacuerdo, investiga la causa y da su voz."""

from __future__ import annotations

import json
from datetime import timedelta

from oraqlo.experiments import Trial
from oraqlo.forecaster.committee import SUPERVISOR_VOICE, Member, is_extra_voice
from oraqlo.forecaster.llm import LLMForecaster
from oraqlo.forecaster.supervisor import (
    Supervisor,
    SupervisorExperiment,
    disagreement,
    logit_spread,
    needs_review,
)
from oraqlo.llm.base import LLMProvider, LLMResponse
from oraqlo.research import Researcher
from oraqlo.world_model import WorldModel
from test_smoke import FakeWebClient

LABELS = ["Sí", "No"]


class Scripted(LLMProvider):
    """Responde según lo que se le pida (por el prompt de sistema)."""

    def __init__(self, member_yes=(0.8, 0.3), supervisor_yes=0.7, bad_labels=False):
        self.member_yes = list(member_yes)
        self.supervisor_yes = supervisor_yes
        self.bad_labels = bad_labels
        self.calls: list[str] = []
        self.i = 0

    def chat(self, messages, model, temperature=0.7, json_mode=False, **kwargs):
        system, user = messages[0].content, messages[-1].content
        if "Supervisor de Oraqlo" in system:
            self.calls.append("cruces")
            out = {"cruxes": ["si el acuerdo se firma antes"], "queries": ["acuerdo firma fecha"]}
        elif "LO QUE ESTIMÓ CADA ANALISTA" in user:
            self.calls.append("revision")
            labels = ["Quizá", "No"] if self.bad_labels else LABELS
            p = self.supervisor_yes
            out = {"outcomes": {labels[0]: p, labels[1]: 1 - p}, "assumptions": []}
        elif "Investigador" in system and "queries" in system:
            out = {"queries": ["q"]}
        elif "Investigador" in system and "synthesize" in system:
            out = {"action": "synthesize"}
        elif "Investigador" in system:
            self.calls.append("sintesis")
            out = {"facts": [{"text": "El acuerdo se firmó ayer.", "source": "https://x.example"}]}
        else:
            self.calls.append("miembro")
            p = self.member_yes[self.i % len(self.member_yes)]
            self.i += 1
            out = {
                "outcomes": {"Sí": p, "No": 1 - p},
                "assumptions": [f"supuesto {self.i}"],
                "base_rate": "rara vez",
                "rationale": "porque sí",
            }
        return LLMResponse(content=json.dumps(out), model=model)


def test_detecta_el_desacuerdo():
    agree = [{"Sí": 0.6, "No": 0.4}, {"Sí": 0.65, "No": 0.35}]
    apart = [{"Sí": 0.8, "No": 0.2}, {"Sí": 0.3, "No": 0.7}]
    assert not needs_review(agree)
    assert disagreement(apart) == 0.5 and needs_review(apart)
    # En los extremos, la diferencia en % es pequeña pero en log-odds no.
    tails = [{"Sí": 0.02, "No": 0.98}, {"Sí": 0.15, "No": 0.85}]
    assert disagreement(tails) < 0.25 and logit_spread(tails) >= 0.5 and needs_review(tails)


def _trial(answers, progress=lambda m: None):
    return Trial(
        question="¿Se firmará el acuerdo?",
        labels=LABELS,
        horizon=timedelta(days=30),
        system="Responde con JSON",
        user="Pregunta: ¿Se firmará el acuerdo?",
        context=None,
        answers=answers,
        weights=None,
        baseline={"Sí": 0.5, "No": 0.5},
        progress=progress,
    )


def test_sin_desacuerdo_no_gasta_llamadas():
    provider = Scripted()
    exp = SupervisorExperiment(Supervisor(provider, "m"))
    answers = [("a", {"Sí": 0.6, "No": 0.4}, {}), ("b", {"Sí": 0.62, "No": 0.38}, {})]
    assert exp.run(_trial(answers)) is None
    assert provider.calls == []


def test_con_desacuerdo_investiga_y_suma_su_voz():
    provider = Scripted(supervisor_yes=0.9)
    web = FakeWebClient()
    researcher = Researcher(web, provider, "m")  # type: ignore[arg-type]
    exp = SupervisorExperiment(Supervisor(provider, "m", researcher))
    answers = [
        ("a", {"Sí": 0.8, "No": 0.2}, {"assumptions": ["firma inminente"]}),
        ("b", {"Sí": 0.3, "No": 0.7}, {"assumptions": ["se retrasa"]}),
    ]
    variant = exp.run(_trial(answers))
    assert variant is not None
    assert web.queries[0] == "acuerdo firma fecha"  # busca lo que los separa
    assert provider.calls == ["cruces", "sintesis", "revision"]
    assert variant.voices[SUPERVISOR_VOICE]["Sí"] == 0.9
    # Combinada con el comité: entre la media de siempre y lo que dice el supervisor.
    assert 0.55 < variant.outcomes["Sí"] < 0.9
    assert "si el acuerdo se firma antes" in variant.notes[0]


def test_si_cambia_los_escenarios_no_opina():
    provider = Scripted(bad_labels=True)
    exp = SupervisorExperiment(Supervisor(provider, "m"))
    answers = [("a", {"Sí": 0.8, "No": 0.2}, {}), ("b", {"Sí": 0.3, "No": 0.7}, {})]
    assert exp.run(_trial(answers)) is None


def test_el_supervisor_es_una_voz_extra():
    assert is_extra_voice(SUPERVISOR_VOICE)


def test_en_el_oraculo_entra_como_voz_y_se_explica():
    provider = Scripted(member_yes=(0.85, 0.25), supervisor_yes=0.7)
    members = [Member(provider, "a", "Enfoque: A."), Member(provider, "b", "Enfoque: B.")]
    oracle = LLMForecaster(
        provider, model="a", members=members, supervisor=Supervisor(provider, "a")
    )
    forecast = oracle.forecast(WorldModel().current(), "¿Se firmará?", timedelta(days=30))
    assert SUPERVISOR_VOICE in oracle.last_members
    assert "supervisor" in oracle.last_extras
    assert any("supervisor revisó" in a for a in forecast.assumptions)


def test_si_el_supervisor_falla_la_prevision_sigue():
    class Broken(Supervisor):
        def review(self, *a, **k):
            raise RuntimeError("caído")

    provider = Scripted(member_yes=(0.85, 0.25))
    members = [Member(provider, "a", "Enfoque: A."), Member(provider, "b", "Enfoque: B.")]
    oracle = LLMForecaster(provider, model="a", members=members, supervisor=Broken(provider, "a"))
    forecast = oracle.forecast(WorldModel().current(), "¿Se firmará?", timedelta(days=30))
    assert SUPERVISOR_VOICE not in oracle.last_members
    assert forecast.distribution.outcomes


def test_el_servicio_monta_los_experimentos_y_la_opcion(tmp_path):
    from oraqlo.config import load_config
    from oraqlo.services.core import OraqloService
    from oraqlo.store import Store

    config = load_config(tmp_path / "none.toml", home=tmp_path)
    service = OraqloService(config, Store(tmp_path / "o.db"))
    built = service._experiments(Scripted(), "m", None)
    assert [e.name for e in built] == ["supervisor", "series"]  # «angulos» necesita la web
    config.practice.experiments = ["supervisor", "desconocido"]
    assert len(service._experiments(Scripted(), "m", None)) == 1
    config.practice.experiments = []
    assert service._experiments(Scripted(), "m", None) == []
    assert service.options()["supervisor"] is False
    assert service.set_options({"supervisor": True})["supervisor"] is True
