"""El sesgo de Platt en las binarias de sí/no: solo si el historial lo pide."""

from __future__ import annotations

import random
from datetime import timedelta

from oraqlo.forecaster.base import Distribution, Forecast
from oraqlo.memory.recalibration import Recalibration, fit, raw_of, shift, yes_label


def _yes_heavy(n=120, seed=3):
    """El modelo dice «sí» con 60-80%, pero el «sí» pasa solo un 40% de las veces."""
    rng = random.Random(seed)
    pairs = []
    for _ in range(n):
        p = rng.uniform(0.6, 0.8)
        pairs.append(({"Yes": p, "No": 1 - p}, "Yes" if rng.random() < 0.4 else "No"))
    return pairs


def test_aprende_el_sesgo_hacia_el_si():
    recal = fit(_yes_heavy())
    assert recal.b < 0 and recal.b_n == 120
    assert recal.brier_after < recal.brier_before
    out = recal.apply({"Yes": 0.7, "No": 0.3}, "practica·binaria·corto")
    assert out["Yes"] < 0.7
    assert "sí" in recal.describe()


def test_sin_sesgo_real_no_lo_inventa():
    rng = random.Random(5)
    pairs = []
    for _ in range(120):
        p = rng.uniform(0.2, 0.8)
        pairs.append(({"Yes": p, "No": 1 - p}, "Yes" if rng.random() < p else "No"))
    assert fit(pairs).b == 0.0


def test_solo_en_binarias_de_si_o_no():
    assert yes_label({"Yes": 0.6, "No": 0.4}) == "Yes"
    assert yes_label({"Sí": 0.6, "No": 0.4}) == "Sí"
    assert yes_label({"Madrid": 0.6, "Barça": 0.4}) is None
    assert yes_label({"Yes": 0.5, "No": 0.3, "Tal vez": 0.2}) is None
    recal = Recalibration(a=1.0, n=50, b=-0.5, b_n=50)
    other = {"Madrid": 0.6, "Barça": 0.4}
    assert recal.apply(other) == other
    assert not recal.active_for("prevision·multiple·corto")
    assert recal.active_for("practica·binaria·corto")


def test_se_deshace_para_volver_a_aprender():
    recal = Recalibration(a=1.2, n=50, b=-0.4, b_n=50)
    group = "practica·binaria·corto"
    raw = {"Yes": 0.7, "No": 0.3}
    done = recal.apply(raw, group)
    forecast = Forecast(
        id="f",
        question="¿?",
        distribution=Distribution(outcomes=done),
        horizon=timedelta(days=3),
        assumptions=[recal.note(group)],
    )
    assert "sesgo b=-0.40" in recal.note(group)
    back = raw_of(forecast)
    assert abs(back["Yes"] - 0.7) < 1e-9
    assert shift({"Yes": 0.5, "No": 0.5}, 0.0) == {"Yes": 0.5, "No": 0.5}
