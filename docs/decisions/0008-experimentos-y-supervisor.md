# ADR 0008 — Experimentos emparejados y supervisor de desacuerdos

**Estado:** aceptado · **Fecha:** 2026-12-10

## Contexto

En los duelos a ciegas, Oraqlo saca un Brier de 0.331 y el mercado de 0.306 (ADR 0006). Con
unos 220 duelos limpios, el intervalo de cualquier diferencia es tan ancho que ninguna mejora
se puede demostrar comparando preguntas distintas: la suerte de qué preguntas tocaron pesa
más que el cambio.

Los mejores sistemas publicados (AIA Forecaster, Bridgewater 2025; BLF, 2026) dicen igualar a
los superpronosticadores en ForecastBench. Lo que más les aporta es la búsqueda agéntica y un
**supervisor que investiga los desacuerdos** entre agentes en lugar de promediarlos.

## Decisión

- **Experimentos emparejados** (`oraqlo/experiments.py`). En la Práctica, cada variante activa
  predice la MISMA pregunta que la base, con las mismas respuestas del comité y el mismo
  acabado (templado sin datos y recalibración).
  - Se registra como `<id>::exp:<nombre>` y no cuenta en el boletín, los pesos, la
    recalibración, los duelos ni la mezcla.
  - La evaluación da la diferencia variante − base pregunta a pregunta, con un intervalo del
    95% que remuestrea plantillas.
- **Replay offline** (`memory/replay.py`). Recombina lo que ya dijo cada modelo con otras
  reglas, sin llamadas.
- **Supervisor** (`forecaster/supervisor.py`). Solo actúa si el comité discrepa: una
  diferencia de 25 puntos en algún escenario, o una desviación de los log-odds ≥ 0,5 en las
  binarias.
  - Pide al modelo en qué discrepan y qué buscar.
  - Investiga con 2–4 búsquedas dirigidas, en 2 rondas como mucho. En la Práctica, con el
    investigador a ciegas.
  - Da su estimación sobre los mismos escenarios. Entra como voz extra `supervisor` y su peso
    se aprende como el de las demás.
- En la Práctica corre como experimento por defecto (`practice.experiments = ["supervisor"]`).
  En las previsiones está **apagado** (`forecast.supervisor = false`) hasta que el experimento
  gane con un intervalo que no cruce cero.

## Consecuencias

- Coste: unas 3 llamadas más y 2–4 búsquedas, solo en las preguntas con desacuerdo.
- El supervisor ve a los demás, así que no es independiente. Por eso es una voz extra
  (`is_extra_voice`) y no entra en las medias que igualan la dificultad entre modelos.
- Toda mejora futura del motor entra igual: primero como variante, y se activa solo si gana.

## Primeros resultados offline (2026-12-10, base real del usuario)

**Replay de la combinación** (`scripts/replay_aggregation.py`): 481 preguntas resueltas con
3 o más modelos, 206 plantillas. La combinación de siempre saca un Brier de 0.2801.

| Regla | Brier | Diferencia (IC 95 %) |
|---|---|---|
| Media recortada | 0.2784 | −0.0016 [−0.0043, +0.0004] |
| Mediana | 0.2785 | −0.0015 [−0.0042, +0.0005] |
| Encogida al reparto igual | 0.2889 | +0.0089 [−0.0028, +0.0179] |

Ninguna gana con un intervalo que no cruce cero, así que **no se cambia la regla**. Se puede
repetir cuando haya más historial.

**Sesgo de Platt** (`memory/recalibration.fit_bias`): en el comité sale b = 0 sobre 375
binarias de sí/no, es decir, no tiende al «sí». Sí sale subconfiado (a = 1.25), y eso ya lo
corrige el factor de siempre. El sesgo queda listo y solo se activa si aparece con claridad:
la validación cruzada debe mejorar con una t < −1. Sin esa exigencia, con datos bien
calibrados se activaba en 1 de cada 3 simulaciones.
