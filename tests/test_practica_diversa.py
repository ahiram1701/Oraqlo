"""Práctica con Manifold, medio plazo y varias opciones."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from oraqlo.autopractice import MARKET_SOURCE, PracticeEngine, duels, extract_market_id, market_tag
from oraqlo.forecaster.base import Distribution, Forecast
from oraqlo.forecaster.markets import MarketError
from oraqlo.llm.base import LLMProvider, LLMResponse
from oraqlo.manifold import MAX_CHECKS, ManifoldPractice, _parse
from oraqlo.memory.blend import NEW_SHARE, market_share, practice_duels
from oraqlo.memory.calibration import CalibrationLedger
from oraqlo.memory.recalibration import (
    is_market,
    is_practice,
    market_id_of,
    platform_of,
    user_resolvable,
)
from oraqlo.polymarket import PolymarketError
from oraqlo.services.core import OraqloService
from test_comite import _market

NOW = datetime.now(UTC)


def _ms(days: float) -> float:
    return (NOW + timedelta(days=days)).timestamp() * 1000


def _binary(mid="abc", **over) -> dict:
    return {
        "id": mid,
        "outcomeType": "BINARY",
        "question": f"Will {mid} happen?",
        "probability": 0.4,
        "closeTime": _ms(60),
        "isResolved": False,
        "uniqueBettorCount": 50,
        "volume24Hours": 10,
        "textDescription": "Reglas.",
        "slug": mid,
        **over,
    }


def _multi(mid="multi", **over) -> dict:
    return _binary(
        mid,
        **{
            "outcomeType": "MULTIPLE_CHOICE",
            "shouldAnswersSumToOne": True,
            "addAnswersMode": "DISABLED",
            "answers": [
                {"id": "a1", "text": "Ana", "probability": 0.5},
                {"id": "a2", "text": "Luis", "probability": 0.3},
                {"id": "a3", "text": "Otra", "probability": 0.2},
            ],
            **over,
        },
    )


class Api:
    """`fetch` falso: búsquedas por tipo y detalle por id."""

    def __init__(self, binaries=(), multis=()) -> None:
        self.binaries, self.multis = list(binaries), list(multis)
        self.urls: list[str] = []

    def __call__(self, url, headers=None, timeout_s=20.0):
        self.urls.append(url)
        if "search-markets" in url:
            return self.multis if "DEPENDENT" in url else self.binaries
        mid = url.rsplit("/", 1)[-1]
        for d in [*self.binaries, *self.multis]:
            if d["id"] == mid:
                return d
        raise MarketError("HTTP 404")


def test_etiquetas_y_fuentes():
    assert market_tag("123") == "[polymarket:123]" and market_tag("manifold:a") == "[manifold:a]"
    assert extract_market_id("[manifold:aB_1-x] ¿?") == market_id_of("[manifold:aB_1-x] ¿?")
    assert market_id_of("[manifold:aB] ¿?") == "manifold:aB"
    assert market_id_of("[polymarket:123] ¿?") == "123"  # como siempre
    assert market_id_of("[statu quo] ¿?") is None
    assert (platform_of("123"), platform_of("manifold:a")) == ("polymarket", "manifold")
    assert is_market("manifold:mercado") and is_market(MARKET_SOURCE)
    assert not is_market("llm:mercado:manifold:miembro")
    assert is_practice("llm:comite", "[manifold:a] ¿?")
    assert not user_resolvable("llm:comite", "[manifold:a] ¿?")


def test_lee_binarias_y_de_varias_opciones():
    m = _parse(_binary())
    assert m and m.id == "manifold:abc" and m.outcomes["Yes"] == 0.4 and m.rules == "Reglas."
    assert not m.resolved and m.winner is None
    for resolution, winner in (("YES", "Yes"), ("NO", "No"), ("MKT", None), ("CANCEL", None)):
        m = _parse(_binary(isResolved=True, resolution=resolution))
        assert m and m.resolved and m.winner == winner and m.voided is (winner is None)
    m = _parse(_multi(isResolved=True, resolution="a2"))
    assert m and m.winner == "Luis" and set(m.outcomes) == {"Ana", "Luis", "Otra"}
    assert _parse(_multi(isResolved=True, resolution="MKT")).voided  # type: ignore[union-attr]
    # Varias que no suman 1 son preguntas sueltas; opciones repetidas no se distinguen.
    assert _parse(_multi(shouldAnswersSumToOne=False)) is None
    twice = [{"id": "1", "text": "Ana", "probability": 0.5}] * 2
    assert _parse(_multi(answers=twice)) is None
    assert _parse(_binary(outcomeType="POLL")) is None
    assert _parse({}) is None


@pytest.mark.parametrize(
    "bad",
    [
        {"uniqueBettorCount": 3},
        {"closeTime": _ms(400)},
        {"closeTime": _ms(0.2)},
        {"closeTime": None},
        {"probability": 0.99},
        {"isResolved": True, "resolution": "YES"},
        {"question": "Will Polymarket list this?"},
    ],
)
def test_descarta_las_que_no_ensenan(bad):
    api = Api([_binary("mala", **bad), _binary("buena")])
    assert [m.id for m in ManifoldPractice(fetch=api).list_open()] == ["manifold:buena"]


def test_opciones_abiertas_no_entran():
    api = Api(multis=[_multi("x", addAnswersMode="ANYONE"), _multi("y")])
    assert [m.id for m in ManifoldPractice(fetch=api).list_open()] == ["manifold:y"]
    assert ManifoldPractice(fetch=api).list_open(exclude={"manifold:y"}) == []


def test_consulta_con_tope_y_aguanta_fallos():
    api = Api([_binary("a", isResolved=True, resolution="YES")])
    found = ManifoldPractice(fetch=api).get_markets(["manifold:a", "manifold:falta"])
    assert list(found) == ["manifold:a"] and found["manifold:a"].winner == "Yes"
    api.urls.clear()
    ManifoldPractice(fetch=api).get_markets([f"manifold:{i}" for i in range(MAX_CHECKS + 20)])
    assert len(api.urls) == MAX_CHECKS


class Model(LLMProvider):
    """Da la misma probabilidad a cada etiqueta que le pidan."""

    def chat(self, messages, model, temperature=0.7, json_mode=False, **kwargs):
        line = next(x for x in messages[-1].content.splitlines() if "etiquetas exactas" in x)
        labels = json.loads(line.split(": ", 1)[1].replace("'", '"'))
        out = {"outcomes": {x: 1 / len(labels) for x in labels}, "assumptions": []}
        return LLMResponse(content=json.dumps(out), model=model)


class Poly:
    def __init__(self, fail_medium=False) -> None:
        self.calls: list[dict] = []
        self.fail_medium = fail_medium
        self.n = 0

    def list_open(self, limit=20, exclude=frozenset(), **window):
        self.calls.append(window)
        if window and self.fail_medium:
            raise PolymarketError("HTTP 500")
        self.n += 10
        kind = "medio" if window else "corto"
        markets = []
        for i, word in enumerate(("uno", "dos", "tres")):
            m = _market(str(self.n + i), event=f"{kind}{self.n + i}")
            m.question = f"{kind} {word} {'abcdefghij'[self.n % 10]}?"
            markets.append(m)
        return markets

    def get_markets(self, ids, closed):
        return {}


def _engine(ledger, api=None, poly=None, n=2):
    manifold = ManifoldPractice(fetch=api or Api([_binary("bin")], [_multi()]))
    return PracticeEngine(
        poly or Poly(),  # type: ignore[arg-type]
        Model(),
        "m",
        ledger,
        markets_per_run=n,
        manifold=manifold,
    )


def test_alterna_medio_plazo_y_manifold():
    ledger = CalibrationLedger()
    engine = _engine(ledger)
    first = engine.predict_new(research=False)
    assert [m.question.split()[0] for m, _ in first] == ["medio", "corto"]
    second = engine.predict_new(research=False)
    assert platform_of(second[0][0].id) == "manifold"
    assert second[1][0].question.startswith("corto")
    sources = {f.source for f in ledger.open_forecasts if f.question.startswith("[manifold:")}
    assert sources == {"llm:m", "manifold:mercado"}


def test_con_una_por_pasada_se_reparte():
    ledger = CalibrationLedger()
    engine = _engine(ledger, n=1)
    kinds = []
    for _ in range(4):
        (market, _f), *_ = engine.predict_new(research=False)
        kinds.append(
            "manifold" if platform_of(market.id) == "manifold" else market.question.split()[0]
        )
    assert kinds == ["corto", "medio", "corto", "manifold"]


def test_si_una_fuente_falla_usa_la_otra_o_las_de_siempre():
    ledger = CalibrationLedger()
    got = _engine(ledger, poly=Poly(fail_medium=True)).predict_new(research=False)
    assert platform_of(got[0][0].id) == "manifold" and len(got) == 2

    def down(url, headers=None, timeout_s=20.0):
        raise MarketError("sin red")

    got = _engine(CalibrationLedger(), api=down, poly=Poly(fail_medium=True)).predict_new(
        research=False
    )
    assert [m.question.split()[0] for m, _ in got] == ["corto", "corto"]


def test_resuelve_y_descarta_las_de_manifold():
    ledger = CalibrationLedger()
    api = Api([_binary("bin")], [_multi()])
    engine = _engine(ledger, api)
    engine._known_market_ids = lambda: {"x", "y"}  # type: ignore[method-assign]  # turno de Manifold
    engine.predict_new(n=2, research=False)
    assert any(f.question.startswith("[manifold:multi]") for f in ledger.open_forecasts)
    api.multis = [_multi(isResolved=True, resolution="a2")]
    done = engine.resolve_due()
    assert {r.actual_outcome for r in done} == {"Luis"} and len(done) == 2
    d = duels(ledger)
    assert d["summary"]["resolved"] == 0  # el marcador principal es con Polymarket
    assert d["summary"]["platforms"]["manifold"]["resolved"] == 1
    assert [i["platform"] for i in d["items"] if i["status"] == "resuelto"] == ["manifold"]

    ledger = CalibrationLedger()
    engine = _engine(ledger, Api([], [_multi()]))
    engine._known_market_ids = lambda: {"x", "y"}  # type: ignore[method-assign]
    engine.predict_new(n=2, research=False)
    engine.manifold = ManifoldPractice(
        fetch=Api([], [_multi(isResolved=True, resolution="CANCEL")])
    )
    assert engine.resolve_due() == []
    assert not any(f.question.startswith("[manifold:") for f in ledger.open_forecasts)


def test_la_cuota_de_cada_plataforma_sale_de_sus_duelos():
    ledger = CalibrationLedger()
    for i in range(30):
        q = f"[manifold:m{i}] ¿Pasará {chr(97 + i % 26)}{chr(97 + i // 26)}?"
        for fid, source, p in ((f"o{i}", "llm:comite", 0.5), (f"m{i}", "manifold:mercado", 0.9)):
            ledger.record(
                Forecast(
                    id=fid,
                    question=q,
                    distribution=Distribution(outcomes={"Yes": p, "No": 1 - p}),
                    horizon=timedelta(days=2),
                    source=source,
                    created_at=NOW,
                )
            )
            ledger.resolve(fid, "Yes")
    assert len(practice_duels(ledger, "manifold")) == 30 and practice_duels(ledger) == []
    assert market_share(ledger, "manifold") > NEW_SHARE
    assert market_share(ledger, "metaculus") == NEW_SHARE


def test_el_servicio_lo_activa_segun_la_configuracion(tmp_path, monkeypatch):
    from oraqlo.config import load_config
    from oraqlo.store import Store

    seen = []

    class Stop(Exception): ...

    def spy(self, *a, **k):
        seen.append(k.get("manifold"))
        raise Stop

    monkeypatch.setattr(PracticeEngine, "__init__", spy)
    config = load_config(tmp_path / "none.toml", home=tmp_path)
    service = OraqloService(config, Store(tmp_path / "o.db"))
    monkeypatch.setattr(
        service, "_team", lambda *a: (None, type("R", (), {"model": "m"}), [], None, "m", None)
    )
    for diverse in (True, False):
        config.practice.diverse = diverse
        with pytest.raises(Stop):
            service.practice(research=False)
    assert seen[0] is not None and seen[1] is None


def test_las_que_no_valen_no_agotan_la_busqueda():
    closed_set = [_multi(f"abierta{i}", addAnswersMode="ANYONE") for i in range(10)]
    api = Api(multis=[*closed_set, _multi("lejos", closeTime=_ms(900)), _multi("buena")])
    assert [m.id for m in ManifoldPractice(fetch=api).list_open()] == ["manifold:buena"]
    assert not any(u.endswith("/lejos") for u in api.urls)  # por fecha, sin pedir el detalle
