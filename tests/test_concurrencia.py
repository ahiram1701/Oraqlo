"""Concurrencia y fallos a medias: lo que un trabajo largo no puede pisar ni romper.

Cada test reproduce un caso real: dos hilos a la vez sobre la misma conexión, un trabajo
que tarda minutos mientras el usuario cambia algo, una BD que falla al apuntar un error.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from oraqlo.services.scheduler import PeriodicTask, Scheduler
from oraqlo.store.db import Database
from oraqlo.store.settings import SettingsStore
from test_api import env  # noqa: F401  (fixture compartida)
from test_vigilancia import _make_due, vigia  # noqa: F401


def _hammer(n_threads: int, fn) -> list[BaseException]:
    """Lanza `fn` en varios hilos a la vez (salen juntos de la barrera)."""
    barrier = threading.Barrier(n_threads)
    errors: list[BaseException] = []

    def run() -> None:
        barrier.wait()
        try:
            fn()
        except BaseException as e:  # se informa en el assert
            errors.append(e)

    threads = [threading.Thread(target=run) for _ in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return errors


# ── base de datos ─────────────────────────────────────────────────────────


def test_version_desde_muchos_hilos_no_falla(tmp_path):
    """Los 500 de /api/health: varios hilos leyendo `user_version` a la vez."""
    db = Database(tmp_path / "o.db")
    expected = db.version
    seen: list[int] = []

    def read() -> None:
        for _ in range(300):
            seen.append(db.version)

    assert _hammer(8, read) == []
    assert set(seen) == {expected}


def test_tx_no_tapa_el_error_si_sqlite_ya_deshizo(tmp_path):
    db = Database(tmp_path / "o.db")
    with pytest.raises(ValueError, match="el de verdad"), db.tx() as conn:
        conn.execute("ROLLBACK")  # como hace SQLite solo ante ciertos errores
        raise ValueError("el de verdad")
    # Y la conexión sigue sirviendo para escribir.
    SettingsStore(db).set("k", 1)
    assert SettingsStore(db).get("k") == 1


def test_tx_si_falla_el_commit_no_deja_la_transaccion_abierta(tmp_path):
    db = Database(tmp_path / "o.db")
    db.conn.execute("CREATE TABLE padre (id INTEGER PRIMARY KEY)")
    db.conn.execute(
        "CREATE TABLE hijo (p INTEGER REFERENCES padre(id) DEFERRABLE INITIALLY DEFERRED)"
    )
    with pytest.raises(sqlite3.IntegrityError), db.tx() as conn:
        conn.execute("INSERT INTO hijo (p) VALUES (99)")  # falla al hacer COMMIT
    assert not db.conn.in_transaction
    SettingsStore(db).set("sigue", True)  # antes: «cannot start a transaction within...»
    assert SettingsStore(db).get("sigue") is True


def test_settings_update_no_pierde_incrementos(tmp_path):
    settings = SettingsStore(Database(tmp_path / "o.db"))

    def bump() -> None:
        for _ in range(50):
            settings.update("n", lambda v: (v or 0) + 1)

    assert _hammer(8, bump) == []
    assert settings.get("n") == 400


# ── vigilancia: el trabajo no pisa al usuario ─────────────────────────────


def _during_research(service, monkeypatch, action):
    """Ejecuta `action` mientras la vigilancia investiga (lo que tarda minutos)."""
    original = service.research

    def research(*args, **kwargs):
        action()
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "research", research)


def test_resolver_mientras_se_vigila_no_reabre_la_prediccion(vigia, monkeypatch):  # noqa: F811
    _, service, state = vigia
    first = service.ask_forecast("¿Sube?", 60, research=False)["forecast"]["id"]
    _make_due(service, first)
    state["outcomes"] = {"sube": 0.2, "baja": 0.8}
    _during_research(service, monkeypatch, lambda: service.resolve(first, "baja"))
    out = service.watch_run()
    assert out["updated"] == []
    assert not service.store.ledger.open_forecasts  # nada nuevo abierto
    w = service.watches.get(first)
    assert w.enabled is False and w.chain == [first]


def test_resolver_mientras_el_oraculo_piensa_no_reabre(vigia, monkeypatch):  # noqa: F811
    _, service, state = vigia
    first = service.ask_forecast("¿Sube?", 60, research=False)["forecast"]["id"]
    _make_due(service, first)
    state["outcomes"] = {"sube": 0.2, "baja": 0.8}

    def explain_and_resolve(provider, model, question, forecast):
        service.resolve(first, "baja")
        return forecast

    monkeypatch.setattr("oraqlo.services.core.explain", explain_and_resolve)
    out = service.watch_run()
    assert out["updated"] == []
    assert not service.store.ledger.open_forecasts
    assert service.watches.get(first).enabled is False


def test_descartar_mientras_se_vigila_no_resucita_la_vigilancia(vigia, monkeypatch):  # noqa: F811
    _, service, _ = vigia
    first = service.ask_forecast("¿Sube?", 60, research=False)["forecast"]["id"]
    _make_due(service, first)
    _during_research(service, monkeypatch, lambda: service.discard(first))
    service.watch_run()
    assert service.watches.get(first) is None
    assert first not in service.watches.roots()


def test_apagar_mientras_se_vigila_sigue_apagada(vigia, monkeypatch):  # noqa: F811
    _, service, state = vigia
    first = service.ask_forecast("¿Sube?", 60, research=False)["forecast"]["id"]
    _make_due(service, first)
    state["outcomes"] = {"sube": 0.2, "baja": 0.8}
    _during_research(service, monkeypatch, lambda: service.set_watch(first, False))
    out = service.watch_run()
    assert out["updated"] == []  # apagada: no se re-predice
    assert service.watches.get(first).enabled is False


def test_apagar_lo_que_no_se_vigilaba_no_llama_al_modelo(vigia):  # noqa: F811
    _, service, _ = vigia
    service.set_options({"watch": False})
    fid = service.ask_forecast("¿Sube?", 60, research=False)["forecast"]["id"]
    assert service.watches.find(fid) is None
    calls = service.registry.get("x").calls
    assert service.set_watch(fid, False) is None
    assert service.registry.get("x").calls == calls
    with pytest.raises(ValueError, match="apagada"):
        service.set_watch(fid, True)


def test_indice_de_vigilancias_sin_perdidas(vigia):  # noqa: F811
    _, service, _ = vigia
    from oraqlo.services.watch import Watch

    counter = iter(range(8))
    lock = threading.Lock()

    def save() -> None:
        with lock:
            i = next(counter)
        service.watches.save(
            Watch(
                root=f"r{i}", question="?", horizon_days=1, created_at="2026-01-01", chain=[f"r{i}"]
            )
        )

    assert _hammer(8, save) == []
    assert sorted(service.watches.roots()) == sorted(f"r{i}" for i in range(8))


# ── objetivos ─────────────────────────────────────────────────────────────


def test_un_checkin_tardio_no_resucita_un_objetivo_borrado(env):  # noqa: F811
    from oraqlo.goaltrack import GoalTracker
    from test_goaltrack import _plan

    _client, service, *_ = env
    tracked = GoalTracker(service.store.goals, service.store.ledger).track(_plan())
    stale = service.store.goals.get(tracked.id)
    service.store.goals.delete(tracked.id)
    with pytest.raises(KeyError):
        service.store.goals.update(stale)
    assert service.store.db.query("SELECT id FROM goals") == []
    assert all(g.id != tracked.id for g in service.store.goals.list_all())


def test_hito_inexistente_es_422_no_500(env):  # noqa: F811
    from oraqlo.goaltrack import GoalTracker
    from test_goaltrack import _plan

    client, service, *_ = env
    tracked = GoalTracker(service.store.goals, service.store.ledger).track(_plan())
    r = client.put(f"/api/goals/{tracked.id}/milestones/99", json={"status": "cumplido"})
    assert r.status_code == 422


# ── trabajos ──────────────────────────────────────────────────────────────


def test_submit_unique_solo_lanza_una_pasada(env):  # noqa: F811
    _client, _service, app, _ = env
    runner = app.state.runner
    release = threading.Event()
    runner.handlers["practice"] = lambda emit: (release.wait(5), {"kind": "practice"})[1]
    ids: list[str | None] = []
    try:
        assert _hammer(6, lambda: ids.append(runner.submit_unique("practice"))) == []
        assert len([i for i in ids if i]) == 1
        assert runner.active("practice") == 1
    finally:
        release.set()


def test_pasada_manual_doble_da_409(env):  # noqa: F811
    client, _service, app, _ = env
    release = threading.Event()
    app.state.runner.handlers["practice"] = lambda emit: (release.wait(5), {})[1]
    try:
        assert client.post("/api/practice/run").status_code == 202
        assert client.post("/api/practice/run").status_code == 409
    finally:
        release.set()


def test_job_acaba_aunque_no_se_pueda_guardar_el_evento_de_error(env, monkeypatch):  # noqa: F811
    from test_api import wait_job

    client, _service, app, _ = env
    runner = app.state.runner

    def boom(emit):
        raise RuntimeError("falló el análisis")

    runner.handlers["practice"] = boom
    original = runner._emit

    def emit(job_id, kind, data):
        if kind == "error":
            raise sqlite3.OperationalError("database is locked")
        return original(job_id, kind, data)

    monkeypatch.setattr(runner, "_emit", emit)
    job = wait_job(client, runner.submit("practice"))
    assert job["status"] == "failed" and "falló el análisis" in job["error"]
    assert runner.active() == 0


def test_job_con_resultado_que_no_es_dict(env):  # noqa: F811
    from test_api import wait_job

    client, _service, app, _ = env
    app.state.runner.handlers["practice"] = lambda emit: ["no", "es", "un", "dict"]
    job = wait_job(client, app.state.runner.submit("practice"))
    assert job["status"] == "done" and job["run_id"] is None


def test_limite_de_jobs_acotado(env):  # noqa: F811
    client, *_ = env
    assert client.get("/api/jobs?limit=-1").status_code == 422
    assert client.get("/api/jobs?limit=5").status_code == 200


# ── planificador y lanzador ───────────────────────────────────────────────


def test_el_planificador_sobrevive_a_un_fallo_al_apuntar_el_error(tmp_path, monkeypatch):
    settings = SettingsStore(Database(tmp_path / "o.db"))
    scheduler = Scheduler(settings)
    ran: list[str] = []

    def fails():
        raise RuntimeError("la tarea falla")

    scheduler.add(PeriodicTask("mala", lambda: timedelta(hours=1), lambda: True, fails, True))
    scheduler.add(
        PeriodicTask(
            "buena", lambda: timedelta(hours=1), lambda: True, lambda: ran.append("ok"), True
        )
    )
    original_set = settings.set

    def set_fails_for_errors(key, value):
        if "mala" in key and value is not None and "error" in str(value):
            raise sqlite3.OperationalError("database is locked")
        return original_set(key, value)

    monkeypatch.setattr(settings, "set", set_fails_for_errors)
    scheduler.tick(datetime(2026, 12, 1, tzinfo=UTC))  # no lanza
    assert ran == ["ok"]  # y la siguiente tarea corrió igual


def test_lanzador_vuelve_atras_si_falta_el_python_de_la_version(tmp_path):
    from oraqlo.updater import Layout
    from test_updater import _launcher

    launcher, layout, started = _launcher(tmp_path, [0], {"0.2.0"})
    layout.switch_to("0.2.0")
    layout.switch_to("0.3.0")  # a medio instalar
    original = launcher.spawn

    def spawn(cmd):
        if Path(cmd[0]).parents[1].name == "0.3.0":
            raise FileNotFoundError(cmd[0])
        return original(cmd)

    launcher.spawn = spawn
    assert launcher.run() == 0
    assert started == ["0.2.0"]
    assert (layout.current, layout.previous) == ("0.2.0", "0.3.0")
    assert isinstance(layout, Layout)


# ── avisos ────────────────────────────────────────────────────────────────


def test_un_solo_par_de_claves_vapid_aunque_se_pidan_a_la_vez(tmp_path):
    from oraqlo.services.push import PushService

    db = Database(tmp_path / "o.db")
    push = PushService(db, SettingsStore(db))
    keys: list[str] = []
    assert _hammer(6, lambda: keys.append(push.public_key())) == []
    assert len(set(keys)) == 1
