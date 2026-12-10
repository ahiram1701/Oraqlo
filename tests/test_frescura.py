"""Fecha y frescura de lo investigado: el modelo sabe de cuándo es cada dato."""

from __future__ import annotations

import json
from datetime import date, timedelta

from oraqlo.llm.base import LLMProvider, LLMResponse
from oraqlo.research import Fact, ResearchBrief, Researcher, clean_date, period_end
from test_smoke import FakeWebClient

TODAY = date(2026, 12, 10)


def test_fechas_validas_y_del_pasado():
    assert clean_date("2026-11-30", TODAY) == "2026-11-30"
    assert clean_date("2026-11", TODAY) == "2026-11"
    assert clean_date("2025", TODAY) == "2025"
    assert clean_date("2027-01-01", TODAY) is None  # del futuro: el modelo se lo inventó
    assert clean_date("ayer", TODAY) is None
    assert clean_date(None, TODAY) is None
    assert clean_date("2026-02-30", TODAY) is None
    assert period_end("2026-02") == date(2026, 2, 28)
    assert period_end("2025") == date(2025, 12, 31)


def test_lo_viejo_se_marca_y_lo_reciente_no():
    old = Fact("El paro era del 8%.", "https://a.example", "2026-06")
    new = Fact("El paro bajó al 7%.", "https://b.example", "2026-12-01")
    undated = Fact("Sin fecha.", "https://c.example")
    assert old.age_days(TODAY) == 163 and "puede haber cambiado" in old.line(TODAY)
    assert new.line(TODAY).startswith("- [2026-12-01] El paro bajó") and "cambiado" not in new.line(
        TODAY
    )
    assert undated.line(TODAY) == "- Sin fecha. [fuente: https://c.example]"
    # El mes en curso no está desfasado: cuenta desde su último día.
    assert Fact("x", "u", "2026-12").age_days(TODAY) == 0


def test_la_fecha_viaja_en_el_brief():
    brief = ResearchBrief(facts=[Fact("Dato", "https://x.example", "2026-12-01")], queries=["q"])
    again = ResearchBrief.from_dict(json.loads(json.dumps(brief.to_dict())))
    assert again.facts[0].date == "2026-12-01"
    assert "[2026-12-01] Dato" in again.as_context()
    assert again.as_observations()[0].value == "[2026-12-01] Dato"
    legacy = ResearchBrief.from_dict({"facts": [{"text": "viejo", "source": "u"}], "queries": []})
    assert legacy.facts[0].date is None


def test_la_sintesis_guarda_la_fecha():
    class Model(LLMProvider):
        def chat(self, messages, model, temperature=0.7, json_mode=False, **kwargs):
            system = messages[0].content
            if '"queries"' in system and "synthesize" not in system:
                out = {"queries": ["q"]}
            elif "synthesize" in system:
                out = {"action": "synthesize"}
            else:
                future = (date.today() + timedelta(days=60)).isoformat()
                out = {
                    "facts": [
                        {"text": "A", "source": "https://x.example", "date": "2026-01"},
                        {"text": "B", "source": "https://x.example", "date": future},
                    ]
                }
            return LLMResponse(content=json.dumps(out), model=model)

    brief = Researcher(FakeWebClient(), Model(), "m").investigate("¿?", timedelta(days=30))  # type: ignore[arg-type]
    assert [f.date for f in brief.facts] == ["2026-01", None]
