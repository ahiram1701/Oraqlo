"""Datos estructurados: series oficiales (FRED, Banco Mundial) que el comité puede usar.

Los LLM razonan bien, pero sus cifras son de memoria y la búsqueda web trae titulares,
no series. Aquí viven fuentes de series temporales de solo lectura con una interfaz
común (`SeriesSource`): buscar series por texto y descargar sus observaciones. Las usa
`forecaster.series` para proyectar la cifra hasta la fecha de la pregunta.
"""

from oraqlo.data.base import Series, SeriesError, SeriesMeta, SeriesSource

__all__ = ["Series", "SeriesError", "SeriesMeta", "SeriesSource"]
