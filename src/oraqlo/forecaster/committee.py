"""Comité de modelos: varias IA, cada una con un enfoque, combinadas por su historial.

Pedir la misma pregunta al mismo modelo con el mismo prompt da casi la misma
respuesta (y Claude o gpt-5 ignoran la temperatura): agregarlas apenas aporta. Lo que
mejora una predicción combinada es que los errores sean independientes, así que:

- cada miembro es un modelo distinto (familias distintas: no fallan igual) y,
  además, mira la pregunta con un ENFOQUE distinto (tasa base, datos del caso,
  abogado del diablo, ritmo en el tiempo);
- se combinan en log-odds (`pool_log_odds`) con un peso por modelo que sale de su
  habilidad frente al azar en la Práctica COMPARADA con la de los demás en las mismas
  preguntas (lo que cuenta es acertar más que ellos, no que te toquen fáciles), acercada a esa media mientras haya pocos
  casos (encogimiento bayesiano con `PRIOR_N` casos ficticios);
- quien, con historial suficiente, va claramente por detrás del mejor se sienta en
  el banquillo (peso 0) y, en el comité automático, otra familia ocupa su sitio;
- cada miembro se registra aparte (`llm:<modelo>:miembro`) para que los pesos
  aprendan; esas filas no cuentan en el boletín de Oraqlo.

Si solo responde un modelo, todo funciona como antes.
"""

from __future__ import annotations

import math
import re
import zlib
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from oraqlo.forecaster.aggregate import clamp, pool_log_odds
from oraqlo.llm.base import LLMProvider
from oraqlo.memory.calibration import CalibrationLedger, multiclass_brier

COMMITTEE_MODEL = "comite"  # «modelo» con el que se registra la predicción combinada
MEMBER_KIND = "miembro"
DEFAULT_SIZE = 4  # miembros por defecto (contando el modelo del rol)
PRIOR_N = 10  # casos ficticios «del montón» con los que empieza cada modelo
# peso = exp(8·(habilidad − media)): 5 puntos por encima de la media ≈ 1,5× de voz.
# Validado con la Práctica real (validación cruzada): con 2 apenas se distinguía al
# mejor del peor; 8–12 bajan el Brier del comité sin depender de un solo modelo.
WEIGHT_SCALE = 8.0
BENCH_MIN_N = 20  # resueltas que hacen falta antes de poder sentar a alguien
BENCH_GAP = 0.10  # 10 puntos de habilidad por debajo del mejor: al banquillo

LENSES = (
    "Enfoque: VISIÓN EXTERNA. Antes de nada fija la clase de referencia (casos parecidos) "
    "y su frecuencia histórica; muévete poco de ella salvo con datos concretos de este caso.",
    "Enfoque: VISIÓN INTERNA. Céntrate en los datos concretos de este caso (estado actual, "
    "tendencias, calendario, quién decide) y en qué tendría que pasar para cada escenario.",
    "Enfoque: ABOGADO DEL DIABLO. Antes de dar cifras, busca por qué lo que parece más "
    "probable podría NO pasar: sorpresas, que todo siga igual, letra pequeña de cómo se resuelve.",
    "Enfoque: RITMO EN EL TIEMPO. Estima con qué frecuencia ocurren estas cosas (por semana o "
    "por mes) y aplícala a los días que quedan; recuerda que lo más común es que nada cambie.",
)

# Familias conocidas, en orden de preferencia para el comité por defecto.
FAMILIES = (
    "deepseek",
    "kimi",
    "glm",
    "gpt-oss",
    "qwen",
    "mistral",
    "nemotron",
    "minimax",
    "mimo",
    "gemma",
    "llama",
    "claude",
    "gpt",
    "gemini",
    "grok",
)
# Variantes pequeñas o especializadas: solo si no hay otra de esa familia.
_LESSER = re.compile(r"flash|code|coder|small|mini|nano|lite|:\d+b$|-\d+b$|20b")


def family(model: str) -> str:
    """Familia de un modelo («deepseek-v4-pro:0813» → «deepseek»)."""
    name = model.lower().split("/")[-1]
    for fam in FAMILIES:
        if name.startswith(fam):
            return fam
    return re.split(r"[-:._\d]", name, maxsplit=1)[0] or name


def pick_committee(
    catalog: Iterable[dict],
    lead_model: str,
    size: int = DEFAULT_SIZE,
    skip_families: Iterable[str] = (),
) -> list[str]:
    """Modelos de la nube para acompañar al del rol: uno por familia, de las preferidas,
    el más grande y no especializado. `catalog`: [{"name", "size"}] de ollama.com.
    `skip_families`: las que están en el banquillo (su sitio lo ocupa la siguiente)."""
    taken = {family(lead_model), *skip_families}
    best: dict[str, tuple] = {}
    for m in catalog:
        name = str(m.get("name") or "")
        if not name:
            continue
        fam = family(name)
        if fam in taken or fam not in FAMILIES:
            continue
        key = (bool(_LESSER.search(name.lower())), -(m.get("size") or 0), name)
        if fam not in best or key < best[fam]:
            best[fam] = key
    ordered = sorted(best, key=FAMILIES.index)
    return [best[fam][2] for fam in ordered][: max(0, size - 1)]


@dataclass(frozen=True)
class Member:
    provider: LLMProvider
    model: str
    lens: str


def build_members(
    lead: tuple[LLMProvider, str], extra: list[tuple[LLMProvider, str]], samples: int
) -> list[Member]:
    """El modelo del rol y los extra, cada uno con un enfoque; al menos `samples`
    respuestas (repartidas entre los modelos, con enfoques distintos: variedad sin
    depender de la temperatura, que Claude o gpt-5 ignoran)."""
    models = [lead, *[e for e in extra if e[1] != lead[1]]]
    n = max(len(models), samples)
    return [
        Member(models[i % len(models)][0], models[i % len(models)][1], LENSES[i % len(LENSES)])
        for i in range(n)
    ]


def rotated(members: list[Member], key: str) -> list[Member]:
    """Los mismos miembros con sus enfoques repartidos de otra forma según la pregunta.

    Con un enfoque fijo por modelo, su peso y su banquillo medían «modelo + enfoque»: un
    buen modelo con un enfoque flojo parecía flojo para siempre. Aquí se reparten los
    MISMOS enfoques (ninguno se pierde, tampoco la visión externa) girando quién lleva
    cada uno; para la misma pregunta, siempre igual."""
    if len({m.model for m in members}) < 2:
        return list(members)
    lenses = [m.lens for m in members]
    shift = zlib.crc32(key.encode("utf-8")) % len(lenses)
    return [
        Member(m.provider, m.model, lenses[(i + shift) % len(lenses)])
        for i, m in enumerate(members)
    ]


def member_source(model: str) -> str:
    return f"llm:{model}:{MEMBER_KIND}"


def model_skill(ledger: CalibrationLedger, model: str, decided: set[str]) -> tuple[float, int]:
    """(habilidad frente al azar, n) de las respuestas de `model` como miembro del comité
    (o de una voz como el mercado), sin las preguntas que ya se sabían. Corregida por la
    dificultad de las preguntas que le tocaron: ver `fair_advantages`."""
    rows = fair_advantages(answers(ledger, decided)).get(canonical_model(model), {})
    chance = sum(c for _a, c in rows.values())
    return (sum(a for a, _c in rows.values()) / chance if chance else 0.0), len(rows)


_DATE_TAG = re.compile(r":\d{4}$")


def canonical_model(model: str) -> str:
    """El mismo modelo con otro nombre comparte historial: «x:cloud», «x-cloud» y «x:1017»
    son «x» («x:120b» no: es otro tamaño). Solo para los pesos."""
    return _DATE_TAG.sub("", model.removesuffix(":cloud").removesuffix("-cloud"))


# {pregunta: {voz: (Brier, Brier del azar)}}
Answers = dict[str, dict[str, tuple[float, float]]]


def answers(ledger: CalibrationLedger, decided: set[str]) -> Answers:
    """Lo que sacó cada voz en cada pregunta resuelta (sin las que ya se sabían)."""
    from oraqlo.events import is_post_hoc
    from oraqlo.experiments import is_experiment_voice
    from oraqlo.forecaster.ensemble import MEMBER_SEP
    from oraqlo.memory.recalibration import is_market, is_member, market_id_of, model_of

    out: Answers = {}
    for r in ledger.resolved_forecasts:
        if is_post_hoc(r.forecast):  # el resultado ya podía saberse
            continue
        source = r.forecast.source
        if is_market(source):
            voice = "mercado:" + source.split(":", 1)[0]
        elif is_member(source):
            voice = canonical_model(model_of(source) or source)
            if is_experiment_voice(voice):  # una variante en prueba: ni pesa ni cuenta
                continue
        else:
            continue
        mid = market_id_of(r.forecast.question)
        if mid in decided:
            continue
        key = mid or r.forecast.id.split(MEMBER_SEP, 1)[0]
        labels = list(r.forecast.distribution.outcomes) or [r.actual_outcome]
        chance = multiclass_brier({k: 1 / len(labels) for k in labels}, r.actual_outcome)
        out.setdefault(key, {})[voice] = (r.brier, chance)
    return out


def fair_advantages(data: Answers) -> dict[str, dict[str, tuple[float, float]]]:
    """{voz: {pregunta: (ventaja sobre el azar, Brier del azar)}} en igualdad de condiciones.

    Cada voz respondió preguntas distintas: la que tocó las fáciles parecía mejor. A su
    ventaja en cada pregunta se le resta la media de los modelos que la respondieron y se
    le suma la media general; así se compara en la misma escala de siempre. Donde no hay
    nadie más con quien comparar, queda la ventaja tal cual. El mercado no entra en la
    media (responde a casi todas), pero se corrige igual."""
    means: dict[str, float] = {}
    for key, voices in data.items():
        models = [c - b for v, (b, c) in voices.items() if not is_extra_voice(v)]
        if len(models) >= 2:
            means[key] = sum(models) / len(models)
    overall = sum(means.values()) / len(means) if means else 0.0
    out: dict[str, dict[str, tuple[float, float]]] = {}
    for key, voices in data.items():
        shift = overall - means[key] if key in means else 0.0
        for voice, (brier, chance) in voices.items():
            out.setdefault(voice, {})[key] = (chance - brier + shift, chance)
    return out


def skill_weights(stats: dict[str, tuple[float, int]]) -> dict[str, float]:
    """Peso de cada voz a partir de (habilidad frente al azar, n resueltas).

    1. La habilidad se acerca a la media del grupo (ponderada por n, con PRIOR_N casos
       ficticios de habilidad 0) en proporción a lo poco que se sabe: un modelo nuevo
       empieza «como los demás», no castigado.
    2. Peso = exp(WEIGHT_SCALE · (habilidad − media)): cuenta acertar MÁS que el resto.
    3. Banquillo (peso 0): con al menos BENCH_MIN_N resueltas y BENCH_GAP o más por
       debajo del mejor. El mejor nunca se sienta, así que nunca se quedan todos fuera.
    """
    # La media lleva también PRIOR_N casos «del montón» (habilidad 0): si solo una voz
    # tiene historial, no es ella misma la vara de medir y su ventaja se nota.
    total_n = sum(n for _s, n in stats.values()) + PRIOR_N
    mean = sum(s * n for s, n in stats.values()) / total_n
    shrunk = {m: (s * n + mean * PRIOR_N) / (n + PRIOR_N) for m, (s, n) in stats.items()}
    best = max(shrunk.values(), default=0.0)
    weights = {}
    for m, sk in shrunk.items():
        if stats[m][1] >= BENCH_MIN_N and sk <= best - BENCH_GAP:
            weights[m] = 0.0
        else:
            weights[m] = math.exp(WEIGHT_SCALE * max(-1.0, min(1.0, sk - mean)))
    return weights


def model_weights(ledger: CalibrationLedger, models: Iterable[str]) -> dict[str, float]:
    """Peso de cada modelo (o voz) del comité según su historial: ver `skill_weights`."""
    from oraqlo.memory.recalibration import decided_markets

    decided = decided_markets(
        [*ledger.open_forecasts, *(r.forecast for r in ledger.resolved_forecasts)]
    )
    fair = fair_advantages(answers(ledger, decided))
    stats = {}
    for m in dict.fromkeys(models):
        rows = fair.get(canonical_model(m), {})
        chance = sum(c for _a, c in rows.values())
        stats[m] = (sum(a for a, _c in rows.values()) / chance if chance else 0.0, len(rows))
    return skill_weights(stats)


def benched(weights: dict[str, float]) -> list[str]:
    """Los que están en el banquillo (peso 0)."""
    return [m for m, w in weights.items() if w == 0.0]


def run_members[T](
    members: list[Member],
    ask: Callable[[Member], T],
    on_error: Callable[[Member, Exception], None] | None = None,
) -> list[tuple[Member, T]]:
    """Pregunta a todos a la vez; quien falla se descarta (y se avisa). Mantiene el orden."""
    if not members:
        return []
    out: list[tuple[Member, T]] = []
    if len({m.model for m in members}) == 1:
        # Un solo modelo: en orden (un Ollama local las atendería de una en una igualmente).
        for m in members:
            try:
                out.append((m, ask(m)))
            except Exception as e:
                if on_error:
                    on_error(m, e)
        return out
    with ThreadPoolExecutor(max_workers=min(8, len(members))) as pool:
        futures = [(m, pool.submit(ask, m)) for m in members]
        for m, fut in futures:
            try:
                out.append((m, fut.result()))
            except Exception as e:
                if on_error:
                    on_error(m, e)
    return out


def combine(
    draws: list[tuple[str, dict[str, float]]], weights: dict[str, float] | None = None
) -> tuple[dict[str, float], dict[str, dict[str, float]]]:
    """(combinada, por modelo). Primero se juntan las respuestas de cada modelo (sus
    enfoques) y luego los modelos entre sí con su peso: un modelo con tres enfoques no
    vale tres veces más que otro con uno."""
    by_model: dict[str, list[dict[str, float]]] = {}
    for model, dist in draws:
        by_model.setdefault(model, []).append(dist)
    per_model = {m: clamp(pool_log_odds(ds)) for m, ds in by_model.items()}
    models = list(per_model)
    w = [(weights or {}).get(m, 1.0) for m in models]
    if not any(w):  # todos sentados (no debería pasar): mejor iguales que nada
        w = [1.0] * len(models)
    pooled = clamp(pool_log_odds([per_model[m] for m in models], w))
    return pooled, per_model


def weights_note(weights: dict[str, float], models: Iterable[str]) -> str:
    models = list(models)
    playing = [m for m in models if weights.get(m, 1.0) > 0] or models
    total = sum(weights.get(m, 1.0) for m in playing) or 1.0
    parts = ", ".join(f"{m} {weights.get(m, 1.0) / total:.0%}" for m in playing)
    what = "voces" if any(is_extra_voice(m) for m in playing) else "modelos"
    note = f"Comité de {len(playing)} {what} ({parts})."
    bench = [m for m in models if m not in playing]
    if bench:
        note += f" En el banquillo por acertar menos: {', '.join(bench)}."
    return note


STRUCTURE_VOICE = "estructura"  # la estimación por partes (ver forecaster.decompose)
SUPERVISOR_VOICE = "supervisor"  # quien revisa los desacuerdos (ver forecaster.supervisor)
SERIES_VOICE = "series"  # la proyección de una serie oficial (ver forecaster.series)


def is_extra_voice(name: str) -> bool:
    """Voces que no son un modelo preguntado con un enfoque: el mercado, la estructura y
    el supervisor (ve a los demás, así que no es una opinión independiente)."""
    from oraqlo.forecaster.markets import VOICE_PREFIX

    return name.startswith(VOICE_PREFIX) or name in (
        STRUCTURE_VOICE,
        SUPERVISOR_VOICE,
        SERIES_VOICE,
    )
