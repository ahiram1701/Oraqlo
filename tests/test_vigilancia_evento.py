"""Vigilancia cuando el resultado ya puede saberse: no re-predice, avisa y no contamina la
calibración. Y su registro, su cadencia y su limpieza."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from oraqlo.events import event_time
from oraqlo.forecaster.base import Distribution, Forecast
from oraqlo.forecaster.committee import model_weights
from oraqlo.memory.recalibration import valid_resolved
from oraqlo.services.watch import Watch
from oraqlo.store import Store
from test_api import env  # noqa: F401  (fixture compartida)
from test_vigilancia import _make_due, vigia  # noqa: F401  (fixture compartida)

TENIS = (
    "Quien ganará tennis match between Kasidit Samrej and Casey Hoole in the Nonthaburi 3, "
    "originally scheduled for December 9, 2026 at 10:00PM ET.?"
)


def _question(delta: timedelta) -> str:
    when = datetime.now(UTC) + delta
    return f"¿Quién gana el partido del {when:%Y-%m-%d} {when:%H:%M} UTC?"


def _past_event(service, root):
    """La pregunta se hizo antes del evento y ahora el evento ya pasó."""
    w = service.watches.get(root)
    w.question = _question(-timedelta(hours=3))
    service.watches.save(w)
    _make_due(service, root)


def _no_llm(*_a, **_k):
    raise AssertionError("no hacía falta preguntar al modelo ni investigar")


# ── cuándo es el evento ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (TENIS, datetime(2026, 12, 10, 3, 0, tzinfo=UTC)),
        ("Final el 9 de diciembre de 2026 a las 22:00 UTC", datetime(2026, 12, 9, 22, tzinfo=UTC)),
        ("Match on 2026-12-09T22:30 UTC", datetime(2026, 12, 9, 22, 30, tzinfo=UTC)),
        ("Dec 9, 2026 12:15 AM EDT", datetime(2026, 12, 9, 4, 15, tzinfo=UTC)),
    ],
)
def test_lee_la_hora_del_evento(question, expected):
    assert event_time(question) == expected


@pytest.mark.parametrize(
    "question",
    [
        "¿Sube la bolsa?",
        "¿Pasará antes del 9 de diciembre de 2026?",  # solo el día: no basta
        "Will it reach December 9, 2026 100 points?",
        "¿Cuánto sube desde el 1 de enero de 2026 a las 10:00 UTC?",  # principio de un periodo
        "El 31 de febrero de 2026 a las 10:00 UTC",  # no existe
    ],
)
def test_sin_hora_clara_no_hay_evento(question):
    assert event_time(question) is None


# ── el guardián ───────────────────────────────────────────────────────────


def test_evento_ya_pasado_no_repredice_cierra_y_avisa(vigia, monkeypatch):  # noqa: F811
    _, service, _ = vigia
    first = service.ask_forecast("¿Quién gana?", 1, research=False)["forecast"]["id"]
    _past_event(service, first)
    w = service.watches.get(first)
    w.horizon_days = 5
    service.watches.save(w)
    monkeypatch.setattr(service, "research", _no_llm)
    monkeypatch.setattr("oraqlo.services.watch.assess_news", _no_llm)
    out = service.watch_run()
    assert out["errors"] == [] and out["updated"] == [] and len(out["closed"]) == 1
    assert out["alerts"][0]["title"] == "Confirma qué pasó"
    w = service.watches.get(first)
    assert w.chain == [first] and w.enabled is False and w.closed["reason"]
    assert service.watch_due() == []
    # Si se aplazó, el usuario la reactiva y la hora ya no la cierra.
    view = service.set_watch(first, True)
    assert view["enabled"] and view["closed"] is None
    assert service.watches.get(first).ignore_event


def test_preguntar_despues_del_evento_queda_post_hoc_y_sin_vigilar(vigia):  # noqa: F811
    _, service, _ = vigia
    result = service.ask_forecast(_question(-timedelta(hours=3)), 1, research=False)
    assert result["forecast"]["post_hoc"] is True and result["watch"] is None
    view = service.ledger_view()["open"][0]
    assert view["post_hoc"] is True  # se guarda y se enseña
    # Una sola fuente de verdad: la columna, también en las voces; nada entre los supuestos.
    rows = service.store.db.query("SELECT post_hoc, assumptions FROM forecasts")
    assert rows and all(r["post_hoc"] == 1 for r in rows)
    assert not any("evento" in r["assumptions"] for r in rows)


def test_mercado_cerrado_no_repredice(vigia, monkeypatch):  # noqa: F811
    _, service, _ = vigia
    first = service.ask_forecast("¿Sube?", 60, research=False)["forecast"]["id"]
    w = service.watches.get(first)
    w.market = {"platform": "polymarket", "id": "123"}
    service.watches.save(w)
    _make_due(service, first)
    asked = []
    monkeypatch.setattr(
        "oraqlo.services.core_watch.market_settled", lambda *a: asked.append(a) or True
    )
    monkeypatch.setattr(service, "research", _no_llm)
    out = service.watch_run()
    assert asked == [("polymarket", "123")]
    assert len(out["closed"]) == 1 and service.watches.get(first).chain == [first]


def test_mercado_que_no_responde_no_bloquea(vigia, monkeypatch):  # noqa: F811
    _, service, _ = vigia
    first = service.ask_forecast("¿Sube?", 60, research=False)["forecast"]["id"]
    w = service.watches.get(first)
    w.market = {"platform": "polymarket", "id": "123"}
    service.watches.save(w)
    _make_due(service, first)
    monkeypatch.setattr("oraqlo.services.core_watch.market_settled", lambda *a: None)
    assert len(service.watch_run()["updated"]) == 1


def test_el_modelo_dice_que_ya_se_sabe_no_repredice(vigia):  # noqa: F811
    _, service, state = vigia
    first = service.ask_forecast("¿Quién gana?", 60, research=False)["forecast"]["id"]
    _make_due(service, first)
    state["settled"] = True
    out = service.watch_run()
    assert out["updated"] == [] and len(out["closed"]) == 1 and len(out["alerts"]) == 1
    assert service.watches.get(first).chain == [first]


def test_noticia_normal_si_repredice_y_no_es_post_hoc(vigia):  # noqa: F811
    _, service, _ = vigia
    first = service.ask_forecast("¿Quién gana?", 60, research=False)["forecast"]["id"]
    _make_due(service, first)
    out = service.watch_run()
    assert len(out["updated"]) == 1 and out["closed"] == []
    latest = service.watches.get(first).latest
    new = next(f for f in service.store.ledger.open_forecasts if f.id == latest)
    assert latest != first and not new.post_hoc


# ── ráfagas ───────────────────────────────────────────────────────────────


def test_rafaga_como_mucho_una_reprevision(vigia):  # noqa: F811
    _, service, state = vigia
    first = service.ask_forecast("¿Sube?", 60, research=False)["forecast"]["id"]
    done = 0
    for i in range(3):
        state["facts"] = [f"Señal {i}"]
        _make_due(service, first)
        done += len(service.watch_run()["updated"])
    w = service.watches.get(first)
    assert done == 1 and len(w.chain) == 2
    assert "Señal 2" not in w.facts  # no se pierde: se valora cuando pase la espera
    w.history[-1]["at"] = (datetime.now(UTC) - timedelta(hours=7)).isoformat()
    service.watches.save(w)
    _make_due(service, first)
    assert len(service.watch_run()["updated"]) == 1


# ── calibración ───────────────────────────────────────────────────────────


def _resolved(ledger, fid, source, p, post_hoc=False, assumptions=()):
    ledger.record(
        Forecast(
            id=fid,
            question=f"¿{fid}?",
            distribution=Distribution(outcomes={"sí": p, "no": 1 - p}),
            horizon=timedelta(days=1),
            assumptions=list(assumptions),
            source=source,
            created_at=datetime.now(UTC),
            post_hoc=post_hoc,
        )
    )
    ledger.resolve(fid, "sí")


def test_lo_post_hoc_no_entra_en_la_calibracion(env):  # noqa: F811
    _, service, *_ = env
    ledger = service.store.ledger
    _resolved(ledger, "limpia", "llm:m:prevision", 0.6, False)
    for voice, p in (("a", 0.6), ("b", 0.5)):
        _resolved(ledger, f"limpia#{voice}", f"llm:{voice}:miembro", p, False)
    before, weights = service.calibration(), model_weights(ledger, ["a", "b"])

    _resolved(ledger, "tarde", "llm:m:prevision", 0.99, True)
    _resolved(ledger, "tarde#b", "llm:b:miembro", 0.99, True)
    after = service.calibration()
    assert after["n"] == before["n"] == 1
    for part in ("summary", "reliability", "sources", "recalibration"):
        assert after[part] == before[part]
    assert model_weights(ledger, ["a", "b"]) == weights  # ni enseña a los pesos
    assert ledger.reliability("llm:m:prevision") == pytest.approx(0.32)
    assert "tarde" in {r.forecast.id for r in ledger.resolved_forecasts}  # sigue guardada


def test_el_filtro_de_calibracion_es_la_columna_en_sql(env):  # noqa: F811
    _, service, *_ = env
    ledger, db = service.store.ledger, service.store.db
    _resolved(ledger, "a", "llm:m:prevision", 0.6)
    # Que un supuesto lo diga no la quita…
    _resolved(ledger, "b", "llm:m:prevision", 0.9, assumptions=["post_hoc", "Posterior al evento"])
    assert service.calibration()["n"] == 2
    # …y la columna sí, aunque el objeto en memoria no se haya enterado.
    seen: list[str] = []
    db.conn.execute("UPDATE forecasts SET post_hoc = 1 WHERE id = 'b'")
    db.conn.set_trace_callback(seen.append)
    try:
        assert service.calibration()["n"] == 1
    finally:
        db.conn.set_trace_callback(None)
    assert any("post_hoc = 0" in sql for sql in seen)
    assert [r.forecast.id for r in valid_resolved(ledger)] == ["a"]


def test_la_columna_se_anade_a_una_base_anterior_sin_cambiar_su_version(tmp_path):
    from oraqlo.store.db import MIGRATIONS, Database

    path = tmp_path / "o.db"
    ledger = Store(path).ledger
    _resolved(ledger, "vieja", "llm:m:prevision", 0.6)
    ledger.db.conn.executescript(
        "DROP INDEX forecasts_post_hoc; ALTER TABLE forecasts DROP COLUMN post_hoc;"
    )
    before = [tuple(r) for r in ledger.db.query("SELECT * FROM forecasts")]
    ledger.db.close()

    store = Store(path)
    assert [tuple(r) for r in store.db.query("SELECT * FROM forecasts")] == [
        (*r, 0) for r in before
    ]
    assert store.db.query("SELECT 1 FROM sqlite_master WHERE name = 'forecasts_post_hoc'")
    # La versión no sube: la anterior de Oraqlo tiene que poder abrirla tras un rollback.
    assert store.db.version == len(MIGRATIONS) == 1
    # Y sigue pudiendo escribir sin conocer la columna.
    store.db.conn.execute(
        "INSERT INTO forecasts (id, question, source, outcomes, horizon_days, status) "
        "VALUES ('x', '¿?', 's', '{\"sí\": 1.0}', 1, 'open')"
    )
    store.db.close()
    again = Database(path)  # idempotente
    assert again.query("SELECT post_hoc FROM forecasts WHERE id = 'x'")[0][0] == 0


def test_la_marca_sobrevive_a_recargar_y_a_la_copia_json(tmp_path):
    from oraqlo.memory.store import JsonLedger, ledger_payload

    ledger = Store(tmp_path / "o.db").ledger
    _resolved(ledger, "tarde", "llm:m:prevision", 0.9, True)
    ledger.reload()
    assert ledger.resolved_forecasts[0].forecast.post_hoc and ledger.scored_resolved == []
    (tmp_path / "l.json").write_text(json.dumps(ledger_payload(ledger)), encoding="utf-8")
    copy = JsonLedger(tmp_path / "l.json")
    assert copy.resolved_forecasts[0].forecast.post_hoc and copy.scored_resolved == []
    other = Store(tmp_path / "otra.db").ledger
    other.import_resolved(copy.resolved_forecasts[0])
    other.reload()
    assert other.scored_resolved == [] and len(other.resolved_forecasts) == 1


# ── registro, cadencia y limpieza ─────────────────────────────────────────


def test_una_pasada_sin_trabajo_deja_fila_en_jobs(env):  # noqa: F811
    client, service, app, _ = env
    service.watches.save(Watch("f", "¿?", 10, datetime.now(UTC).isoformat(), ["f"], enabled=False))
    task = app.state.scheduler.tasks["watch"]
    task.action()
    task.action()
    (row,) = client.get("/api/jobs?kind=watch").json()  # las seguidas comparten fila
    result = client.get(f"/api/jobs/{row['id']}").json()["result"]
    assert row["status"] == "done" and result["idle"] is True and result["passes"] == 2
    assert result["checked"] == 0 and result["enabled"] == 0 and result["disabled"] == 1


def _orphan(service, root="huerfana"):
    old = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    service.watches.save(Watch(root, "Meta", 74, old, [root], kind="goal", goal_id="no-existe"))


def test_vigilancia_huerfana_se_desactiva_y_la_pasada_deja_fila(vigia, env):  # noqa: F811
    client, service, _ = vigia
    app = env[2]
    _orphan(service)
    task = app.state.scheduler.tasks["watch"]
    task.action()
    task.action()  # la segunda no borra el recuento de la primera
    (row,) = client.get("/api/jobs?kind=watch").json()
    result = client.get(f"/api/jobs/{row['id']}").json()["result"]
    assert row["status"] == "done" and result["passes"] == 2
    assert result["orphans"] == 1 and result["enabled"] == 0
    w = service.watches.get("huerfana")
    assert w.enabled is False and w.closed["reason"] == "Su objetivo ya no existe."


def test_huerfana_junto_a_una_vigilancia_viva_no_estorba(vigia):  # noqa: F811
    _, service, _ = vigia
    first = service.ask_forecast("¿Sube?", 60, research=False)["forecast"]["id"]
    _make_due(service, first)
    _orphan(service)
    out = service.watch_run()
    assert out["checked"] == 1 and out["orphans"] == 1 and out["errors"] == []
    assert service.watches.get("huerfana").enabled is False


def test_el_intervalo_de_ajustes_cambia_la_cadencia(vigia):  # noqa: F811
    _, service, _ = vigia
    first = service.ask_forecast("¿Sube?", 60, research=False)["forecast"]["id"]
    start = datetime.fromisoformat(service.watches.get(first).created_at)

    def first_due() -> int:
        return next(h for h in range(100) if service.watch_due(start + timedelta(hours=h)))

    for hours in (24, 12, 3):
        service.set_options({"watch_interval_hours": hours})
        assert first_due() == hours


def test_borrar_una_vigilancia_no_deja_claves_a_null(vigia):  # noqa: F811
    _, service, _ = vigia
    first = service.ask_forecast("¿Sube?", 60, research=False)["forecast"]["id"]
    service.discard(first)
    assert f"watch.{first}" not in service.store.settings.all()


def test_limpieza_de_lo_que_dejaron_versiones_anteriores(env):  # noqa: F811
    _, service, *_ = env
    settings = service.store.settings
    now = datetime.now(UTC).isoformat()
    settings.set("watch.0835e0d8-87e6-4a05-bee7-8d31ff615afb", None)
    settings.set("watch.checks", {"2026-12-10": 4})
    settings.set("otra.cosa", None)
    service.watches.save(Watch("huerfana", "Meta", 74, now, ["h"], kind="goal", goal_id="no"))
    service.watches.save(Watch("viva", "¿?", 10, now, ["viva"]))
    assert service.tidy_watches() == 2
    keys = settings.all()
    assert "watch.0835e0d8-87e6-4a05-bee7-8d31ff615afb" not in keys
    assert keys["watch.checks"] == {"2026-12-10": 4} and "otra.cosa" in keys
    assert service.watches.roots() == ["viva"]


def test_borrar_un_objetivo_borra_su_vigilancia(env):  # noqa: F811
    from oraqlo.goaltrack import TrackedGoal

    client, service, *_ = env
    now = datetime.now(UTC)
    service.store.goals.add(
        TrackedGoal(
            id="g1",
            goal="Meta",
            created_at=now.isoformat(),
            deadline=(now + timedelta(days=9)).date().isoformat(),
            summary="",
            steps=[],
            milestones=[],
            initial_p=0.3,
        )
    )
    service.watches.save(Watch("f", "Meta", 9, now.isoformat(), ["f"], kind="goal", goal_id="g1"))
    assert client.delete("/api/goals/g1").status_code == 204
    assert service.watches.roots() == []
