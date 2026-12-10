"""Series oficiales: FRED y Banco Mundial, la proyección y la voz `series`."""

from __future__ import annotations

import json
from datetime import date, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

from oraqlo.data.base import SeriesError, SeriesMeta
from oraqlo.data.fred import FredSource
from oraqlo.data.worldbank import WorldBankSource, series_id
from oraqlo.forecaster.committee import SERIES_VOICE, Member, is_extra_voice
from oraqlo.forecaster.llm import LLMForecaster
from oraqlo.forecaster.quant import project
from oraqlo.forecaster.series import (
    SeriesExperiment,
    SeriesFinder,
    outcomes_for_bins,
    outcomes_for_threshold,
)
from oraqlo.llm.base import LLMProvider, LLMResponse
from oraqlo.world_model import WorldModel

MONTHS = [date(2025, m, 1) for m in range(1, 13)] + [date(2026, m, 1) for m in range(1, 11)]
UNRATE = [(d, 4.0 + 0.02 * i) for i, d in enumerate(MONTHS)]  # sube despacio: 4.0 → 4.42


class FredApi:
    def __init__(self, fail=False):
        self.urls: list[str] = []
        self.fail = fail

    def __call__(self, url):
        self.urls.append(url)
        if self.fail:
            raise SeriesError("HTTP 500 en api.stlouisfed.org")
        path = urlparse(url).path
        if path.endswith("/series/search"):
            return {
                "seriess": [
                    {
                        "id": "UNRATE",
                        "title": "Unemployment Rate",
                        "units": "Percent",
                        "frequency": "Monthly",
                        "observation_end": "2026-10-01",
                    }
                ]
            }
        if path.endswith("/series/observations"):
            obs = [{"date": d.isoformat(), "value": f"{v:.2f}"} for d, v in UNRATE]
            obs.append({"date": "2026-11-01", "value": "."})  # sin dato todavía
            return {"observations": list(reversed(obs))}
        return {
            "seriess": [{"title": "Unemployment Rate", "units": "Percent", "frequency": "Monthly"}]
        }


def test_fred_busca_y_descarga_con_la_clave():
    api = FredApi()
    fred = FredSource(api_key="k", fetch=api)
    metas = fred.search("unemployment rate")
    assert metas[0].id == "fred:UNRATE" and metas[0].units == "Percent"
    series = fred.fetch("fred:UNRATE")
    assert len(series.points) == len(UNRATE) and series.points[0][0] == MONTHS[0]
    assert series.meta.last == "2026-10-01"
    assert all(parse_qs(urlparse(u).query)["api_key"] == ["k"] for u in api.urls)
    assert not FredSource(api_key="", fetch=api).is_available()


def test_banco_mundial_por_codigo():
    def api(url):
        assert "/country/MEX/indicator/FP.CPI.TOTL.ZG" in url
        rows = [
            {
                "date": str(y),
                "value": 3.0 + (y % 3),
                "indicator": {"value": "Inflation, consumer prices (annual %)"},
                "country": {"value": "Mexico"},
            }
            for y in range(2014, 2026)
        ]
        rows.append({"date": "2026", "value": None})
        return [{"page": 1}, rows]

    wb = WorldBankSource(fetch=api)
    meta = wb.lookup("mex", "fp.cpi.totl.zg")
    assert meta is not None and meta.id == "worldbank:MEX/FP.CPI.TOTL.ZG"
    assert "Mexico" in meta.title and meta.last == "2025"
    assert series_id("México", "x") is None  # no es un código: ni se consulta


def test_la_proyeccion_sigue_la_tendencia_y_se_abre_con_el_plazo():
    near = project(UNRATE, date(2026, 11, 1))
    far = project(UNRATE, date(2027, 6, 1))
    assert near.point == pytest.approx(4.44, abs=0.02)
    assert far.point > near.point and far.sigma > near.sigma
    known = project(UNRATE, date(2026, 10, 1))
    assert known.known and known.point == pytest.approx(UNRATE[-1][1])


class Analyst(LLMProvider):
    """Responde como el analista de datos (o como un miembro del comité)."""

    def __init__(self, measurable=True, pick="fred:UNRATE"):
        self.measurable = measurable
        self.pick = pick
        self.member_prompts: list[str] = []

    def chat(self, messages, model, temperature=0.7, json_mode=False, **kwargs):
        system, user = messages[0].content, messages[-1].content
        if "Decide si la pregunta se resuelve" in system:
            out = {"measurable": self.measurable, "fred": ["unemployment rate"], "worldbank": []}
        elif "Elige la serie" in system:
            out = {"id": self.pick, "date": "2026-12-01", "scale": 1, "why": "es la tasa oficial"}
        elif "umbral" in system:
            out = {"threshold": 4.5, "above": "Sí"}
        else:
            self.member_prompts.append(user)
            out = {"outcomes": {"Sí": 0.5, "No": 0.5}, "assumptions": [], "rationale": "x"}
        return LLMResponse(content=json.dumps(out), model=model)


def _finder(provider, api=None):
    return SeriesFinder(provider, "m", [FredSource(api_key="k", fetch=api or FredApi())])


def test_encuentra_la_serie_y_la_lleva_a_los_escenarios():
    finder = _finder(Analyst())
    match = finder.find("¿Superará el paro de EE. UU. el 4,5% en diciembre?", timedelta(days=30))
    assert match is not None and match.meta.id == "fred:UNRATE"
    assert match.target == date(2026, 12, 1)
    assert "Unemployment Rate" in match.fact() and "2026-10-01" in match.context()
    voice = finder.voice(match, "¿Superará el paro el 4,5%?", ["Sí", "No"])
    assert voice is not None
    assert voice.outcomes["Sí"] < 0.5  # la tendencia apunta a ~4,46: probable que no
    bins = {"menos de 4,4": (None, 4.4), "de 4,4 a 4,6": (4.4, 4.6), "4,6 o más": (4.6, None)}
    by_bins = outcomes_for_bins(match, bins)
    assert max(by_bins, key=by_bins.__getitem__) == "de 4,4 a 4,6"
    assert sum(by_bins.values()) == pytest.approx(1.0)


def test_si_no_es_medible_o_no_hay_serie_exacta_no_hay_voz():
    assert _finder(Analyst(measurable=False)).find("¿Ganará el Madrid?", timedelta(days=9)) is None
    assert _finder(Analyst(pick=None)).find("¿Paro?", timedelta(days=9)) is None  # type: ignore[arg-type]
    assert _finder(Analyst(pick="fred:INVENTADA")).find("¿Paro?", timedelta(days=9)) is None
    no_key = SeriesFinder(Analyst(), "m", [FredSource(api_key="", fetch=FredApi())])
    assert no_key.find("¿Paro?", timedelta(days=9)) is None  # sin fuentes: ni pregunta


def test_el_umbral_se_respeta_por_ambos_lados():
    match = _finder(Analyst()).find("¿Paro?", timedelta(days=30))
    assert match is not None
    above = outcomes_for_threshold(match, ["Sí", "No"], 4.0, "Sí")
    below = outcomes_for_threshold(match, ["Sí", "No"], 5.0, "Sí")
    assert above["Sí"] > 0.9 and below["Sí"] < 0.1


def test_es_una_voz_extra_y_entra_en_el_oraculo_con_su_dato():
    assert is_extra_voice(SERIES_VOICE)
    provider = Analyst()
    members = [Member(provider, "a", "Enfoque: A."), Member(provider, "b", "Enfoque: B.")]
    oracle = LLMForecaster(provider, model="a", members=members, series_finder=_finder(provider))
    forecast = oracle.forecast(
        WorldModel().current(), "¿Superará el paro el 4,5% en diciembre?", timedelta(days=30)
    )
    assert SERIES_VOICE in oracle.last_members
    assert oracle.last_extras["series"]["series"] == "fred:UNRATE"
    assert all("DATOS DE SERIES OFICIALES" in p for p in provider.member_prompts)
    assert any("Datos oficiales: fred:UNRATE" in a for a in forecast.assumptions)
    # Los modelos decían 50%; con la serie en contra, baja.
    assert forecast.distribution.outcomes["Sí"] < 0.5


def test_si_la_fuente_falla_la_prevision_sigue():
    provider = Analyst()
    members = [Member(provider, "a", "Enfoque: A.")]
    finder = _finder(provider, FredApi(fail=True))
    oracle = LLMForecaster(provider, model="a", members=members, series_finder=finder)
    forecast = oracle.forecast(WorldModel().current(), "¿Paro?", timedelta(days=30))
    assert forecast.distribution.outcomes and "series" not in oracle.last_extras


def test_como_experimento_suma_su_voz():
    from oraqlo.experiments import Trial

    trial = Trial(
        question="¿Superará el paro de EE. UU. el 4,5% en diciembre?",
        labels=["Sí", "No"],
        horizon=timedelta(days=30),
        system="s",
        user="u",
        context=None,
        answers=[("a", {"Sí": 0.5, "No": 0.5}, {})],
        weights=None,
        baseline={"Sí": 0.5, "No": 0.5},
    )
    variant = SeriesExperiment(_finder(Analyst())).run(trial)
    assert variant is not None and SERIES_VOICE in variant.voices
    assert variant.outcomes["Sí"] < 0.5


def test_meta_describe():
    meta = SeriesMeta("fred:X", "Algo", "Percent", "Monthly", "2026-10-01")
    assert meta.describe() == "fred:X: Algo (Percent; Monthly; hasta 2026-10-01)"


def test_en_series_anuales_solo_cuentan_los_ultimos_anios():
    old_chaos = [(date(1980 + i, 1, 1), 100.0 * (-1) ** i) for i in range(20)]
    calm = [(date(2011 + i, 1, 1), 4.0 + 0.1 * (i % 2)) for i in range(15)]
    p = project(old_chaos + calm, date(2026, 1, 1))
    assert p.n == 15 and p.sigma < 1.0
