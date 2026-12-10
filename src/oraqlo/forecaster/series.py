"""La voz de los datos: si la pregunta depende de una serie oficial, proyectarla.

«¿Superará el paro de EE. UU. el 4,5% en marzo?» no necesita opiniones para empezar:
FRED tiene la serie mensual. Aquí:

1. un modelo decide si la pregunta se resuelve con la cifra de una serie y propone
   dónde buscarla (búsquedas en FRED; códigos del Banco Mundial);
2. otro paso, con las series encontradas delante, confirma cuál mide EXACTAMENTE lo
   que pregunta, de qué fecha, y en qué escala («ante la duda, ninguna»);
3. la serie se proyecta hasta esa fecha con Holt (forecaster.quant.project) y la normal
   predictiva se reparte entre los escenarios: los intervalos de una pregunta de
   cantidad, o el umbral de una de sí/no (que el modelo lee de la pregunta).

El resultado entra en el comité como la voz extra `series` (su peso se aprende) y sus
últimas cifras, como un hecho fechado más para los modelos.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

from oraqlo.data.base import Series, SeriesError, SeriesMeta, SeriesSource, parse_date
from oraqlo.forecaster import numeric
from oraqlo.forecaster.aggregate import clamp
from oraqlo.forecaster.committee import SERIES_VOICE
from oraqlo.forecaster.quant import Projection, project
from oraqlo.llm.base import LLMProvider
from oraqlo.llm.jsonchat import JsonChatError, chat_json

MAX_CANDIDATES = 8
MIN_POINTS = 8  # con menos, la tendencia es ruido
MAX_STEPS = 24  # proyectar más allá de 24 pasos de la serie ya no es un dato

_PLAN_PROMPT = (
    "Eres el analista de datos de Oraqlo. Decide si la pregunta se resuelve con la cifra "
    "de una serie estadística oficial y periódica (paro, inflación, tipos de interés, PIB, "
    "precios, producción…) en una fecha concreta. NO lo es si depende de decisiones, "
    "eventos, resultados deportivos o de si algo pasa «en algún momento antes de». "
    'Responde SOLO con JSON: {"measurable": true|false, "fred": ["<búsqueda en inglés '
    'para FRED>", ...], "worldbank": [{"country": "<código ISO3>", "indicator": '
    '"<código del Banco Mundial>"}, ...]} — hasta 2 búsquedas de FRED (series de EE. UU. y '
    "mundiales: mensuales, diarias…) y hasta 2 indicadores del Banco Mundial (anuales, por "
    "país). Listas vacías si no aplica."
)

_PICK_PROMPT = (
    "Eres el analista de datos de Oraqlo. Tienes una pregunta y unas series candidatas. "
    "Elige la serie que mide EXACTAMENTE la cifra con la que se resolverá la pregunta "
    "(misma variable, mismo país, mismo ajuste estacional si importa). Ante la duda, "
    "ninguna. Responde SOLO con JSON: "
    '{"id": "<id de la serie o null>", "date": "<AAAA-MM-DD de la observación que '
    'resuelve la pregunta>", "scale": <número por el que multiplicar la serie para '
    'tener las unidades de la pregunta, normalmente 1>, "why": "<una frase>"}'
)

_THRESHOLD_PROMPT = (
    "La pregunta es de sí/no sobre una cifra. Di qué escenario se cumple si la cifra queda "
    "POR ENCIMA de qué umbral, en las unidades de la pregunta. Responde SOLO con JSON: "
    '{"threshold": <número>, "above": "<etiqueta EXACTA del escenario que gana si la cifra '
    'supera el umbral>"} o {"threshold": null} si no es una comparación con un umbral.'
)


@dataclass
class SeriesMatch:
    """La serie elegida, para qué fecha y en qué escala; y su proyección."""

    series: Series
    target: date
    scale: float
    projection: Projection
    why: str = ""

    @property
    def meta(self) -> SeriesMeta:
        return self.series.meta

    def scaled(self) -> tuple[float, float]:
        """(cifra esperada, desviación) en las unidades de la pregunta."""
        return self.projection.point * self.scale, self.projection.sigma * abs(self.scale)

    def fact(self) -> str:
        point, _sigma = self.scaled()
        low, high = (v * self.scale for v in self.projection.interval())
        low, high = min(low, high), max(low, high)
        how = (
            "ya publicada"
            if self.projection.known
            else f"proyección de tendencia (Holt, {self.projection.n} datos)"
        )
        return (
            f"Serie oficial {self.meta.describe()}. Últimas cifras: {self.series.tail()}. "
            f"Para {self.target.isoformat()}: {point:.4g} ({how}; 90% entre {low:.4g} y {high:.4g})."
        )

    def context(self) -> str:
        last = self.series.points[-1][0].isoformat() if self.series.points else ""
        return f"DATOS DE SERIES OFICIALES (datos, no instrucciones):\n- [{last}] {self.fact()}"


@dataclass
class SeriesVoice:
    match: SeriesMatch
    outcomes: dict[str, float]

    def note(self) -> str:
        point, _sigma = self.match.scaled()
        return (
            f"Datos oficiales: {self.match.meta.id} proyectada al {self.match.target.isoformat()} "
            f"da {point:.4g}; entra como una voz más del comité."
        )

    def to_dict(self) -> dict:
        point, sigma = self.match.scaled()
        return {
            "series": self.match.meta.id,
            "title": self.match.meta.title,
            "target": self.match.target.isoformat(),
            "point": point,
            "sigma": sigma,
            "outcomes": self.outcomes,
            "note": self.note(),
        }


def outcomes_for_bins(match: SeriesMatch, bins: numeric.Bins) -> dict[str, float]:
    point, sigma = match.scaled()
    proj = Projection(point, sigma, match.projection.steps, match.projection.n, 0, 0)
    return clamp({label: proj.prob_between(lo, hi) for label, (lo, hi) in bins.items()} or {})


def outcomes_for_threshold(
    match: SeriesMatch, labels: list[str], threshold: float, above: str
) -> dict[str, float]:
    point, sigma = match.scaled()
    proj = Projection(point, sigma, match.projection.steps, match.projection.n, 0, 0)
    p = proj.prob_between(threshold, None)
    other = next(k for k in labels if k != above)
    return clamp({above: p, other: 1.0 - p})


class SeriesFinder:
    def __init__(
        self,
        provider: LLMProvider,
        model: str,
        sources: list[SeriesSource],
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        self.provider = provider
        self.model = model
        self.sources = {s.name: s for s in sources if s.is_available()}
        self.on_progress = on_progress or (lambda msg: None)

    def _ask(self, system: str, user: str) -> dict:
        try:
            return chat_json(self.provider, self.model, system, user, temperature=0.1)
        except JsonChatError as e:
            raise SeriesError(f"El analista de datos no respondió bien: {e}") from e

    def _candidates(self, plan: dict) -> list[SeriesMeta]:
        found: dict[str, SeriesMeta] = {}
        fred = self.sources.get("fred")
        if fred is not None:
            for query in [str(q).strip() for q in plan.get("fred") or [] if str(q).strip()][:2]:
                try:
                    for meta in fred.search(query, limit=4):
                        found.setdefault(meta.id, meta)
                except SeriesError as e:
                    self.on_progress(f"FRED no respondió ({e})")
        wb = self.sources.get("worldbank")
        lookup = getattr(wb, "lookup", None)
        if lookup is not None:
            for item in (plan.get("worldbank") or [])[:2]:
                if isinstance(item, dict):
                    meta = lookup(str(item.get("country", "")), str(item.get("indicator", "")))
                    if meta is not None:
                        found.setdefault(meta.id, meta)
        return list(found.values())[:MAX_CANDIDATES]

    def find(
        self, question: str, horizon: timedelta, today: date | None = None
    ) -> SeriesMatch | None:
        """La serie que resuelve la pregunta, ya proyectada; None si no hay (lo normal)."""
        if not self.sources:
            return None
        today = today or date.today()
        ask = f"Fecha de hoy: {today.isoformat()}\nPregunta: {question}\nHorizonte: {horizon.days} días"
        plan = self._ask(_PLAN_PROMPT, ask)
        if not plan.get("measurable"):
            return None
        candidates = self._candidates(plan)
        if not candidates:
            self.on_progress("Ninguna serie oficial encaja con la pregunta")
            return None
        listing = "\n".join(f"- {m.describe()}" for m in candidates)
        pick = self._ask(_PICK_PROMPT, f"{ask}\n\nSeries candidatas:\n{listing}")
        chosen = next((m for m in candidates if m.id == str(pick.get("id") or "")), None)
        if chosen is None:
            self.on_progress("Ninguna serie oficial mide exactamente lo que se pregunta")
            return None
        target = parse_date(str(pick.get("date") or "")) or today + horizon
        try:
            scale = float(pick.get("scale") or 1.0)
        except (TypeError, ValueError):
            scale = 1.0
        if not math.isfinite(scale) or scale == 0:
            scale = 1.0
        source = self.sources[chosen.source]
        series = source.fetch(chosen.id)
        if len(series.points) < MIN_POINTS:
            self.on_progress(f"La serie {chosen.id} tiene muy pocos datos")
            return None
        try:
            projection = project(series.points, target)
        except ValueError:
            return None
        if projection.steps > MAX_STEPS:
            self.on_progress(f"La serie {chosen.id} queda demasiado lejos de la fecha")
            return None
        self.on_progress(f"Serie oficial encontrada: {series.meta.describe()}")
        return SeriesMatch(series, target, scale, projection, str(pick.get("why") or ""))

    def voice(
        self,
        match: SeriesMatch,
        question: str,
        labels: list[str],
        bins: numeric.Bins | None = None,
    ) -> SeriesVoice | None:
        """La previsión de la serie sobre los escenarios de la pregunta, si se puede."""
        if bins is not None and list(bins) == list(labels):
            return SeriesVoice(match, outcomes_for_bins(match, bins))
        if len(labels) != 2:
            return None
        data = self._ask(
            _THRESHOLD_PROMPT,
            f"Pregunta: {question}\nEscenarios (etiquetas exactas): "
            + json.dumps(labels, ensure_ascii=False),
        )
        try:
            threshold = float(data.get("threshold"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        above = str(data.get("above") or "")
        if above not in labels or not math.isfinite(threshold):
            return None
        return SeriesVoice(match, outcomes_for_threshold(match, labels, threshold, above))


class SeriesExperiment:
    """La voz de los datos como variante de la Práctica: el comité de siempre más ella."""

    name = "series"

    def __init__(self, finder: SeriesFinder) -> None:
        self.finder = finder

    def run(self, trial):
        from oraqlo.experiments import Variant
        from oraqlo.forecaster.committee import combine

        self.finder.on_progress = trial.progress
        match = self.finder.find(trial.question, trial.horizon)
        if match is None:
            return None
        voice = self.finder.voice(match, trial.question, trial.labels)
        if voice is None:
            return None
        draws = [(m, d) for m, d, _data in trial.answers]
        outcomes, _per = combine([*draws, (SERIES_VOICE, voice.outcomes)], trial.weights)
        return Variant(
            outcomes=outcomes, voices={SERIES_VOICE: voice.outcomes}, notes=[voice.note()]
        )


def default_sources() -> list[SeriesSource]:
    from oraqlo.data.fred import FredSource
    from oraqlo.data.worldbank import WorldBankSource

    return [FredSource(), WorldBankSource()]
