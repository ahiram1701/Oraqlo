# Changelog

## [0.25.3](https://github.com/ahiram1701/Oraqlo/compare/v0.25.2...v0.25.3) (2026-12-23)


### Correcciones

* el actualizador reintenta sin red y no deja errores caducados ([#141](https://github.com/ahiram1701/Oraqlo/issues/141)) ([2ee8c09](https://github.com/ahiram1701/Oraqlo/commit/2ee8c091c3fcab6392a4f52de50dee0e11e78bb0))

## [0.25.2](https://github.com/ahiram1701/Oraqlo/compare/v0.25.1...v0.25.2) (2026-12-22)


### Correcciones

* la vigilancia no vuelve a predecir lo que ya se sabe ([#138](https://github.com/ahiram1701/Oraqlo/issues/138)) ([de1d98c](https://github.com/ahiram1701/Oraqlo/commit/de1d98c386b053f8353091997c8cddd967735388))
* post_hoc se decide al guardar y la misma regla repasa lo ya resuelto ([#140](https://github.com/ahiram1701/Oraqlo/issues/140)) ([e9f96e9](https://github.com/ahiram1701/Oraqlo/commit/e9f96e990d4408a2e3f224dfcbdafd6de47eba49))

## [0.25.1](https://github.com/ahiram1701/Oraqlo/compare/v0.25.0...v0.25.1) (2026-12-11)


### Correcciones

* «Preguntar» investiga a ciegas, como la Práctica ([#133](https://github.com/ahiram1701/Oraqlo/issues/133)) ([2352298](https://github.com/ahiram1701/Oraqlo/commit/2352298999ded8cd9a6a4f9a501ce4a2994a4dba))

## [0.25.0](https://github.com/ahiram1701/Oraqlo/compare/v0.24.0...v0.25.0) (2026-12-10)


### Novedades

* cada hecho investigado lleva su fecha y se avisa de lo desfasado ([#129](https://github.com/ahiram1701/Oraqlo/issues/129)) ([4f82731](https://github.com/ahiram1701/Oraqlo/commit/4f827315d330543f87b5479d4429b481023015c2))
* experimentos emparejados para probar mejoras en las mismas preguntas ([#126](https://github.com/ahiram1701/Oraqlo/issues/126)) ([4708094](https://github.com/ahiram1701/Oraqlo/commit/470809425a643ad7a1f7182a182450b9ae1fbbbd))
* la visión interna y el abogado del diablo buscan sus propios datos ([#131](https://github.com/ahiram1701/Oraqlo/issues/131)) ([70ed791](https://github.com/ahiram1701/Oraqlo/commit/70ed791920d67c5a6dec508bdbd87bdccb23156b))
* series oficiales (FRED y Banco Mundial) como dato y voz del comité ([#132](https://github.com/ahiram1701/Oraqlo/issues/132)) ([e36cd4d](https://github.com/ahiram1701/Oraqlo/commit/e36cd4d11468d5c25021192d19e15ba78bda724a))
* sesgo de Platt en las binarias de sí/no, solo si el historial lo pide ([#130](https://github.com/ahiram1701/Oraqlo/issues/130)) ([1419256](https://github.com/ahiram1701/Oraqlo/commit/141925633a12bd46e9719ca529464e6a930ba389))
* supervisor que investiga los desacuerdos del comité ([#128](https://github.com/ahiram1701/Oraqlo/issues/128)) ([8859393](https://github.com/ahiram1701/Oraqlo/commit/88593932282e8325cde16042df5db00305b25aef))

## [0.24.0](https://github.com/ahiram1701/Oraqlo/compare/v0.23.0...v0.24.0) (2026-12-09)


### Novedades

* copia de seguridad de tus predicciones y objetivos ([#125](https://github.com/ahiram1701/Oraqlo/issues/125)) ([9cdbb06](https://github.com/ahiram1701/Oraqlo/commit/9cdbb063c457aea2c75b7ab84a5222d8a821778a))
* las preguntas de cantidad también se puntúan por lo cerca que se quedan ([#124](https://github.com/ahiram1701/Oraqlo/issues/124)) ([5ef2d46](https://github.com/ahiram1701/Oraqlo/commit/5ef2d46f3379ca827c07eb176c9b2969e0ef1e37))


### Correcciones

* si el comité no puede reunirse, la previsión lo dice ([#119](https://github.com/ahiram1701/Oraqlo/issues/119)) ([9c9d469](https://github.com/ahiram1701/Oraqlo/commit/9c9d469fb4f750126d14acd7f12de5c73ad69efb))


### Refactorización

* cada dominio de la API en su propio router ([#121](https://github.com/ahiram1701/Oraqlo/issues/121)) ([e1c46c4](https://github.com/ahiram1701/Oraqlo/commit/e1c46c426d86243d87826890d1ec776c531d81fe))
* la vigilancia y las predicciones guardadas salen de core.py ([#122](https://github.com/ahiram1701/Oraqlo/issues/122)) ([775d53b](https://github.com/ahiram1701/Oraqlo/commit/775d53b47ce9f64ad850a331ca0f0d0efb3f037a))

## [0.23.0](https://github.com/ahiram1701/Oraqlo/compare/v0.22.0...v0.23.0) (2026-12-04)


### Novedades

* la mezcla con el mercado se corrige con lo que enseña la Práctica ([#115](https://github.com/ahiram1701/Oraqlo/issues/115)) ([8593600](https://github.com/ahiram1701/Oraqlo/commit/8593600eac2209da343b1663b9051c0f07a1282d))


### Correcciones

* los trabajos largos ya no pisan lo que haces mientras tanto ([#114](https://github.com/ahiram1701/Oraqlo/issues/114)) ([98797c4](https://github.com/ahiram1701/Oraqlo/commit/98797c45ef5afad8f01195d9e5cab66396eee3d9))


### Rendimiento

* la lista de predicciones y la Práctica pesan y se sondean mucho menos ([#116](https://github.com/ahiram1701/Oraqlo/issues/116)) ([f18e03a](https://github.com/ahiram1701/Oraqlo/commit/f18e03aeb98780e30aa64f6c8b244b357bab0e7b))

## [0.22.0](https://github.com/ahiram1701/Oraqlo/compare/v0.21.0...v0.22.0) (2026-11-30)


### Novedades

* la Práctica entrena también a medio plazo, con Manifold y varias opciones ([#112](https://github.com/ahiram1701/Oraqlo/issues/112)) ([b85bc06](https://github.com/ahiram1701/Oraqlo/commit/b85bc0627a763311f80abc523a0af7ea3fe24889))

## [0.21.0](https://github.com/ahiram1701/Oraqlo/compare/v0.20.0...v0.21.0) (2026-11-30)


### Novedades

* el mercado pesa lo que ha demostrado y el comité se compara en igualdad ([#111](https://github.com/ahiram1701/Oraqlo/issues/111)) ([9b5b241](https://github.com/ahiram1701/Oraqlo/commit/9b5b2413bb8a1539edfb6c1177e6429ae5d79ba6))
* Oraqlo busca cómo acabaron tus predicciones y te lo propone ([#109](https://github.com/ahiram1701/Oraqlo/issues/109)) ([4a2b011](https://github.com/ahiram1701/Oraqlo/commit/4a2b0112572b76627b18fc446d3008a8f00be30f))

## [0.20.0](https://github.com/ahiram1701/Oraqlo/compare/v0.19.2...v0.20.0) (2026-11-30)


### Novedades

* el duelo con el mercado va a ciegas y dice su margen ([#108](https://github.com/ahiram1701/Oraqlo/issues/108)) ([d405a3f](https://github.com/ahiram1701/Oraqlo/commit/d405a3f9b1a932161e006710d82af004d62bf131))


### Correcciones

* la vigilancia avisa cuando debe y Oraqlo deja de preguntar sin fin ([#106](https://github.com/ahiram1701/Oraqlo/issues/106)) ([c29e87f](https://github.com/ahiram1701/Oraqlo/commit/c29e87f2d967f6e2b760c3568305715c9850ea00))

## [0.19.2](https://github.com/ahiram1701/Oraqlo/compare/v0.19.1...v0.19.2) (2026-11-27)


### Correcciones

* la próxima pasada cuenta desde la última, sea manual o automática ([#102](https://github.com/ahiram1701/Oraqlo/issues/102)) ([e76a988](https://github.com/ahiram1701/Oraqlo/commit/e76a988fbe1f67f289ff2efd780a7be1db5feca4))

## [0.19.1](https://github.com/ahiram1701/Oraqlo/compare/v0.19.0...v0.19.1) (2026-11-27)


### Correcciones

* «Última pasada» refleja las pasadas manuales ([#100](https://github.com/ahiram1701/Oraqlo/issues/100)) ([ca503fd](https://github.com/ahiram1701/Oraqlo/commit/ca503fd7497146a69d07e5976f83c2c1354b64a6))

## [0.19.0](https://github.com/ahiram1701/Oraqlo/compare/v0.18.2...v0.19.0) (2026-11-27)


### Novedades

* la Práctica se entiende también con lector de pantalla ([#97](https://github.com/ahiram1701/Oraqlo/issues/97)) ([295df84](https://github.com/ahiram1701/Oraqlo/commit/295df84001b529762090188f010884f5c2d0ebe8))


### Correcciones

* el servidor ya no trata a «testclient» como un cliente local ([#94](https://github.com/ahiram1701/Oraqlo/issues/94)) ([d78f0e0](https://github.com/ahiram1701/Oraqlo/commit/d78f0e0499b4f2a372f1413e565729c940e0ef9e))
* la Práctica aguanta fallos aislados y usa la fuente correcta para el consejo ([#91](https://github.com/ahiram1701/Oraqlo/issues/91)) ([bf555c2](https://github.com/ahiram1701/Oraqlo/commit/bf555c265c91a04a4f3745690a87f9065b63ff90))


### Rendimiento

* reintentos de red, list_open que excluye y caché de /api/practice ([#93](https://github.com/ahiram1701/Oraqlo/issues/93)) ([366dd9a](https://github.com/ahiram1701/Oraqlo/commit/366dd9a189aae00b3a85b7cc2aa50ed50c436353))

## [0.18.2](https://github.com/ahiram1701/Oraqlo/compare/v0.18.1...v0.18.2) (2026-11-26)


### Correcciones

* la Práctica distingue los mercados vencidos que Polymarket aún cotiza ([#89](https://github.com/ahiram1701/Oraqlo/issues/89)) ([c8d6434](https://github.com/ahiram1701/Oraqlo/commit/c8d6434047afc4d7ce38b5c5c0e2d668693add7b))

## [0.18.1](https://github.com/ahiram1701/Oraqlo/compare/v0.18.0...v0.18.1) (2026-11-23)


### Correcciones

* la Práctica descarta mercados anulados y explica las que esperan a Polymarket ([#87](https://github.com/ahiram1701/Oraqlo/issues/87)) ([a2fe86e](https://github.com/ahiram1701/Oraqlo/commit/a2fe86eae00354e0bc16b56655cd4a21bb4fc04e))

## [0.18.0](https://github.com/ahiram1701/Oraqlo/compare/v0.17.0...v0.18.0) (2026-11-21)


### Novedades

* el comité escucha más a quien más acierta ([c630176](https://github.com/ahiram1701/Oraqlo/commit/c630176c4ecde3a0fee86b2baa970b69e7cb03e2))

## [0.17.0](https://github.com/ahiram1701/Oraqlo/compare/v0.16.0...v0.17.0) (2026-11-18)


### Novedades

* navegación móvil más clara y Precisión en una sola pestaña ([58a079e](https://github.com/ahiram1701/Oraqlo/commit/58a079eadaf0d578bbcd98494ba8b98cb30ed988))

## [0.16.0](https://github.com/ahiram1701/Oraqlo/compare/v0.15.0...v0.16.0) (2026-11-18)


### Novedades

* todas las claves y APIs se configuran desde Ajustes ([6ca6182](https://github.com/ahiram1701/Oraqlo/commit/6ca6182e339b1e2f8c752b4bec886bb55d117e50))


### Documentación

* Mis APIs y claves desde Ajustes en la arquitectura ([b6c7faf](https://github.com/ahiram1701/Oraqlo/commit/b6c7faf3283dce306c57a33467d46a5faaae05bd))

## [0.15.0](https://github.com/ahiram1701/Oraqlo/compare/v0.14.0...v0.15.0) (2026-11-18)


### Novedades

* Oraqlo predice con mercados, vigila solo y dice qué cambiaría su consejo ([d6c7d37](https://github.com/ahiram1701/Oraqlo/commit/d6c7d37db4a6fb37a73633f162e5450f67a61068))

## [0.14.0](https://github.com/ahiram1701/Oraqlo/compare/v0.13.1...v0.14.0) (2026-11-18)


### Novedades

* Oraqlo predice con un comité de modelos y aprende con más cuidado ([#74](https://github.com/ahiram1701/Oraqlo/issues/74)) ([645bf70](https://github.com/ahiram1701/Oraqlo/commit/645bf70898720cb81631267395dbab6d27bc362a))

## [0.13.1](https://github.com/ahiram1701/Oraqlo/compare/v0.13.0...v0.13.1) (2026-11-18)


### Correcciones

* Práctica y Calibración cuentan lo mismo y en la misma escala ([#72](https://github.com/ahiram1701/Oraqlo/issues/72)) ([1ab0bcc](https://github.com/ahiram1701/Oraqlo/commit/1ab0bcc9f871810332894b31c389b19c03e430ef))

## [0.13.0](https://github.com/ahiram1701/Oraqlo/compare/v0.12.1...v0.13.0) (2026-11-17)


### Novedades

* Oraqlo te pregunta lo que internet no sabe ([#70](https://github.com/ahiram1701/Oraqlo/issues/70)) ([08654d2](https://github.com/ahiram1701/Oraqlo/commit/08654d21e76f86d81d58269aa27a620d0d5a15e0))

## [0.12.1](https://github.com/ahiram1701/Oraqlo/compare/v0.12.0...v0.12.1) (2026-11-17)


### Correcciones

* dos detalles de Ajustes ([#68](https://github.com/ahiram1701/Oraqlo/issues/68)) ([bde8e6f](https://github.com/ahiram1701/Oraqlo/commit/bde8e6fd71eeea5e6b4c50acded179e4356b0d8c))

## [0.12.0](https://github.com/ahiram1701/Oraqlo/compare/v0.11.0...v0.12.0) (2026-11-17)


### Novedades

* editar los roles sin escribir nombres de modelo ([#65](https://github.com/ahiram1701/Oraqlo/issues/65)) ([a9ea63a](https://github.com/ahiram1701/Oraqlo/commit/a9ea63a6a4785980062baff0fd5c59a1f3484ce8))
* Ollama en la nube sin líos ([#64](https://github.com/ahiram1701/Oraqlo/issues/64)) ([56e9924](https://github.com/ahiram1701/Oraqlo/commit/56e9924855fd704547f4404c146beb3c697009f0))


### Correcciones

* previsiones más certeras ([#66](https://github.com/ahiram1701/Oraqlo/issues/66)) ([f08a88c](https://github.com/ahiram1701/Oraqlo/commit/f08a88ccfb205a439db855452ba015b71c37f6f1))

## [0.11.0](https://github.com/ahiram1701/Oraqlo/compare/v0.10.0...v0.11.0) (2026-11-17)


### Novedades

* respuestas que se entienden ([#62](https://github.com/ahiram1701/Oraqlo/issues/62)) ([504b32c](https://github.com/ahiram1701/Oraqlo/commit/504b32c7006a648ed5717e00ec48129a43c635f3))

## [0.10.0](https://github.com/ahiram1701/Oraqlo/compare/v0.9.0...v0.10.0) (2026-11-16)


### Novedades

* Práctica, duelo a duelo contra el mercado ([#60](https://github.com/ahiram1701/Oraqlo/issues/60)) ([33d7b3b](https://github.com/ahiram1701/Oraqlo/commit/33d7b3b3c7d2579c48b46ce7a297b9eff0daf7a5))


### Correcciones

* pulido de lo añadido en la 0.8 y la 0.9 ([#59](https://github.com/ahiram1701/Oraqlo/issues/59)) ([6690182](https://github.com/ahiram1701/Oraqlo/commit/6690182dbf71e0bdb1ef4466c5c14dfc7b2df7f3))
* tras actualizar, la ventana vieja se reemplaza sola ([#58](https://github.com/ahiram1701/Oraqlo/issues/58)) ([9b5c537](https://github.com/ahiram1701/Oraqlo/commit/9b5c537cbcf30a0f5c91c8f6546114254fa0a127))

## [0.9.0](https://github.com/ahiram1701/Oraqlo/compare/v0.8.0...v0.9.0) (2026-11-16)


### Novedades

* Calibración que se entiende ([#55](https://github.com/ahiram1701/Oraqlo/issues/55)) ([63b034f](https://github.com/ahiram1701/Oraqlo/commit/63b034f39242d84de222195eee8f37e8f5bb9dc8))
* el análisis responde a la pregunta y el horizonte se elige libremente ([#53](https://github.com/ahiram1701/Oraqlo/issues/53)) ([63db931](https://github.com/ahiram1701/Oraqlo/commit/63db931d411634af7fd7ac805c0521d8e4a634ec))
* filtrar y ordenar en todas las listas ([#54](https://github.com/ahiram1701/Oraqlo/issues/54)) ([b7f8044](https://github.com/ahiram1701/Oraqlo/commit/b7f804418057e7edae73a773512053b63bde0e22))


### Correcciones

* abrir la app en su raíz también pide la versión al servidor ([#57](https://github.com/ahiram1701/Oraqlo/issues/57)) ([0f0bfea](https://github.com/ahiram1701/Oraqlo/commit/0f0bfea85540a89370899b39e8c9a413deec89d3))
* el aviso de actualización no se queda fijo ([#52](https://github.com/ahiram1701/Oraqlo/issues/52)) ([d79d788](https://github.com/ahiram1701/Oraqlo/commit/d79d7884dea7f0760fd88e341db007dcff6f69e8))

## [0.8.0](https://github.com/ahiram1701/Oraqlo/compare/v0.7.0...v0.8.0) (2026-11-16)


### Novedades

* análisis completo calibrado y predicciones que no se olvidan ([#50](https://github.com/ahiram1701/Oraqlo/issues/50)) ([fbd0d4c](https://github.com/ahiram1701/Oraqlo/commit/fbd0d4ca75f83cfdd6cb5c24095843ffcb540b11))


### Correcciones

* la ventana y la interfaz se ponen al día tras actualizar ([#48](https://github.com/ahiram1701/Oraqlo/issues/48)) ([44251a2](https://github.com/ahiram1701/Oraqlo/commit/44251a2222a2a7ec9a4439ea354c22bfdfd6d9e5))
* no perder resoluciones y reintentar lo interrumpido ([#49](https://github.com/ahiram1701/Oraqlo/issues/49)) ([56f6115](https://github.com/ahiram1701/Oraqlo/commit/56f611590dfc331580133d5db0f2a1b9c93a3f13))

## [0.7.0](https://github.com/ahiram1701/Oraqlo/compare/v0.6.0...v0.7.0) (2026-11-16)


### Novedades

* clave de búsqueda web en Ajustes, con cualquier modelo de IA ([#44](https://github.com/ahiram1701/Oraqlo/issues/44)) ([363be12](https://github.com/ahiram1701/Oraqlo/commit/363be1210b7d393e05adefdbe5ee36a498fc1f31))
* previsiones más fiables, que aprenden de su historial ([#45](https://github.com/ahiram1701/Oraqlo/issues/45)) ([720af03](https://github.com/ahiram1701/Oraqlo/commit/720af0373accabbdd0d563da400d1a38d713d0dc))
* resultados más claros, cancelar análisis y errores entendibles ([#46](https://github.com/ahiram1701/Oraqlo/issues/46)) ([3b1215b](https://github.com/ahiram1701/Oraqlo/commit/3b1215b34980f2b35ebd588d1c53ecbfb400a6ec))

## [0.6.0](https://github.com/ahiram1701/Oraqlo/compare/v0.5.7...v0.6.0) (2026-11-16)


### Novedades

* nueva interfaz más clara y fácil de usar ([#42](https://github.com/ahiram1701/Oraqlo/issues/42)) ([7d903c1](https://github.com/ahiram1701/Oraqlo/commit/7d903c1e7bf55388f5a7f605f0cfc3e619ef491a))

## [0.5.7](https://github.com/ahiram1701/Oraqlo/compare/v0.5.6...v0.5.7) (2026-11-16)


### Correcciones

* el servidor arranca en prioridad normal de verdad ([#40](https://github.com/ahiram1701/Oraqlo/issues/40)) ([d4096cb](https://github.com/ahiram1701/Oraqlo/commit/d4096cb7b30cdde57b60cf68579baf1f60d07978))

## [0.5.6](https://github.com/ahiram1701/Oraqlo/compare/v0.5.5...v0.5.6) (2026-11-16)


### Correcciones

* servidor, pip y tarea en prioridad normal ([#37](https://github.com/ahiram1701/Oraqlo/issues/37)) ([2ac6390](https://github.com/ahiram1701/Oraqlo/commit/2ac6390c33cd7cd589d6b1a15b65872beb5beb85))

## [0.5.5](https://github.com/ahiram1701/Oraqlo/compare/v0.5.4...v0.5.5) (2026-11-16)


### Correcciones

* **updater:** si gh attestation no responde, la procedencia queda como no comprobable ([#35](https://github.com/ahiram1701/Oraqlo/issues/35)) ([84faf16](https://github.com/ahiram1701/Oraqlo/commit/84faf16787f725b25aabd00c55333955faadb21a))

## [0.5.4](https://github.com/ahiram1701/Oraqlo/compare/v0.5.3...v0.5.4) (2026-11-16)


### Correcciones

* **updater:** una instalación que tarda demasiado es un error visible ([#33](https://github.com/ahiram1701/Oraqlo/issues/33)) ([9901b05](https://github.com/ahiram1701/Oraqlo/commit/9901b0505b9de66975409169427c1887e18aaa16))

## [0.5.3](https://github.com/ahiram1701/Oraqlo/compare/v0.5.2...v0.5.3) (2026-11-16)


### Correcciones

* notificaciones que llegan de verdad, más seguridad, fiabilidad y UX ([#31](https://github.com/ahiram1701/Oraqlo/issues/31)) ([33b4ddc](https://github.com/ahiram1701/Oraqlo/commit/33b4ddc47bb7df6bf6ff4619edf4b9fb7f5ca8a1))

## [0.5.2](https://github.com/ahiram1701/Oraqlo/compare/v0.5.1...v0.5.2) (2026-11-16)


### Correcciones

* **pwa:** el service worker se retira solo si otra app ocupa su dirección ([#29](https://github.com/ahiram1701/Oraqlo/issues/29)) ([06338dd](https://github.com/ahiram1701/Oraqlo/commit/06338dd561cf1641e39f94fd517f957872a1bf22))

## [0.5.1](https://github.com/ahiram1701/Oraqlo/compare/v0.5.0...v0.5.1) (2026-11-16)


### Correcciones

* Oraqlo en su propio puerto de Tailscale y lanzador que se actualiza solo ([#27](https://github.com/ahiram1701/Oraqlo/issues/27)) ([b7bc299](https://github.com/ahiram1701/Oraqlo/commit/b7bc299c3ffccc9789cddd568c9d54a09f1a0214))

## [0.5.0](https://github.com/ahiram1701/Oraqlo/compare/v0.4.0...v0.5.0) (2026-11-16)


### Novedades

* Oraqlo como app nativa de Windows (ventana propia, bandeja y avisos) ([#25](https://github.com/ahiram1701/Oraqlo/issues/25)) ([6c29e63](https://github.com/ahiram1701/Oraqlo/commit/6c29e6362d71c8bcafb97665863366c570387e7d))

## [0.4.0](https://github.com/ahiram1701/Oraqlo/compare/v0.3.0...v0.4.0) (2026-11-16)


### Novedades

* instalador Oraqlo-Setup.exe y configuración completa desde la app ([#23](https://github.com/ahiram1701/Oraqlo/issues/23)) ([2a67904](https://github.com/ahiram1701/Oraqlo/commit/2a67904a215f18e7e9ae6e31714727ded00096e8))

## [0.3.0](https://github.com/ahiram1701/Oraqlo/compare/v0.2.2...v0.3.0) (2026-11-16)


### Novedades

* puerto automático y configurable desde Ajustes ([#21](https://github.com/ahiram1701/Oraqlo/issues/21)) ([6e72ba7](https://github.com/ahiram1701/Oraqlo/commit/6e72ba77997ce904ceaaf7a7084bca2d66f8f43a))

## [0.2.2](https://github.com/ahiram1701/Oraqlo/compare/v0.2.1...v0.2.2) (2026-11-16)


### Correcciones

* no anunciar como novedad la versión que ya está corriendo ([#19](https://github.com/ahiram1701/Oraqlo/issues/19)) ([45757fb](https://github.com/ahiram1701/Oraqlo/commit/45757fbce6884c402e5c30b220e595fb3c34e21e))

## [0.2.1](https://github.com/ahiram1701/Oraqlo/compare/v0.2.0...v0.2.1) (2026-11-16)


### Correcciones

* no confundir otra app en el puerto con Oraqlo e instalar sin clonar ([#16](https://github.com/ahiram1701/Oraqlo/issues/16)) ([b0b905a](https://github.com/ahiram1701/Oraqlo/commit/b0b905a45bdfb7d388c774ab5338a9ad23605a7b))

## [0.2.0](https://github.com/ahiram1701/Oraqlo/compare/v0.1.0...v0.2.0) (2026-11-16)


### Novedades

* app web React + TypeScript instalable como PWA, con notificaciones push (Fase 3) ([#10](https://github.com/ahiram1701/Oraqlo/issues/10)) ([865c973](https://github.com/ahiram1701/Oraqlo/commit/865c973a281c5cb884197dbe9bcc365eb55f88d6))
* despliegue en Windows con Tailscale y auto-actualización con rollback (Fases 4 y 4b) ([#11](https://github.com/ahiram1701/Oraqlo/issues/11)) ([a63b63a](https://github.com/ahiram1701/Oraqlo/commit/a63b63a28c15f88f3d86ab80685163ee2f4a1d04))
* núcleo renovado — LLM multi-proveedor, config por rol y SQLite (Fase 1) ([#7](https://github.com/ahiram1701/Oraqlo/issues/7)) ([0a0ece2](https://github.com/ahiram1701/Oraqlo/commit/0a0ece293ad177010ba41737bde246f56554fcee))
* servidor web con jobs persistentes, SSE y auth Tailscale (Fase 2) ([#9](https://github.com/ahiram1701/Oraqlo/issues/9)) ([c27b9d8](https://github.com/ahiram1701/Oraqlo/commit/c27b9d855a3578d71bb2234508d8b351439009a5))


### Correcciones

* etiquetas de release vX.Y.Z y CI fiable sobre el PR de release ([#14](https://github.com/ahiram1701/Oraqlo/issues/14)) ([f6d8d2b](https://github.com/ahiram1701/Oraqlo/commit/f6d8d2bce20ac86626ef3ad31e30b49aac4b3a5b))


### Documentación

* retirar la TUI y documentar Oraqlo 2.0 (Fase 5) ([#12](https://github.com/ahiram1701/Oraqlo/issues/12)) ([9cf0e4e](https://github.com/ahiram1701/Oraqlo/commit/9cf0e4e21f0439e4114eafd64ab534298c18f4c9))
