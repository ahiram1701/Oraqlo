"""La mezcla con el mercado y los pesos en igualdad de condiciones."""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from oraqlo.autopractice import MARKET_SOURCE, market_tag
from oraqlo.evaluate import evaluate, format_report
from oraqlo.forecaster.aggregate import mix
from oraqlo.forecaster.base import Distribution, Forecast
from oraqlo.forecaster.committee import canonical_model, model_weights
from oraqlo.forecaster.llm import LLMForecaster
from oraqlo.llm.base import LLMProvider, LLMResponse
from oraqlo.memory import recalibration
from oraqlo.memory.blend import (
    NEW_SHARE,
    PRIOR_SHARE,
    SHARES,
    learn_share,
    market_share,
    practice_duels,
    temporal,
)
from oraqlo.memory.calibration import CalibrationLedger
from oraqlo.memory.recalibration import Recalibration
from oraqlo.world_model import Observation, WorldModel

NOW = datetime.now(UTC)
WORDS = [a + b for a in "abcdefghijklmnopqrstuvwxyz" for b in "abcdefghij"]


def _add(ledger, fid, question, source, p, created=NOW, actual=None, notes=()):
    ledger.record(
        Forecast(
            id=fid,
            question=question,
            distribution=Distribution(outcomes={"Yes": p, "No": 1 - p}),
            horizon=timedelta(days=2),
            assumptions=list(notes),
            source=source,
            created_at=created,
        )
    )
    if actual:
        ledger.resolve(fid, actual)


def _duel(ledger, i, oraqlo, market, actual, age=10.0, notes=()):
    q = f"{market_tag(str(i))} ¿Pasará {WORDS[i]}?"
    created = NOW - timedelta(days=age)
    _add(ledger, f"o{i}", q, "llm:comite", oraqlo, created, actual, notes)
    _add(ledger, f"m{i}", q, MARKET_SOURCE, market, created, actual)


def _history(n=120, seed=1, oraqlo_good=False):
    """El mercado sabe la probabilidad real; Oraqlo no (o al revés)."""
    rng, ledger = random.Random(seed), CalibrationLedger()
    for i in range(n):
        truth = rng.uniform(0.1, 0.9)
        noise = rng.uniform(0.1, 0.9)
        o, m = (truth, noise) if oraqlo_good else (noise, truth)
        _duel(ledger, i, o, m, "Yes" if rng.random() < truth else "No")
    return ledger


def test_la_cuota_se_aprende_y_se_encoge():
    good_market = learn_share(practice_duels(_history()))
    good_oraqlo = learn_share(practice_duels(_history(oraqlo_good=True)))
    assert good_oraqlo < PRIOR_SHARE < good_market
    assert SHARES[0] < good_oraqlo and good_market < SHARES[-1]  # nunca del todo
    assert learn_share([]) == PRIOR_SHARE
    few = learn_share(practice_duels(_history(6)))
    assert abs(few - PRIOR_SHARE) < abs(good_market - PRIOR_SHARE)
    assert market_share(_history(), "polymarket") == pytest.approx(good_market)
    assert market_share(_history(), "manifold") == NEW_SHARE


def test_los_duelos_contaminados_o_ya_sabidos_no_ensenan():
    ledger = CalibrationLedger()
    _duel(ledger, 0, 0.9, 0.5, "Yes", notes=["Polymarket ~90%"])
    _duel(ledger, 1, 0.5, 0.99, "Yes")  # ya se sabía
    duels = practice_duels(ledger)
    assert [d.clean for d in duels] == [False]
    assert learn_share(duels) == PRIOR_SHARE


def test_la_prueba_temporal_no_mira_el_futuro():
    ledger = _history(40)
    assert temporal(practice_duels(ledger)) == []  # todos se predijeron antes de resolverse
    later = NOW + timedelta(days=1)
    q = f"{market_tag('99')} ¿Pasará {WORDS[99]}?"
    _add(ledger, "o99", q, "llm:comite", 0.3, later, "Yes")
    _add(ledger, "m99", q, MARKET_SOURCE, 0.8, later, "Yes")
    tested = temporal(practice_duels(ledger))
    assert len(tested) == 1
    past = [d for d in practice_duels(ledger) if d.created_at != later]
    assert tested[0][1] == mix(tested[0][0].oraqlo, tested[0][0].market, learn_share(past))


def test_evaluar_ensena_la_mezcla():
    ledger = _history(40)
    for i in range(40, 60):
        created = NOW + timedelta(days=1)
        q = f"{market_tag(str(i))} ¿Pasará {WORDS[i]}?"
        _add(ledger, f"o{i}", q, "llm:comite", 0.4, created, "Yes")
        _add(ledger, f"m{i}", q, MARKET_SOURCE, 0.8, created, "Yes")
    report = evaluate(ledger)
    names = [r["name"] for r in report["blend"]["rows"]]
    assert names == ["Oraqlo", "Mercado (Polymarket)", "Oraqlo + mercado"]
    assert report["blend"]["by_price"][0]["band"] == "75-90%"
    assert "Mezcla con el mercado" in format_report(report)


class Says(LLMProvider):
    def __init__(self, p: float) -> None:
        self.p = p

    def chat(self, messages, model, temperature=0.7, json_mode=False, **kwargs):
        out = {"outcomes": {"sí": self.p, "no": 1 - self.p}, "assumptions": []}
        return LLMResponse(content=json.dumps(out), model=model)


def _finder(p: float):
    voice = SimpleNamespace(
        voice="mercado:polymarket",
        outcomes={"sí": p, "no": 1 - p},
        quote=SimpleNamespace(platform="polymarket"),
        to_dict=lambda: {
            "voice": "mercado:polymarket",
            "platform": "polymarket",
            "outcomes": {"sí": p, "no": 1 - p},
        },
        note=lambda: "Mercado de predicción polymarket: «¿?»",
    )
    return SimpleNamespace(find=lambda *a, **k: voice)


def _ask(model_p: float, market_p: float, share: float):
    oracle = LLMForecaster(
        Says(model_p),
        "m",
        market_finder=_finder(market_p),  # type: ignore[arg-type]
        market_share=lambda platform: share,
        recalibration=Recalibration(a=0.5, n=100),
    )
    world = WorldModel()
    world.apply(Observation(entity_id="e", variable="v", value="1", source="s"))
    return oracle, oracle.forecast(world.current(), "¿Pasará?", timedelta(days=9))


def test_se_mezcla_en_dos_pasos_con_la_cuota():
    oracle, f = _ask(0.3, 0.8, 0.7)
    expected = mix({"sí": 0.3, "no": 0.7}, {"sí": 0.8, "no": 0.2}, 0.7)
    assert f.distribution.outcomes == pytest.approx(expected)  # sin recalibrar encima
    assert oracle.last_members["mercado:polymarket"]["sí"] == pytest.approx(0.8)
    assert any("discrepan en 50%" in a for a in f.assumptions)
    assert any("m 30%, mercado:polymarket 70%" in a for a in f.assumptions)
    assert not any(a.startswith("Recalibrado") for a in f.assumptions)
    _, near = _ask(0.7, 0.8, 0.7)
    assert not any("discrepan" in a for a in near.assumptions)


def test_las_previsiones_con_mercado_no_ensenan_a_recalibrar():
    ledger = CalibrationLedger()
    for i in range(3):
        _add(ledger, f"a{i}", "¿?", "llm:comite:prevision", 0.9, actual="No")
    _add(
        ledger,
        "b",
        "¿?",
        "llm:comite:prevision",
        0.9,
        actual="No",
        notes=["Mercado de predicción polymarket: «x»"],
    )
    assert recalibration.for_model(ledger, "comite").n == 3


def _member(ledger, mid, model, p, actual):
    fid = f"f{mid}::{model}"
    _add(ledger, fid, f"{market_tag(str(mid))} ¿?", f"llm:{model}:miembro", p, actual=actual)


def test_que_te_toquen_las_faciles_no_da_mas_voz():
    ledger = CalibrationLedger()
    for i in range(60):
        easy = i < 30
        # «veterano» responde todas; «nuevo» solo las fáciles, y en ellas acierta MENOS.
        _member(ledger, i, "veterano", 0.95 if easy else 0.5, "Yes")
        _member(ledger, i, "otro", 0.9 if easy else 0.5, "Yes")
        if easy:
            _member(ledger, i, "nuevo", 0.85, "Yes")
    w = model_weights(ledger, ["veterano", "otro", "nuevo"])
    assert w["veterano"] > w["otro"] > w["nuevo"]


def test_el_mismo_modelo_con_otro_nombre_comparte_historial():
    assert {canonical_model(m) for m in ("x-v4:cloud", "x-v4-cloud", "x-v4:1017", "x-v4")} == {
        "x-v4"
    }
    assert canonical_model("gpt-oss:120b") == "gpt-oss:120b"
    assert canonical_model("gpt-oss:120b-cloud") == "gpt-oss:120b"
    ledger = CalibrationLedger()
    for i in range(30):
        _member(ledger, i, "bueno:1017", 0.9, "Yes")
        _member(ledger, i, "malo", 0.4, "Yes")
    w = model_weights(ledger, ["bueno", "malo"])
    assert w["bueno"] > 1 > w["malo"]
