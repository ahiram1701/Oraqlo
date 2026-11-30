"""El duelo de la Práctica es a ciegas: que no se cuele lo que dice el rival.

Bloquear la web de Polymarket no basta: su precio aparece también en noticias, agregadores
y otras plataformas de predicción. Aquí viven las dos defensas:

- al investigar, se descartan esas webs y, de las demás, las frases que citan un mercado
  de predicción;
- de lo ya predicho, se marcan las previsiones cuyos supuestos citan uno.

Las cuotas deportivas, las encuestas y las cifras publicadas SÍ valen: son datos que
cualquiera puede ver, no la respuesta del rival.
"""

from __future__ import annotations

import re

from oraqlo.forecaster.base import Forecast

# Plataformas de predicción: ni como fuente ni como cita.
BLIND_DOMAINS = (
    "polymarket.com",
    "kalshi.com",
    "manifold.markets",
    "metaculus.com",
    "predictit.org",
    "insightprediction.com",
    "limitless.exchange",
    "polymarketanalytics.com",
    "electionbettingodds.com",
    "adjacent.news",
    "oddpool.com",
)
MENTION = re.compile(
    r"polymarket|kalshi|manifold markets|metaculus|predictit"
    r"|prediction[- ]markets?|mercados? de predicci[oó]n",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.!?…])\s+|\n+")
# Notas que pone Oraqlo, no el modelo (la del comité nombra la voz del mercado).
_OWN_NOTES = ("Comité de ", "Recalibrado ", "Mercado de predicción ", "Sin datos concretos")


def redact(text: str) -> str:
    """El texto sin las frases que citan un mercado de predicción."""
    if not MENTION.search(text):
        return text
    kept = [s for s in _SENTENCE.split(text) if s.strip() and not MENTION.search(s)]
    return " ".join(kept)


def contaminated(forecast: Forecast) -> bool:
    """La previsión cita un mercado de predicción: quizá vio el precio del rival. Es un
    indicio, no una prueba (puede decir que NO lo usó)."""
    return any(
        MENTION.search(a) for a in forecast.assumptions if not a.lstrip().startswith(_OWN_NOTES)
    )
