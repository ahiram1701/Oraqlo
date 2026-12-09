# ADR 0007 — Puntuar las preguntas de cantidad con RPS, además de Brier

**Estado:** aceptado · **Fecha:** 2026-12-09

## Contexto

Las preguntas de cantidad («¿cuántos…?») se reparten en intervalos contiguos y ordenados
(`forecaster/numeric.py`), y se puntúan con el mismo Brier que las demás. Pero el Brier no
sabe que los intervalos van en orden: si sale «menos de 10», poner el 100% en «de 10 a 20»
puntúa igual de mal que ponerlo en «20 o más». Por eso en `ARCHITECTURE.md` figuraba como
fuera de alcance puntuar las previsiones continuas con CRPS.

El CRPS de verdad necesita dos cosas que el ledger no guarda: una distribución continua y el
valor exacto que salió. Al resolver se escribe el número, pero solo queda el intervalo donde
cae (`label_for`).

## Decisión

- Se mide el **RPS** (*Ranked Probability Score*), la forma discreta del CRPS. Compara las
  probabilidades acumuladas de la previsión y del resultado, intervalo a intervalo y en orden.
  Se normaliza a [0, 1], donde 0 es perfecto (`numeric.rps`).
- La referencia es el RPS de repartir por igual (`numeric.chance_rps`). Así sale en la misma
  escala de «% mejor que el azar» que el resto de Calibración (`scorecard.quantity_score`).
- **El Brier no cambia.** Sigue siendo la nota de todas las previsiones, la que mueve los
  pesos del comité, la recalibración y los duelos. El RPS se muestra al lado, solo para las
  preguntas de cantidad, junto con el Brier de esas mismas preguntas para compararlos.
- No hace falta migrar nada: los intervalos ya viajan en un supuesto de cada previsión, así
  que el RPS se calcula también sobre lo ya resuelto.

## Consecuencias

- (+) Se ve si Oraqlo se queda cerca en las cantidades aunque falle el intervalo exacto.
- (+) Sin migración, y la historia de calibración no se toca.
- (−) Dentro de un intervalo no distingue: acertar el borde o el centro puntúa igual.
- (−) Los intervalos abiertos de los extremos cuentan como un paso más, por lejos que quede
  el valor. El CRPS completo queda pendiente de guardar el valor exacto al resolver.
