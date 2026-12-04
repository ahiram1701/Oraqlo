"""La corrección de la mezcla con el mercado (memory.correction)."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import timedelta

import pytest

from oraqlo.forecaster.aggregate import mix
from oraqlo.forecaster.llm import LLMForecaster
from oraqlo.memory.blend import mix_correction, practice_duels
from oraqlo.memory.correction import MIN_GROUPS, Correction, fit_correction
from oraqlo.world_model import Observation, WorldModel
from test_mezcla import Says, _duel, _finder


@dataclass
class Case:
    oraqlo: dict[str, float]
    market: dict[str, float]
    actual: str
    template: str


def _cases(n: int, sharpen: float, seed: int = 3) -> list[Case]:
    """Casos donde la verdad es MÁS extrema que lo que se dijo (`sharpen` > 1)."""
    rng = random.Random(seed)
    out = []
    for i in range(n):
        said = rng.uniform(0.15, 0.85)
        x = math.log(said / (1 - said)) * sharpen
        truth = 1 / (1 + math.exp(-x))
        actual = "Yes" if rng.random() < truth else "No"
        out.append(
            Case({"Yes": said, "No": 1 - said}, {"Yes": said, "No": 1 - said}, actual, f"g{i}")
        )
    return out


def test_con_poco_historial_no_corrige():
    c = fit_correction(_cases(MIN_GROUPS - 1, sharpen=3.0))
    assert not c.active and c.a == 1.0
    assert c.apply({"Yes": 0.7, "No": 0.3}) == {"Yes": 0.7, "No": 0.3}


def test_aprende_a_concentrar_una_mezcla_timida():
    c = fit_correction(_cases(400, sharpen=2.0))
    assert c.active and c.a > 1.2
    assert c.brier_after < c.brier_before
    out = c.apply({"Yes": 0.7, "No": 0.3})
    assert out["Yes"] > 0.7 and out["Yes"] + out["No"] == pytest.approx(1.0)
    assert "concentra" in c.describe() and f"a={c.a:.2f}" in c.note()


def test_si_ya_esta_bien_calibrado_no_toca():
    c = fit_correction(_cases(400, sharpen=1.0))
    assert c.a == pytest.approx(1.0, abs=0.15)


def test_preguntas_casi_iguales_cuentan_como_un_grupo():
    cases = _cases(400, sharpen=2.0)
    for c in cases:
        c.template = f"g{int(c.template[1:]) % 5}"  # solo 5 plantillas distintas
    assert not fit_correction(cases).active


def test_mas_de_dos_escenarios_no_se_tocan():
    three = {"a": 0.5, "b": 0.3, "c": 0.2}
    assert Correction(a=1.5, n=100, groups=50).apply(three) == three


def test_es_simetrica_en_el_orden_de_los_escenarios():
    c = Correction(a=1.5, n=100, groups=50)
    one = c.apply({"Yes": 0.7, "No": 0.3})
    other = c.apply({"No": 0.3, "Yes": 0.7})
    assert one == pytest.approx(other)


def test_se_aprende_de_los_duelos_de_la_practica():
    from oraqlo.memory.calibration import CalibrationLedger

    ledger = CalibrationLedger()
    for i, case in enumerate(_cases(150, sharpen=2.5, seed=11)):
        p = case.oraqlo["Yes"]
        _duel(ledger, i, p, p, case.actual)
    assert len(practice_duels(ledger)) == 150
    c = mix_correction(ledger, "polymarket", share=0.7)
    assert c.active and c.a > 1.0


def _ask(correction: Correction | None):
    oracle = LLMForecaster(
        Says(0.6),
        "m",
        market_finder=_finder(0.7),  # type: ignore[arg-type]
        market_share=lambda platform: 0.7,
        mix_correction=lambda platform, share: correction,
    )
    world = WorldModel()
    world.apply(Observation(entity_id="e", variable="v", value="1", source="s"))
    return oracle.forecast(world.current(), "¿Pasará?", timedelta(days=9))


def test_preguntar_con_mercado_aplica_la_correccion():
    plain = mix({"sí": 0.6, "no": 0.4}, {"sí": 0.7, "no": 0.3}, 0.7)
    f = _ask(Correction(a=1.5, n=100, groups=50))
    assert f.distribution.outcomes["sí"] > plain["sí"]
    assert any(a.startswith("Mezcla corregida") for a in f.assumptions)
    untouched = _ask(Correction(n=10, groups=5))
    assert untouched.distribution.outcomes == pytest.approx(plain)
    assert not any(a.startswith("Mezcla corregida") for a in untouched.assumptions)
