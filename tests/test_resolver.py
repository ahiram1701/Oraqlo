"""Resolución asistida: buscar qué pasó, proponerlo y que decida el usuario."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from oraqlo.forecaster import numeric
from oraqlo.forecaster.base import Distribution, Forecast
from oraqlo.llm.base import LLMProvider, LLMResponse
from oraqlo.llm.websearch import SearchResult
from oraqlo.services import resolver
from oraqlo.services.resolver import FOUND, PENDING, PRIVATE, REJECTED, UNKNOWN, Proposal, propose
from test_api import env, wait_job  # noqa: F401  (fixture compartida)

NOW = datetime.now(UTC)
URL = "https://ej.com/noticia"


class Fake(LLMProvider):
    def __init__(self, plan: dict, verdict: dict | None = None) -> None:
        self.plan, self.verdict = plan, verdict or {}
        self.seen: list[str] = []

    def chat(self, messages, model, temperature=0.7, json_mode=False, **kwargs):
        self.seen.append(messages[-1].content)
        out = self.plan if '"private"' in messages[0].content else self.verdict
        return LLMResponse(content=json.dumps(out), model=model)


class Web:
    def __init__(self, urls=(URL,)) -> None:
        self.urls, self.queries = urls, []

    def search(self, query, max_results=5):
        self.queries.append(query)
        return [SearchResult("Título", u, "Subió un 2%.") for u in self.urls]


def _forecast(fid="f1", days_ago=5.0, source="llm:m:prevision", outcomes=None, assumptions=()):
    return Forecast(
        id=fid,
        question="¿Subirá la bolsa?",
        distribution=Distribution(outcomes=outcomes or {"sube": 0.7, "baja": 0.3}),
        horizon=timedelta(days=1),
        assumptions=list(assumptions),
        source=source,
        created_at=NOW - timedelta(days=days_ago),
    )


def _run(verdict, forecast=None, web=None, plan=None):
    fake = Fake(plan or {"private": False, "queries": ["bolsa hoy"]}, verdict)
    return propose(forecast or _forecast(), fake, "m", web or Web(), NOW)


def test_propone_un_escenario_con_su_fuente():
    p = _run({"status": "resuelta", "outcome": " SUBE ", "why": "Subió  2%.", "sources": [URL]})
    assert (p.status, p.outcome, p.label, p.sources) == (FOUND, "sube", "sube", [URL])
    assert p.why == "Subió 2%."


@pytest.mark.parametrize(
    "verdict",
    [
        {"status": "resuelta", "outcome": "se suspendió", "sources": [URL]},  # no es un escenario
        {"status": "resuelta", "outcome": "sube", "sources": []},  # sin fuente
        {"status": "resuelta", "outcome": "sube", "sources": ["https://inventada.com"]},
        {"status": "resuelta", "outcome": "sube", "sources": URL},  # forma inesperada
        {"status": "resuelta"},
        {"status": "quizá", "outcome": "sube", "sources": [URL]},
        {},
    ],
)
def test_sin_garantias_no_hay_propuesta(verdict):
    assert _run(verdict).status == UNKNOWN


def test_pendiente_privada_y_sin_resultados():
    assert _run({"status": "pendiente"}).status == PENDING
    web = Web()
    assert _run({}, web=web, plan={"private": True, "queries": ["x"]}).status == PRIVATE
    assert web.queries == []  # lo privado no sale del PC
    assert _run({}, web=Web(())).status == UNKNOWN
    assert _run({}, web=Web(("javascript:alert(1)",))).status == UNKNOWN


def test_una_cantidad_se_propone_con_el_numero():
    bins: numeric.Bins = {"menos de 10": (None, 10.0), "10 o más": (10.0, None)}
    f = _forecast(
        outcomes={"menos de 10": 0.5, "10 o más": 0.5}, assumptions=[numeric.note("goles", bins)]
    )
    p = _run({"status": "resuelta", "outcome": "88.123,45", "sources": [URL]}, f)
    assert (p.status, p.outcome, p.label) == (FOUND, "88123.45", "10 o más")
    assert _run({"status": "resuelta", "outcome": "muchos", "sources": [URL]}, f).status == UNKNOWN


def test_cuando_se_vuelve_a_mirar():
    def due(status, hours):
        return Proposal(status, (NOW - timedelta(hours=hours)).isoformat()).due(NOW)

    assert due(UNKNOWN, 25) and not due(UNKNOWN, 23)
    assert due(PENDING, 73) and not due(PENDING, 71)
    assert not any(due(s, 999) for s in (FOUND, PRIVATE, REJECTED))


@pytest.fixture
def app(env, monkeypatch):  # noqa: F811
    client, service, _app, _ = env
    monkeypatch.setattr("oraqlo.services.core.OllamaWebClient.is_available", lambda self: True)
    found = Proposal(FOUND, NOW.isoformat(), "sube", "sube", "Subió.", [URL])
    monkeypatch.setattr(resolver, "propose", lambda *a: found)
    return client, service


def test_flujo_completo_confirmar_y_rechazar(app):
    client, service = app
    for f in (_forecast("f1"), _forecast("f2"), _forecast("futura", days_ago=0.1)):
        service.store.ledger.record(f)
    service.store.ledger.record(_forecast("meta", source="llm:m:objetivo"))
    service.store.ledger.record(_forecast("voz", source="llm:m:miembro"))
    assert {f.id for f in service.resolve_due()} == {"f1", "f2"}

    result = service.resolve_check()
    assert result["checked"] == 2 and {f["id"] for f in result["found"]} == {"f1", "f2"}
    assert len(service.store.ledger.resolved_forecasts) == 0  # nunca se resuelve sola
    assert service.resolve_due() == []

    rows = {r["id"]: r for r in client.get("/api/ledger").json()["open"]}
    assert rows["f1"]["proposal"]["label"] == "sube" and rows["f1"]["proposal"]["sources"] == [URL]
    assert rows["futura"]["proposal"] is None and rows["meta"]["proposal"] is None

    assert client.post("/api/ledger/f2/proposal/reject").status_code == 204
    assert client.post("/api/ledger/f2/proposal/reject").status_code == 404
    rows = {r["id"]: r for r in client.get("/api/ledger").json()["open"]}
    assert rows["f2"]["proposal"] is None and service.resolve_due() == []

    assert client.post("/api/ledger/f1/resolve", json={"outcome": "sube"}).status_code == 200
    service.discard("f2")
    assert not [k for k in service.store.settings.all() if k.startswith(resolver.KEY)]


def test_presupuesto_diario_y_apagado(app):
    client, service = app
    for i in range(7):
        service.store.ledger.record(_forecast(f"f{i}"))
    assert service.resolve_check()["checked"] == 5
    assert service.resolve_due() == []  # mañana, el resto
    service.store.settings.delete("resolution-checks")
    assert len(service.resolve_due()) == 2
    assert client.put("/api/options", json={"propose_results": False}).json()[
        "propose_results"
    ] is (False)
    assert service.resolve_due() == []


def test_un_fallo_no_corta_las_demas_y_se_reintenta(app, monkeypatch):
    _, service = app
    service.store.ledger.record(_forecast("f1"))
    service.store.ledger.record(_forecast("f2"))

    def flaky(forecast, *a):
        if forecast.id == "f1":
            raise RuntimeError("sin red")
        return Proposal(FOUND, NOW.isoformat(), "baja", "baja", "", [URL])

    monkeypatch.setattr(resolver, "propose", flaky)
    out = service.resolve_check()
    assert "sin red" in out["errors"][0] and [f["id"] for f in out["found"]] == ["f2"]
    later = datetime.now(UTC) + timedelta(hours=25)
    assert [f.id for f in service.resolve_due(later)] == ["f1"]


def test_si_se_resolvio_mientras_se_buscaba_no_queda_propuesta(app, monkeypatch):
    _, service = app
    service.store.ledger.record(_forecast("f1"))

    def slow(*a):
        service.resolve("f1", "baja")
        return Proposal(FOUND, NOW.isoformat(), "sube", "sube", "", [URL])

    monkeypatch.setattr(resolver, "propose", slow)
    assert service.resolve_check()["found"] == []
    assert service.proposals.get("f1") is None


def test_el_trabajo_avisa_con_lo_que_encontro(app, monkeypatch):
    client, service = app
    sent: list[tuple] = []
    monkeypatch.setattr(
        "oraqlo.services.push.PushService.send", lambda self, *a, **k: sent.append(a)
    )
    service.store.ledger.record(_forecast("f1"))
    runner = client.app.state.runner
    job = wait_job(client, runner.submit("resolve_check", {}))
    assert job["status"] == "done"
    assert any(a[0] == "Confirma qué pasó" and "sube" in a[1] for a in sent)
