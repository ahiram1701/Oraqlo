"""El duelo a ciegas, su margen y la variedad de preguntas."""

from __future__ import annotations

import random
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest

from oraqlo.autopractice import MARKET_SOURCE, choose_markets, duels, market_tag, recent_templates
from oraqlo.blind import BLIND_DOMAINS, contaminated, redact
from oraqlo.evaluate import _loo_groups
from oraqlo.forecaster.aggregate import clamp, power
from oraqlo.forecaster.base import Distribution, Forecast
from oraqlo.llm.websearch import SearchResult
from oraqlo.memory.calibration import CalibrationLedger, multiclass_brier
from oraqlo.memory.clusters import mean_interval, template_key
from oraqlo.memory.recalibration import fit
from oraqlo.research import Researcher
from test_api import env  # noqa: F401  (fixture compartida)
from test_comite import _market


def _forecast(question="[polymarket:1] ¿?", assumptions=(), source="llm:m", fid="f"):
    return Forecast(
        id=fid,
        question=question,
        distribution=Distribution(outcomes={"Yes": 0.6, "No": 0.4}),
        horizon=timedelta(days=3),
        assumptions=list(assumptions),
        source=source,
        created_at=datetime.now(UTC),
    )


def test_redact_quita_solo_las_frases_del_rival():
    text = "BTC cotiza a 88.000 $. Kalshi da un 24%. Las casas de apuestas pagan 2,1."
    assert redact(text) == "BTC cotiza a 88.000 $. Las casas de apuestas pagan 2,1."
    assert redact("Prediction markets say 80%\nEl IPC subió") == "El IPC subió"
    assert redact("Sin nada raro.\nIgual.") == "Sin nada raro.\nIgual."


def test_marca_las_previsiones_que_citan_un_mercado():
    assert contaminated(_forecast(assumptions=["Se pondera Polymarket (23%) y la volatilidad."]))
    assert contaminated(_forecast(assumptions=["Los mercados de predicción dan 80%."]))
    assert not contaminated(_forecast(assumptions=["Las cuotas de apuestas dan 1,5."]))
    # La nota del comité nombra la voz del mercado: la pone Oraqlo, no el modelo.
    assert not contaminated(_forecast(assumptions=["Comité de 2 voces (mercado:polymarket 50%)."]))


def test_la_investigacion_de_practica_va_a_ciegas():
    class Web:
        def search(self, query, max_results=5):
            return [
                SearchResult("Precio", "https://kalshi.com/x", "24%"),
                SearchResult("Noticia", "https://ej.com", "Sube un 2%. Polymarket da 80%."),
            ]

        def fetch(self, url):
            return "Dato útil. Metaculus dice 70%."

    seen: list[str] = []
    r = Researcher(Web(), None, "m", exclude_domains=BLIND_DOMAINS, redact=redact)  # type: ignore[arg-type]
    answers = iter(
        [
            {"queries": ["q"]},
            {"action": "fetch", "urls": ["https://ej.com"]},
            {"action": "synthesize"},
            {
                "facts": [
                    {"text": "Sube un 2%.", "source": "https://ej.com"},
                    {"text": "Polymarket da 80%.", "source": "https://ej.com"},
                ]
            },
        ]
    )

    def chat(system, user, temperature):
        seen.append(user)
        return next(answers)

    r._chat_json = chat  # type: ignore[method-assign]
    brief = r.investigate("¿Sube?", timedelta(days=3))
    assert [f.text for f in brief.facts] == ["Sube un 2%."]
    assert "Dato útil" in seen[-1]
    assert not any(w in " ".join(seen).lower() for w in ("polymarket", "kalshi", "metaculus"))


def test_plantillas():
    a = template_key("[polymarket:1] Will Bitcoin be above $88,000 on November 14?")
    assert a == template_key("[polymarket:2] Will Bitcoin be above $90,500.50 on Dec 3rd?")
    assert a != template_key("Will Ethereum be above $88,000 on November 14?")
    assert template_key("¿Lloverá el 3 de mayo?") == template_key("¿Lloverá el 12 de junio?")


def test_el_margen_cuenta_grupos_y_es_reproducible():
    rng = random.Random(1)
    base = [rng.gauss(0.05, 0.2) for _ in range(40)]
    loose = mean_interval(base * 5, [str(i) for i in range(200)])
    tight = mean_interval(base * 5, [str(i % 40) for i in range(200)])
    assert loose and tight
    # Las mismas 40 repetidas 5 veces no son 200 casos: el margen es más ancho.
    assert tight[1] - tight[0] > 1.5 * (loose[1] - loose[0])
    assert tight == mean_interval(base * 5, [str(i % 40) for i in range(200)])
    assert mean_interval([0.1, 0.2], ["a", "a"]) is None


def test_duelos_con_margen_y_sin_las_contaminadas():
    ledger = CalibrationLedger()
    for i, (note, word) in enumerate([("Kalshi 24%", "uno"), ("nada", "dos"), ("nada", "tres")]):
        q = f"{market_tag(str(i))} ¿Pasará {word}?"
        ledger.record(_forecast(q, [note], fid=f"o{i}"))
        ledger.record(_forecast(q, [], MARKET_SOURCE, f"m{i}"))
        ledger.resolve(f"o{i}", "Yes")
        ledger.resolve(f"m{i}", "Yes")
    d = duels(ledger)
    s = d["summary"]
    assert (s["resolved"], s["contaminated"], s["clean"]["resolved"], s["clusters"]) == (3, 1, 2, 3)
    assert s["diff"] == pytest.approx(0.0) and s["diff_low"] is not None
    assert sorted(i["contaminated"] for i in d["items"]) == [False, False, True]


def test_no_repite_la_misma_plantilla_toda_la_semana():
    ledger = CalibrationLedger()
    for i in range(3):
        q = f"{market_tag(str(i))} Will Bitcoin be above ${80 + i},000 on November {i + 1}?"
        ledger.record(_forecast(q, fid=f"o{i}"))
        ledger.record(_forecast(q, source=MARKET_SOURCE, fid=f"m{i}"))  # no cuenta doble
    recent = recent_templates(ledger)
    assert list(recent.values()) == [3]

    btc = _market("10", event="a")
    btc.question, btc.volume_24h = "Will Bitcoin be above $95,000 on November 20?", 9e9
    other = _market("11", event="b")
    other.question = "Will it rain in Madrid?"
    assert [m.id for m in choose_markets([btc, other], 1, recent)] == ["11"]
    assert [m.id for m in choose_markets([btc, other], 1)] == ["10"]
    # Si no hay otra cosa, no se queda sin práctica.
    assert [m.id for m in choose_markets([btc], 1, recent)] == ["10"]
    assert recent == Counter({template_key(btc.question): 3})  # no se modifica lo recibido


def test_evaluar_por_grupos_da_lo_mismo_que_reajustar_en_cada_caso():
    rng = random.Random(5)
    pairs, groups = [], []
    for i in range(45):
        p = rng.uniform(0.55, 0.95)
        sure = i % 3 == 0  # un grupo sobreconfiado y otro no
        hit = rng.random() < (0.55 if sure else p)
        pairs.append(({"a": p, "b": 1 - p}, "a" if hit else "b"))
        groups.append("x" if sure else "y")
    slow = []
    for i, (outcomes, actual) in enumerate(pairs):
        recal = fit(pairs[:i] + pairs[i + 1 :], groups[:i] + groups[i + 1 :])
        slow.append(multiclass_brier(clamp(power(outcomes, recal.factor(groups[i]))), actual))
    assert _loo_groups(pairs, groups) == pytest.approx(slow)


def test_api_de_evaluar_se_calcula_una_vez_por_version(env, monkeypatch):  # noqa: F811
    client, service, _app, _ = env
    calls = []

    def fake(ledger):
        calls.append(ledger.version)
        return {"n": len(calls), "models": [], "committee": None, "market": None}

    monkeypatch.setattr("oraqlo.evaluate.evaluate", fake)
    assert client.get("/api/evaluate").json()["n"] == 1
    assert client.get("/api/evaluate").json()["n"] == 1
    service.store.ledger.record(_forecast(fid="nueva"))
    assert client.get("/api/evaluate").json()["n"] == 2


def test_preguntar_tambien_investiga_a_ciegas(env, monkeypatch):  # noqa: F811
    """El mercado entra como voz con su cuota: si el comité leyera su precio en las
    noticias, contaría dos veces. Toda investigación de «Preguntar» va a ciegas."""
    from oraqlo.research import ResearchBrief
    from oraqlo.services import core

    _client, service, _app, _fake = env
    built: list[dict] = []

    class Spy:
        def __init__(self, web, provider, model, **kwargs):
            built.append(kwargs)

        def investigate(self, *a, **k):
            return ResearchBrief(facts=[], queries=[])

        def clarify(self, *a, **k):
            return []

    class Web:
        def is_available(self):
            return True

    monkeypatch.setattr(core, "Researcher", Spy)
    monkeypatch.setattr(core, "OllamaWebClient", Web)
    service.gather("binary", "¿Lloverá?", 7, research=True, ask_user=True)
    assert len(built) == 2  # investigar y decidir si preguntar al usuario
    for kwargs in built:
        assert kwargs["exclude_domains"] == BLIND_DOMAINS
        assert kwargs["redact"] is redact
