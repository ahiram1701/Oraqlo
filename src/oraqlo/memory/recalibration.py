"""Recalibración aprendida: el historial resuelto corrige las previsiones nuevas.

Por modelo de IA (o para el comité) se ajusta un único factor `a` (ver
`forecaster.aggregate.power`): a < 1 suaviza, a > 1 concentra (en un comité hace de
«extremizado» aprendido). Para no aprender ruido:

- solo cuentan sus previsiones válidas (`counts_for_score`: sin las preguntas que ya
  se sabían, que enseñarían a confiar de más);
- la pérdida es Brier + log-pérdida/4: castiga más los fallos con mucha seguridad;
- el factor se acerca a 1 con una penalización que pesa más cuantos menos casos hay;
- en las binarias de sí/no, además, un sesgo `b` en log-odds hacia el «sí» (con `a`,
  es el escalado de Platt: logit' = a·logit + b), por si el modelo tiende a creer que
  las cosas pasan más (o menos) de lo que pasan. Igual de encogido y validado;
- desde `MIN_RESOLVED` resueltas, y solo si mejora en validación cruzada (cada caso se
  predice con el `a` aprendido de los demás). Si no mejora, a = 1.

El ajuste se hace sobre las probabilidades CRUDAS (antes de recalibrar) para que
la corrección no se aplique sobre sí misma en cada vuelta. No hace falta guardarlas
aparte (ni migrar la base, lo que impediría volver a la versión anterior): cada
previsión recalibrada lleva entre sus supuestos el factor usado, y como
`power(power(p, a), 1/a) = p`, lo crudo se recupera (salvo el acotado en los extremos).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from oraqlo.events import is_post_hoc
from oraqlo.forecaster.aggregate import power
from oraqlo.forecaster.base import Forecast
from oraqlo.memory.calibration import CalibrationLedger, multiclass_brier

MIN_RESOLVED = 15
A_MIN, A_MAX, A_STEP = 0.5, 2.0, 0.05
SHRINK = 1.0  # penalización (log a)² · SHRINK / n hacia a = 1
LOG_WEIGHT = 0.25  # peso de la log-pérdida en la pérdida del ajuste
LLM_PREFIX = "llm:"
# Sufijos de fuente por tipo de pregunta (la práctica usa `llm:<modelo>` sin sufijo).
# «miembro»: lo que dijo cada modelo del comité por separado (no cuenta en el boletín).
SOURCE_KINDS = ("prevision", "objetivo", "panel", "miembro")
MEMBER_SUFFIX = ":miembro"
_NOTE_RE = re.compile(r"^Recalibrado con su historial \(factor a=(\d+(?:\.\d+)?)(?:;[^)]*)?\)")
_BIAS_RE = re.compile(r"^Recalibrado con su historial \([^)]*sesgo b=([+-]?\d+(?:\.\d+)?)")
B_MAX, B_STEP = 1.0, 0.05  # sesgo en log-odds: ±1 ya es pasar de 50% a 73%
B_SHRINK = 4.0  # penalización b² · B_SHRINK / n hacia b = 0
# La validación cruzada debe mejorar con claridad (t de las diferencias por caso por
# debajo de -B_T): con datos bien calibrados, mejorar «algo» pasa 1 de cada 3 veces por
# puro ruido; así, 1 de cada 30, y un sesgo de verdad se sigue viendo con ~100 casos.
B_T = 1.0
YES_LABELS = ("yes", "sí", "si")


def yes_label(outcomes: dict[str, float]) -> str | None:
    """El escenario «sí» de una binaria de sí/no (None en las demás: ahí no hay un lado
    que tenga sentido sesgar)."""
    if len(outcomes) != 2:
        return None
    return next((k for k in outcomes if k.strip().casefold() in YES_LABELS), None)


def shift(outcomes: dict[str, float], b: float) -> dict[str, float]:
    """Suma `b` a los log-odds del «sí» (sin «sí», no cambia nada)."""
    yes = yes_label(outcomes)
    if yes is None or b == 0.0:
        return dict(outcomes)
    from oraqlo.forecaster.aggregate import clamp

    safe = clamp(outcomes)
    p = safe[yes]
    q = 1.0 / (1.0 + math.exp(-(math.log(p / (1.0 - p)) + b)))
    return {k: (q if k == yes else 1.0 - q) for k in safe}


MIN_GROUP = 10  # resueltas de un grupo para que tenga factor propio
HORIZON_BUCKETS = ((31, "corto"), (183, "medio"))


def llm_source(model: str, kind: str | None = None) -> str:
    """Fuente con la que se registran las previsiones de un modelo."""
    return f"{LLM_PREFIX}{model}" + (f":{kind}" if kind else "")


def model_of(source: str) -> str | None:
    """Modelo de una fuente `llm:...` (los nombres de modelo pueden llevar ':')."""
    if not source.startswith(LLM_PREFIX):
        return None
    rest = source[len(LLM_PREFIX) :]
    for kind in SOURCE_KINDS:
        if rest.endswith(f":{kind}"):
            return rest[: -len(kind) - 1]
    return rest


# Bancos de preguntas de la Práctica (ver autopractice.market_tag). El principal es
# Polymarket: sus ids van sin prefijo; los de los demás, «plataforma:id».
PLATFORMS = ("polymarket", "manifold")
MARKET_SOURCE = "polymarket:mercado"  # la previsión del mercado, el rival de la Práctica
# Si el mercado ya daba ≥98,5% al predecir, el resultado ya se sabía (p. ej. un
# partido ya jugado y aún abierto en Polymarket): esa pregunta no mide nada.
DECIDED = 0.985
_MARKET_ID_RE = re.compile(r"^\[(polymarket|manifold):([A-Za-z0-9_-]+)\]")


def market_id_of(question: str) -> str | None:
    """Id del mercado de una pregunta de la Práctica («123», «manifold:abc»)."""
    match = _MARKET_ID_RE.match(question)
    if match is None:
        return None
    platform, raw = match.groups()
    return raw if platform == "polymarket" else f"{platform}:{raw}"


def platform_of(market_id: str) -> str:
    return market_id.split(":", 1)[0] if ":" in market_id else "polymarket"


def market_source(platform: str) -> str:
    """Fuente con que se registra lo que decía el mercado (el rival)."""
    return f"{platform}:mercado"


def is_market(source: str) -> bool:
    """La previsión es del mercado (el rival), no de Oraqlo."""
    return source.split(":", 1)[0] in PLATFORMS and ":" in source


def is_member(source: str) -> bool:
    """Lo que dijo un modelo del comité por separado (la previsión es la combinada)."""
    return source.endswith(MEMBER_SUFFIX)


def decided_markets(forecasts: Iterable[Forecast]) -> set[str]:
    """Mercados cuyo resultado ya se sabía cuando Oraqlo predijo."""
    return {
        mid
        for f in forecasts
        if is_market(f.source)
        and (mid := market_id_of(f.question))
        and max(f.distribution.outcomes.values(), default=0.0) >= DECIDED
    }


def counts_for_score(f: Forecast, decided: set[str]) -> bool:
    """Entra en el boletín de Oraqlo: es suya, no era una pregunta ya sabida y no se
    predijo después del evento (`post_hoc`).

    El mismo criterio que los duelos de la Práctica, para que las dos pantallas
    cuenten las mismas preguntas."""
    if is_market(f.source) or is_member(f.source) or is_post_hoc(f):
        return False
    mid = market_id_of(f.question)
    return not (mid and mid in decided)


def is_practice(source: str, question: str = "") -> bool:
    """De la Práctica: el mercado o la previsión de Oraqlo sobre un mercado.

    Se reconoce por la etiqueta del mercado en la pregunta: la fuente sola no
    basta, porque las previsiones de antes de la 0.7 eran todas `llm:<modelo>`."""
    return is_market(source) or _MARKET_ID_RE.match(question) is not None


MARKET_NOTE = "Mercado de predicción "  # supuesto de las previsiones con mercado


def uses_market(forecast: Forecast) -> bool:
    """El precio de un mercado entró en la cifra (no se recalibra ni enseña a recalibrar)."""
    return any(a.startswith(MARKET_NOTE) for a in forecast.assumptions)


def user_resolvable(source: str, question: str = "") -> bool:
    """La resuelve el usuario (no la Práctica, que se resuelve sola con el mercado)."""
    return not is_practice(source, question)


def group_key(kind: str, n_outcomes: int, horizon_days: float) -> str:
    """Grupo de calibración: tipo · binaria/múltiple · plazo («prevision·binaria·corto»)."""
    size = "binaria" if n_outcomes <= 2 else "multiple"
    term = next((name for limit, name in HORIZON_BUCKETS if horizon_days <= limit), "largo")
    return f"{kind}·{size}·{term}"


def group_of(forecast: Forecast) -> str:
    from oraqlo.memory.scorecard import forecast_kind

    return group_key(
        forecast_kind(forecast.source, forecast.question),
        len(forecast.distribution.outcomes),
        forecast.horizon.total_seconds() / 86400,
    )


@dataclass(frozen=True)
class Recalibration:
    a: float = 1.0
    n: int = 0
    brier_before: float | None = None
    brier_after: float | None = None
    # Factor propio de los grupos donde el historial dice que se comporta distinto
    # ({grupo: (a, n)}); el resto usa `a`. Ver `fit_groups`.
    groups: dict[str, tuple[float, int]] = field(default_factory=dict)
    # Sesgo hacia el «sí» en las binarias de sí/no (ver `shift`), y con cuántas se aprendió.
    b: float = 0.0
    b_n: int = 0

    @property
    def active(self) -> bool:
        return self.n >= MIN_RESOLVED and (self.a != 1.0 or bool(self.groups) or self.b != 0.0)

    def bias(self, outcomes: dict[str, float] | None = None) -> float:
        if self.n < MIN_RESOLVED or (outcomes is not None and yes_label(outcomes) is None):
            return 0.0
        return self.b

    def factor(self, group: str | None = None) -> float:
        if self.n < MIN_RESOLVED:
            return 1.0
        if group and group in self.groups:
            return self.groups[group][0]
        return self.a

    def active_for(self, group: str | None = None) -> bool:
        if self.factor(group) != 1.0:
            return True
        # El sesgo solo vale en las binarias (el grupo lo dice); sin grupo, por si acaso.
        return self.bias() != 0.0 and (group is None or "·binaria·" in group)

    def apply(self, outcomes: dict[str, float], group: str | None = None) -> dict[str, float]:
        a = self.factor(group)
        out = power(outcomes, a) if a != 1.0 else dict(outcomes)
        return shift(out, self.bias(out))

    def describe(self) -> str:
        if self.n < MIN_RESOLVED:
            return f"Aprendiendo: {self.n} de {MIN_RESOLVED} previsiones resueltas."
        extra = f" Ajuste propio en {len(self.groups)} tipo(s) de pregunta." if self.groups else ""
        if self.b:
            lean = "demasiado al «sí»" if self.b < 0 else "demasiado al «no»"
            extra += f" En las de sí/no se inclinaba {lean} ({self.b_n} resueltas)."
        if self.a == 1.0:
            return f"Bien calibrado con {self.n} resueltas: no hace falta corregir.{extra}"
        tendency = "sobreconfiado: suaviza" if self.a < 1 else "subconfiado: concentra"
        return f"Con {self.n} resueltas el modelo sale {tendency} sus probabilidades.{extra}"

    def note(self, group: str | None = None) -> str:
        """Supuesto que se añade a la previsión: auditable y reversible (ver raw_of)."""
        a = self.factor(group)
        where = f"; grupo {group}" if group and group in self.groups else ""
        if self.bias() and (group is None or "·binaria·" in group):
            where += f"; sesgo b={self.b:+.2f}"
        return f"Recalibrado con su historial (factor a={a:.2f}{where}): {self.describe()}"

    def as_dict(self) -> dict:
        return {
            "a": self.a,
            "n": self.n,
            "active": self.active,
            "min_resolved": MIN_RESOLVED,
            "brier_before": self.brier_before,
            "brier_after": self.brier_after,
            "groups": [{"group": g, "a": a, "n": n} for g, (a, n) in sorted(self.groups.items())],
            "b": self.b,
            "b_n": self.b_n,
            "summary": self.describe(),
        }


def _loss(outcomes: dict[str, float], actual: str) -> float:
    p = outcomes.get(actual, 0.0)
    return multiclass_brier(outcomes, actual) - LOG_WEIGHT * math.log(max(p, 1e-3))


GRID = [round(A_MIN + i * A_STEP, 2) for i in range(round((A_MAX - A_MIN) / A_STEP) + 1)]
ONE = GRID.index(1.0)


def tables(
    pairs: list[tuple[dict[str, float], str]],
) -> tuple[list[list[float]], list[list[float]]]:
    """(Brier, pérdida) de cada caso para cada `a` de la rejilla: lo demás son sumas."""
    briers = [[multiclass_brier(power(o, a), y) for o, y in pairs] for a in GRID]
    losses = [[_loss(power(o, a), y) for o, y in pairs] for a in GRID]
    return briers, losses


def choose(
    briers: list[list[float]],
    losses: list[list[float]],
    keep: list[int],
    target: int = ONE,
    min_n: int = MIN_RESOLVED,
) -> int:
    """Índice del `a` que aprende la regla con los casos `keep`: el de menor pérdida
    encogida hacia `target` (a = 1, o el factor global en un grupo), y solo si mejora
    el Brier en validación cruzada; si no, `target`."""
    m = len(keep)
    if m < min_n:
        return target
    grid = range(len(GRID))
    totals = [sum(losses[g][j] for j in keep) for g in grid]
    anchor = math.log(GRID[target])
    # Fijos en todas las vueltas: la validación cruzada llama a `best` una vez por caso.
    penalty = [SHRINK * (math.log(a) - anchor) ** 2 for a in GRID]
    distance = [abs(a - GRID[target]) for a in GRID]

    def best(total: list[float], k: int) -> int:
        scores = [t / k + p / k for t, p in zip(total, penalty, strict=True)]
        low = min(scores)
        return min((g for g in grid if scores[g] == low), key=distance.__getitem__)

    g = best(totals, m)
    if g == target:
        return target
    before = sum(briers[target][j] for j in keep) / m
    cv = sum(briers[best([totals[k] - losses[k][j] for k in grid], m - 1)][j] for j in keep) / m
    return g if cv < before else target


def fit(
    pairs: list[tuple[dict[str, float], str]], groups: list[str] | None = None
) -> Recalibration:
    """El `a` aprendido de `pairs` (ver `choose`), con el Brier antes y después.

    Con `groups` (uno por par), cada grupo con al menos `MIN_GROUP` casos puede tener
    su propio factor, encogido hacia el global y solo si mejora en validación cruzada."""
    keep_idx = [i for i, (o, _a) in enumerate(pairs) if len(o) >= 2]
    pairs = [pairs[i] for i in keep_idx]
    labels = [groups[i] for i in keep_idx] if groups is not None else None
    n = len(pairs)
    if n == 0:
        return Recalibration()
    briers, losses = tables(pairs)
    g = choose(briers, losses, list(range(n)))
    own: dict[str, tuple[float, int]] = {}
    chosen = [g] * n
    if labels is not None and n >= MIN_RESOLVED:
        for name in sorted(set(labels)):
            members = [i for i, lab in enumerate(labels) if lab == name]
            if len(members) < MIN_GROUP:
                continue
            gg = choose(briers, losses, members, target=g, min_n=MIN_GROUP)
            if gg != g:
                own[name] = (GRID[gg], len(members))
                for i in members:
                    chosen[i] = gg
    before = sum(briers[ONE]) / n
    scaled = [power(pairs[i][0], GRID[chosen[i]]) for i in range(n)]
    b, b_n = fit_bias([(scaled[i], pairs[i][1]) for i in range(n)])
    after = sum(multiclass_brier(shift(scaled[i], b), pairs[i][1]) for i in range(n)) / n
    return Recalibration(GRID[g], n, before, after, own, b, b_n)


B_GRID = [round(-B_MAX + i * B_STEP, 2) for i in range(round(2 * B_MAX / B_STEP) + 1)]
B_ZERO = B_GRID.index(0.0)


def fit_bias(pairs: list[tuple[dict[str, float], str]]) -> tuple[float, int]:
    """(b, n): el sesgo hacia el «sí» que aprenden las binarias de sí/no de `pairs` (ya
    recalibradas con `a`). Como `choose`: menor pérdida encogida hacia 0, y solo si
    mejora el Brier en validación cruzada con claridad (`B_T`); si no, 0."""
    cases = [(o, y) for o, y in pairs if yes_label(o) is not None]
    m = len(cases)
    if m < MIN_RESOLVED:
        return 0.0, m
    briers = [[multiclass_brier(shift(o, b), y) for o, y in cases] for b in B_GRID]
    losses = [[_loss(shift(o, b), y) for o, y in cases] for b in B_GRID]
    grid = range(len(B_GRID))
    totals = [sum(row) for row in losses]
    penalty = [B_SHRINK * b * b for b in B_GRID]

    def best(total: list[float], k: int) -> int:
        scores = [(t + p) / k for t, p in zip(total, penalty, strict=True)]
        low = min(scores)
        return min((g for g in grid if scores[g] == low), key=lambda g: abs(B_GRID[g]))

    g = best(totals, m)
    if g == B_ZERO:
        return 0.0, m
    diffs = [
        briers[best([totals[k] - losses[k][j] for k in grid], m - 1)][j] - briers[B_ZERO][j]
        for j in range(m)
    ]
    mean = sum(diffs) / m
    sd = math.sqrt(sum((d - mean) ** 2 for d in diffs) / (m - 1))
    clear = mean < 0 and (sd == 0 or mean / (sd / math.sqrt(m)) < -B_T)
    return (B_GRID[g], m) if clear else (0.0, m)


def raw_of(forecast: Forecast) -> dict[str, float]:
    """Probabilidades antes de recalibrar (deshace el factor anotado, si lo hay)."""
    outcomes = forecast.distribution.outcomes
    for assumption in forecast.assumptions:
        match = _NOTE_RE.match(assumption)
        if match and (a := float(match.group(1))) > 0:
            bias = _BIAS_RE.match(assumption)
            if bias:  # se deshace en orden inverso: primero el sesgo, luego el factor
                outcomes = shift(outcomes, -float(bias.group(1)))
            return power(outcomes, 1.0 / a)
    return dict(outcomes)


def valid_resolved(ledger: CalibrationLedger) -> list:
    """Resueltas que cuentan (de Oraqlo y sobre preguntas que no se sabían ya)."""
    decided = decided_markets(
        [*ledger.open_forecasts, *(r.forecast for r in ledger.resolved_forecasts)]
    )
    return [r for r in ledger.resolved_forecasts if counts_for_score(r.forecast, decided)]


def for_model(ledger: CalibrationLedger, model: str) -> Recalibration:
    """Recalibración de un modelo (o del comité) con sus previsiones válidas resueltas,
    con factor propio en los tipos de pregunta donde se comporta distinto."""
    rows = [
        r
        for r in valid_resolved(ledger)
        if model_of(r.forecast.source) == model and not uses_market(r.forecast)
    ]
    pairs = [(raw_of(r.forecast), r.actual_outcome) for r in rows]
    return fit(pairs, [group_of(r.forecast) for r in rows])


def by_model(ledger: CalibrationLedger) -> dict[str, Recalibration]:
    models = {m for r in valid_resolved(ledger) if (m := model_of(r.forecast.source))}
    return {m: for_model(ledger, m) for m in sorted(models)}
