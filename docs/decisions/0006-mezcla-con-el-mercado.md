# ADR 0006 — Cuota del mercado y pesos en igualdad de condiciones

**Estado:** aceptado · **Fecha:** 2026-11-29

## Contexto

Con 336 duelos de Práctica resueltos (171 grupos de preguntas distintas):

- El mercado entraba como **una voz más** del comité, con un 20% aproximado del peso, aunque acierta
  tanto o más que todos los modelos juntos (Brier 0,318 frente a 0,328).
- Todo el déficit de Oraqlo estaba en las preguntas con favorito claro (≥90% en el mercado).
- Los pesos comparaban modelos en **preguntas distintas**: a quien le tocaron las fáciles
  parecía mejor. Además, un mismo modelo con otro nombre empezaba de cero.

## Decisión

- **Dos pasos**: primero se combinan los modelos (y la estimación por partes); después se
  mezclan con el mercado según una **cuota** aprendida de los duelos limpios, encogida
  hacia 0,6 contando grupos de preguntas (`memory/blend.py`). Las plataformas sin
  historial empiezan en 0,5.
- **Sin recalibración encima** cuando hay mercado, y esas previsiones no enseñan a
  recalibrar: así `raw_of` sigue siendo reversible.
- **Pesos en las mismas preguntas** (`committee.fair_advantages`) y un solo historial por
  modelo (`canonical_model`).
- Si los modelos y el mercado discrepan 20 puntos o más, se avisa en los supuestos.
- **La Práctica sigue a ciegas.**

## Evidencia y límites

En validación temporal (cada duelo con la cuota conocida al predecirlo), sin los duelos
que citan un mercado (n = 220): mezcla 0,302 · mercado 0,306 · Oraqlo 0,331. La mezcla es
mejor en promedio que ambos, pero el intervalo de la diferencia **aún cruza el cero**. Se
puede seguir en Precisión → «¿Qué funciona mejor?».

Se descartó revisar con otra llamada al modelo cuando discrepan y subir la cuota a 0,85: en los
26 casos con 20 puntos o más de diferencia no mejoraba.

Los pesos corregidos apenas cambian el Brier (0,329 frente a 0,330 con pesos iguales): es
una corrección, no una mejora de precisión.

## Consecuencias

- (+) Donde hay mercado, el error de los favoritos claros baja mucho (0,17 → 0,03).
- (−) Entre el 75% y el 90%, Oraqlo solo iba algo mejor (0,218 frente a 0,227).
- (−) La cuota se aprende de preguntas cortas y binarias; puede no valer igual a largo plazo.
