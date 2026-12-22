"""Vigilancia: escenarios que se conservan, avisos con sentido y plazos cortos."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from oraqlo.forecaster import numeric
from oraqlo.services.watch import Watch, moved
from test_api import env  # noqa: F401  (fixture compartida)
from test_vigilancia import _make_due, vigia  # noqa: F401  (fixture compartida)


def test_al_actualizar_se_conservan_los_escenarios(vigia):
    """Antes el modelo se inventaba escenarios nuevos y un cambio de nombre parecía un
    vuelco de 80 puntos."""
    _, service, state = vigia
    first = service.ask_forecast("¿Sube la bolsa?", 60, research=False)["forecast"]["id"]
    _make_due(service, first)
    state["outcomes"] = {"al alza": 0.7, "a la baja": 0.3}
    out = service.watch_run()
    assert out["alerts"] == [] and out["updated"] == []
    assert "escenarios" in out["errors"][0]
    assert service.watches.get(first).chain == [first]

    _make_due(service, first)
    state["facts"] = ["Otra novedad"]
    state["outcomes"] = {"Sube": 0.7, "BAJA": 0.3}  # las mismas, escritas de otra forma
    service.watch_run()
    latest = service.watches.get(first).latest
    new = next(f for f in service.store.ledger.open_forecasts if f.id == latest)
    assert latest != first and set(new.distribution.outcomes) == {"sube", "baja"}


def test_al_actualizar_una_de_cantidad_se_conservan_los_intervalos(vigia):
    _, service, state = vigia
    state["outcomes"] = {"menos de 10": 0.4, "10 o más": 0.6}
    first = service.ask_forecast("¿Cuántos?", 60, research=False)["forecast"]["id"]
    old = next(f for f in service.store.ledger.open_forecasts if f.id == first)
    bins: numeric.Bins = {"menos de 10": (None, 10.0), "10 o más": (10.0, None)}
    old.assumptions.append(numeric.note("goles", bins))
    _make_due(service, first)
    service.watch_run()
    latest = service.watches.get(first).latest
    new = next(f for f in service.store.ledger.open_forecasts if f.id == latest)
    assert latest != first and numeric.bins_of(new) == ("goles", bins)


def test_moved_no_compara_escenarios_distintos():
    assert moved({"a": 0.8, "b": 0.2}, {"x": 0.8, "y": 0.2}) == 0.0
    assert moved({"Sí": 0.8, "no": 0.2}, {"sí ": 0.6, "No": 0.4}) == pytest.approx(0.2)


def test_avisa_por_lo_acumulado_desde_el_ultimo_aviso(vigia, monkeypatch):
    _, service, state = vigia
    # Sin suavizado por falta de datos: la cifra es la que dice el modelo.
    monkeypatch.setattr("oraqlo.forecaster.llm.temper_without_data", lambda o, b=None: o)
    state["triggered"] = []
    first = service.ask_forecast("¿Sube la bolsa?", 60, research=False)["forecast"]["id"]
    service.set_options({"watch_daily_budget": 50, "watch_min_gap_hours": 0})
    p0 = service.watches.get(first).baseline["sube"]
    alerts = []
    for i in range(1, 7):  # de 4 en 4 puntos: ningún paso llega a 10
        state["facts"] = [f"Novedad {i}"]
        state["outcomes"] = {"sube": p0 - 0.04 * i, "baja": 1 - p0 + 0.04 * i}
        _make_due(service, first)
        alerts.append(len(service.watch_run()["alerts"]))
    assert alerts == [0, 0, 1, 0, 0, 1]


def test_replanificar_se_avisa_una_vez(vigia, monkeypatch):
    from oraqlo.goaltrack import CheckIn, GoalTracker, TrackedGoal

    _, service, state = vigia
    state["triggered"] = []
    service.store.goals.add(
        TrackedGoal(
            id="g1",
            goal="Meta",
            created_at=datetime.now(UTC).isoformat(),
            deadline=(datetime.now(UTC) + timedelta(days=100)).date().isoformat(),
            summary="plan",
            steps=[],
            milestones=[],
            initial_p=0.43,
        )
    )
    service.watches.save(
        Watch("f", "Meta", 100, datetime.now(UTC).isoformat(), ["f"], kind="goal", goal_id="g1")
    )
    steps = iter([(0.40, True), (0.38, True), (0.36, True), (0.30, True)])

    def check_in(self, goal_id, note):
        p, replan = next(steps)
        c = CheckIn(datetime.now(UTC).isoformat(), note, p, "", replan)
        goal = self.store.get(goal_id)
        goal.checkins.append(c)
        self.store.update(goal)
        return c

    monkeypatch.setattr(GoalTracker, "check_in", check_in)
    service.set_options({"watch_min_gap_hours": 0})
    alerts, moves = [], []
    for i in range(4):
        state["facts"] = [f"Novedad {i}"]
        _make_due(service, "f")
        out = service.watch_run()
        alerts.append(len(out["alerts"]))
        moves.append(out["updated"][0]["moved"])
    # Al recomendarlo por primera vez y al caer 10 puntos desde entonces; no a diario.
    assert alerts == [1, 0, 0, 1]
    assert moves == pytest.approx([0.03, 0.02, 0.02, 0.06])


def test_un_plazo_corto_se_revisa_antes_de_vencer():
    now = datetime.now(UTC)
    w = Watch("f", "¿?", 1.0, (now - timedelta(hours=9)).isoformat(), ["f"])
    assert w.due(now, timedelta(hours=24))
    w.created_at = (now - timedelta(hours=5)).isoformat()
    assert not w.due(now, timedelta(hours=24))
    long = Watch("f", "¿?", 60.0, (now - timedelta(hours=23)).isoformat(), ["f"])
    assert not long.due(now, timedelta(hours=24))
    saved = {k: v for k, v in w.to_dict().items() if k != "alerted"}
    assert Watch.from_dict(saved).alerted is None  # guardada por una versión anterior
