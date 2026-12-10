# ADR 0009 — Series oficiales como dato y como voz del comité

**Estado:** aceptado · **Fecha:** 2026-12-10

## Contexto

Lo que distingue a plataformas como Palantir Foundry no es un mejor modelo, sino conectar
**datos estructurados y vivos** con las decisiones. Hasta ahora Oraqlo solo veía texto: la
búsqueda web trae titulares y los LLM recuerdan cifras de memoria. Para preguntas que se
resuelven con una cifra oficial («¿superará el paro el 4,5% en marzo?», «¿qué inflación
tendrá México en 2026?»), la serie misma es la mejor base. Además, el `QuantForecaster`
(Holt) existía, pero no se usaba en ningún flujo.

## Decisión

- **Paquete `oraqlo/data/`**, con fuentes de series de solo lectura y una interfaz común
  (`SeriesSource`):
  - **FRED**, con la clave gratuita `FRED_API_KEY`. Se configura en Ajustes.
  - **Banco Mundial**, sin clave. No busca por texto: el modelo propone el código y aquí se
    comprueba que existe.
- **`forecaster/series.py`**:
  1. un modelo decide si la pregunta se resuelve con la cifra de una serie y propone dónde
     buscarla;
  2. con las candidatas delante, confirma cuál mide *exactamente* lo preguntado, de qué
     fecha y en qué escala («ante la duda, ninguna»);
  3. `quant.project` la proyecta con Holt hasta esa fecha, con las últimas 60
     observaciones de los últimos 15 años;
  4. la normal predictiva se reparte entre los intervalos de una pregunta de cantidad, o
     entre los lados del umbral de una de sí/no.
- La serie entra **dos veces**:
  - como **hecho fechado** en el prompt de los miembros (últimas cifras y proyección);
  - como **voz extra `series`**, cuyo peso se aprende.
- **Práctica:** corre como experimento emparejado (`series`).
- **Previsiones:** opción `series` en Ajustes, apagada hasta que el experimento la respalde.

## Consecuencias

- Una llamada más por pregunta para decidir si aplica, que casi siempre dice que no. Cuando
  aplica, una o dos más y 1–3 consultas a la fuente.
- Holt solo extrapola la tendencia: no sabe de cambios de régimen ni de anuncios. Por eso es
  una voz entre varias y no la respuesta.
- La desviación tiene un suelo (una cuarta parte de lo que la serie se mueve entre
  observaciones), para que una serie muy regular no dé certezas.
- Ampliable: cualquier `SeriesSource` nueva (INE, Eurostat, Banxico…) entra sin tocar el
  resto.
