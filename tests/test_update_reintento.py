"""El actualizador: un error no sobrevive a una comprobación buena y la falta de red
se reintenta a los 15 minutos, no en el siguiente ciclo de 6 h."""

from __future__ import annotations

import time
import urllib.error
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from oraqlo.api import app as app_module
from oraqlo.api.app import create_app
from oraqlo.config import load_config
from oraqlo.services.core import OraqloService
from oraqlo.services.scheduler import RETRY_AFTER
from oraqlo.store import Store
from oraqlo.updater import UpdateError, UpdateNetworkError, UpdateResult, _download

T0 = datetime(2026, 12, 22, 21, 0, tzinfo=UTC)
SIN_RED = "Sin conexión con GitHub: getaddrinfo failed"


@pytest.fixture
def managed(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "is_managed", lambda layout: True)
    config = load_config(tmp_path / "none.toml", home=tmp_path)
    service = OraqloService(config, Store(config.db_path))
    app = create_app(service, background=False)
    sched = app.state.scheduler
    sched.tasks = {"updates": sched.tasks["updates"]}  # solo la tarea que se prueba
    with TestClient(app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1") as client:
        yield app, client, service.store.settings


def _check(app, monkeypatch, result):
    def check():
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(app.state.updater, "check", check)


def _wait(settings, status):
    for _ in range(200):
        last = settings.get("update.last_result") or {}
        if last.get("status") == status:
            return last
        time.sleep(0.01)
    raise AssertionError(f"no llegó a {status}: {last}")


def test_sin_red_reintenta_a_los_15_minutos_y_al_recuperarse_borra_el_error(managed, monkeypatch):
    app, client, _settings = managed
    sched = app.state.scheduler
    _check(app, monkeypatch, UpdateNetworkError(SIN_RED))
    assert sched.tick(T0) == []
    last = client.get("/api/health").json()["update"]["last_result"]
    assert last["status"] == "error" and last["detail"] == SIN_RED
    assert datetime.fromisoformat(last["at"]).tzinfo is not None
    assert "updates" in sched.errors()
    assert sched.next_run("updates") == T0 + RETRY_AFTER

    _check(app, monkeypatch, UpdateResult("up-to-date", "Al día.", "0.0.1"))
    assert sched.tick(T0 + RETRY_AFTER) == ["updates"]
    last = client.get("/api/health").json()["update"]["last_result"]
    assert last["status"] == "up-to-date" and last["at"]
    assert sched.errors() == {}
    assert sched.next_run("updates") == T0 + RETRY_AFTER + timedelta(hours=6)


def test_el_boton_responde_el_error_sin_fallar_y_luego_lo_borra(managed, monkeypatch):
    app, client, settings = managed
    _check(app, monkeypatch, UpdateNetworkError(SIN_RED))
    r = client.post("/api/update/check")
    assert r.status_code == 200 and r.json() == {"status": "error", "detail": SIN_RED}
    _check(app, monkeypatch, UpdateResult("up-to-date", "Al día.", "0.0.1"))
    client.post("/api/update/check")
    assert settings.get("update.last_result")["status"] == "up-to-date"


@pytest.mark.parametrize(
    ("error", "pronto"),
    [(UpdateNetworkError("sin red"), True), (UpdateError("hash distinto"), False)],
)
def test_solo_la_falta_de_red_al_descargar_adelanta_el_reintento(
    managed, monkeypatch, error, pronto
):
    app, _, settings = managed
    sched = app.state.scheduler
    _check(app, monkeypatch, UpdateResult("available", "Hay 99.0.0.", "99.0.0"))

    def stage(managed=None):
        raise error

    monkeypatch.setattr(app.state.updater, "stage", stage)
    now = datetime.now(UTC)
    sched.tick(now)
    assert _wait(settings, "error")["detail"] == str(error)
    for _ in range(200):  # el reintento se apunta justo después del resultado
        if not pronto or sched.next_run("updates") < now + timedelta(hours=1):
            break
        time.sleep(0.01)
    wait = sched.next_run("updates") - now
    assert (wait < timedelta(hours=1)) is pronto


def _diagnostico(client, monkeypatch):
    monkeypatch.setattr(app_module, "run_checks", lambda *a, **k: [])
    return client.get("/api/doctor").json()["checks"]


def test_diagnostico_explica_la_espera_si_falla_la_instalacion(managed, monkeypatch):
    app, client, settings = managed
    _check(app, monkeypatch, UpdateResult("available", "Hay 99.0.0.", "99.0.0"))

    def stage(managed=None):
        raise UpdateError("Falló la instalación de dependencias de 99.0.0: sin red")

    monkeypatch.setattr(app.state.updater, "stage", stage)
    app.state.scheduler.tick(datetime.now(UTC))
    last = _wait(settings, "error")
    (check,) = _diagnostico(client, monkeypatch)
    assert check["name"] == "Actualizaciones" and not check["ok"]
    assert "instalación de dependencias" in check["detail"] and check["at"] == last["at"]
    assert "cada 6 h" in check["fix"]


def test_diagnostico_no_repite_el_fallo_que_ya_se_reintenta_pronto(managed, monkeypatch):
    app, client, _ = managed
    _check(app, monkeypatch, UpdateNetworkError(SIN_RED))
    app.state.scheduler.tick(T0)
    (check,) = _diagnostico(client, monkeypatch)
    assert check["fix"] == "Se reintenta sola en unos minutos."


def test_descargar_distingue_falta_de_red_de_un_error_de_github(tmp_path, monkeypatch):
    def fail(exc):
        def urlopen(*a, **k):
            raise exc

        monkeypatch.setattr("urllib.request.urlopen", urlopen)

    fail(urllib.error.URLError("getaddrinfo failed"))
    with pytest.raises(UpdateNetworkError):
        _download("https://x/y", tmp_path / "y")
    fail(urllib.error.HTTPError("https://x/y", 404, "no", None, None))  # type: ignore[arg-type]
    with pytest.raises(UpdateError) as info:
        _download("https://x/y", tmp_path / "y")
    assert not isinstance(info.value, UpdateNetworkError)
