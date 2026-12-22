"""Servicio de aplicación: todos los flujos de Oraqlo, sin interfaz.

La API web (y cualquier otra interfaz) solo llama a estos métodos. Cada flujo
largo recibe `emit(tipo, datos)` para informar progreso en vivo; el JobRunner
lo persiste como eventos del trabajo y la web los recibe por SSE.

Tipos de evento: "log" {msg}, "phase" {name}, "forecast", "turn" {role, text},
"verdict", "revision", "fact" {text, url}, "questions" {items} (el flujo se pausa
para preguntar al usuario), "answers" {items} (lo que respondió, al reanudar).
"""

from __future__ import annotations

import contextlib
import logging
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, ClassVar

from oraqlo.agent import OraqloAgent
from oraqlo.blind import BLIND_DOMAINS, redact
from oraqlo.casefile import CaseSpec, case_to_dict, parse_case
from oraqlo.config import (
    OraqloConfig,
    default_model_for,
    default_provider_and_model,
    load_config,
)
from oraqlo.drafter import draft_case
from oraqlo.events import event_passed
from oraqlo.forecaster import numeric
from oraqlo.forecaster.aggregate import clamp
from oraqlo.forecaster.base import Distribution, Forecast, Forecaster
from oraqlo.forecaster.committee import (
    COMMITTEE_MODEL,
    Member,
    benched,
    build_members,
    family,
    member_source,
    model_weights,
    pick_committee,
)
from oraqlo.forecaster.ensemble import MEMBER_SEP
from oraqlo.forecaster.explain import explain
from oraqlo.forecaster.llm import LLMForecaster
from oraqlo.goals import GoalStrategist
from oraqlo.goaltrack import GoalTracker
from oraqlo.llm.ollama import (
    api_cloud_name,
    fetch_cloud_catalog,
    is_cloud_model,
    local_cloud_name,
)
from oraqlo.llm.registry import ProviderRegistry, provider_info
from oraqlo.llm.websearch import WEB_SEARCH_KEY_ENV, OllamaWebClient
from oraqlo.memory import recalibration
from oraqlo.memory.blend import market_share, mix_correction
from oraqlo.memory.recalibration import Recalibration, llm_source
from oraqlo.panel import ROLE_PROMPTS, RoleConfig, SequentialPanel
from oraqlo.report import render_goal_report_markdown, render_report_markdown, slugify
from oraqlo.research import ResearchBrief, Researcher
from oraqlo.services import resolver
from oraqlo.services import watch as watching
from oraqlo.services.core_ledger import PRACTICE_STATUS_KEY, LedgerMixin
from oraqlo.services.core_watch import WatchMixin
from oraqlo.services.emit import Emit, _noop
from oraqlo.services.serialize import forecast_json, goal_json, resolved_json, to_jsonable
from oraqlo.simulator.base import TreeSearchEngine
from oraqlo.store import Store
from oraqlo.strategy.planner import ExpectedUtilityPlanner
from oraqlo.world_model import WorldModel, WorldState

log = logging.getLogger(__name__)


def blind_researcher(web: Any, provider: Any, model: str) -> Researcher:
    """El investigador, siempre a ciegas: sin las webs de los mercados de predicción ni
    las frases que citan su precio (ver oraqlo.blind).

    El mercado ya entra en la previsión como voz propia, con la cuota que se aprendió en
    la Práctica, donde el comité investiga a ciegas. Si los modelos leyeran también su
    precio en las noticias, el mercado contaría dos veces y su peso real sería mayor que
    el aprendido; y, cuando se equivoca, el comité ya no podría corregirlo."""
    return Researcher(web, provider, model, exclude_domains=BLIND_DOMAINS, redact=redact)


class PracticeFailed(RuntimeError):
    """La pasada de práctica no logró ni predecir ni resolver nada."""


class NeedsInput(Exception):  # no es un error: es una pausa
    """El flujo se detiene para preguntarle algo al usuario.

    `result` es el resultado de este tramo (kind "questions"): las preguntas y el
    checkpoint para reanudar. El JobRunner lo guarda como resultado del job; al
    responder se lanza un job nuevo con `clarify` (ver `JobRunner.answer`)."""

    def __init__(self, result: dict) -> None:
        super().__init__("El análisis necesita datos del usuario.")
        self.result = result


class OraqloService(WatchMixin, LedgerMixin):
    def __init__(self, config: OraqloConfig | None = None, store: Store | None = None) -> None:
        self.config = config or load_config()
        self.store = store or Store(self.config.db_path)
        self.registry = ProviderRegistry(self.config)

    # ── utilidades ────────────────────────────────────────────────────────

    def _role(self, name: str):
        provider, resolved = self.registry.for_role(name)
        return provider, resolved

    def _panel(self) -> SequentialPanel:
        roles = {}
        for name in ROLE_PROMPTS:
            provider, r = self._role(name)
            roles[name] = RoleConfig(
                name=name, provider=provider, model=r.model, temperature=r.temperature
            )
        return SequentialPanel(roles=roles)

    def _label(self, role: str) -> str:
        r = self.config.role(role)
        return f"{r.provider}:{r.model}"

    def _save_run(self, kind: str, title: str, data: dict) -> str:
        run_id = str(uuid.uuid4())
        with self.store.db.tx() as conn:
            conn.execute(
                "INSERT INTO runs (id, kind, title, data) VALUES (?, ?, ?, ?)",
                (run_id, kind, title, _dumps(data)),
            )
        return run_id

    def _learned(self, model: str) -> tuple[str | None, Recalibration]:
        """Lo que el historial resuelto de `model` enseña: un consejo para el prompt
        (de la práctica, con resultados objetivos) y la corrección numérica."""
        from oraqlo.autopractice import calibration_advice

        ledger = self.store.ledger
        return calibration_advice(ledger, llm_source(model)), recalibration.for_model(ledger, model)

    # ── el comité de modelos (ver forecaster.committee) ──────────────────

    CATALOG_TTL_S = 24 * 3600

    def cloud_catalog(self) -> list[dict]:
        """Modelos en la nube de ollama.com (público), guardado un día en memoria."""
        import time

        cached = getattr(self, "_catalog", None)
        if cached and time.monotonic() - cached[0] < self.CATALOG_TTL_S:
            return cached[1]
        catalog = fetch_cloud_catalog()
        if catalog:
            self._catalog = (time.monotonic(), catalog)
        return catalog

    def _cloud_route(self, provider_name: str, lead_model: str):
        """Cómo llegar a los modelos de la nube: con el Ollama del PC si el rol ya usa uno
        de la nube por ahí (sesión iniciada), o con la clave de ollama.com. None: no hay."""
        import os

        if provider_name == "ollama-local" and is_cloud_model(lead_model):
            return "ollama-local"
        if os.environ.get(WEB_SEARCH_KEY_ENV):
            return "ollama-cloud"
        return None

    def committee_models(self, provider_name: str, lead_model: str) -> list[str]:
        """Los modelos de la nube (nombres de ollama.com) que acompañan al del rol.
        `forecast.committee` sin definir = los recomendados del catálogo; [] = sin comité."""
        if self._cloud_route(provider_name, lead_model) is None:
            return []
        chosen = self.config.forecast.committee
        if chosen is None:
            chosen = self._auto_committee(provider_name, lead_model)
        lead = api_cloud_name(lead_model)
        return [m for m in dict.fromkeys(api_cloud_name(c) for c in chosen) if m and m != lead]

    def _auto_committee(self, provider_name: str, lead_model: str) -> list[str]:
        """Los recomendados del catálogo, sin las familias que se han ganado el banquillo
        (con historial, acertando claramente menos que el mejor): su sitio lo ocupa la
        siguiente familia. El modelo del rol no se toca: es elección del usuario."""
        catalog = self.cloud_catalog()
        lead = api_cloud_name(lead_model)
        chosen = pick_committee(catalog, lead)
        local = self._cloud_route(provider_name, lead_model) == "ollama-local"
        as_member = {(local_cloud_name(m) if local else m): m for m in chosen}
        weights = model_weights(self.store.ledger, [lead_model, *as_member])
        skip = {family(as_member[m]) for m in benched(weights) if m in as_member}
        return pick_committee(catalog, lead, skip_families=skip) if skip else chosen

    def committee_view(self) -> dict:
        """Lo que la app necesita para elegir el comité del Oráculo."""
        _provider, r = self._role("oraculo")
        route = self._cloud_route(r.provider, r.model)
        catalog = self.cloud_catalog() if route else []
        lead = api_cloud_name(r.model)
        chosen = self.config.forecast.committee
        return {
            "mode": "auto" if chosen is None else ("off" if not chosen else "custom"),
            "lead": r.model,
            "available": route is not None,
            "models": self.committee_models(r.provider, r.model),
            "recommended": self._auto_committee(r.provider, r.model) if route else [],
            "catalog": [
                {"name": str(m["name"]), "size": m.get("size") or None}
                for m in catalog
                if api_cloud_name(str(m["name"])) != lead
            ],
            "samples": self.config.forecast.samples,
        }

    def _team(
        self, role: str, samples: int
    ) -> tuple[Any, Any, list[Member], dict | None, str, str | None]:
        """(proveedor, rol, miembros, pesos, modelo con que se registra la previsión,
        aviso si el comité elegido no pudo reunirse)."""
        provider, r = self._role(role)
        extra = []
        issue = None
        route = self._cloud_route(r.provider, r.model)
        names = self.committee_models(r.provider, r.model) if route else []
        if route and names:
            try:
                via = self.registry.get(route)
            except Exception as e:  # sin ese proveedor: sin comité, pero se dice
                log.warning("El comité de %s no se pudo reunir vía %s: %s", role, route, e)
                issue = committee_issue(len(names), e)
                names = []
            for model in names:
                extra.append((via, local_cloud_name(model) if route == "ollama-local" else model))
        members = build_members((provider, r.model), extra, samples)
        models = list(dict.fromkeys(m.model for m in members))
        if len(models) < 2:
            return provider, r, members, None, r.model, issue
        weights = model_weights(self.store.ledger, models)
        return provider, r, members, weights, COMMITTEE_MODEL, issue

    # ── opciones que la app puede cambiar sin tocar el toml ──────────────

    OPTION_KEYS: ClassVar[dict[str, tuple[str, str]]] = {
        "markets": ("forecast", "markets"),
        "decompose": ("forecast", "decompose"),
        "reference": ("forecast", "reference"),
        "supervisor": ("forecast", "supervisor"),
        "series": ("forecast", "series"),
        "watch": ("watch", "auto"),
        "watch_interval_hours": ("watch", "interval_hours"),
        "watch_daily_budget": ("watch", "daily_budget"),
        "watch_min_gap_hours": ("watch", "min_gap_hours"),
        "watch_alert_points": ("watch", "alert_points"),
        "propose_results": ("watch", "propose_results"),
    }

    def options(self) -> dict:
        """Opciones de predicción y vigilancia: lo guardado en la app sobre el toml."""
        out = {}
        for name, (section, field) in self.OPTION_KEYS.items():
            default = getattr(getattr(self.config, section), field)
            out[name] = self.store.settings.get(f"options.{name}", default)
        import os

        from oraqlo.forecaster.markets import METACULUS_TOKEN_ENV
        from oraqlo.services.userconfig import key_hint

        token = os.environ.get(METACULUS_TOKEN_ENV)
        out["metaculus"] = bool(token)
        out["metaculus_hint"] = key_hint(token)
        from oraqlo.data.fred import FRED_KEY_ENV

        fred = os.environ.get(FRED_KEY_ENV)
        out["fred"] = bool(fred)
        out["fred_hint"] = key_hint(fred)
        out["web_search"] = OllamaWebClient().is_available()
        return out

    def set_options(self, changes: dict) -> dict:
        for name, value in changes.items():
            if name in self.OPTION_KEYS and value is not None:
                self.store.settings.set(f"options.{name}", value)
        return self.options()

    def _oracle(self, emit: Emit = _noop, extras: bool = True) -> LLMForecaster:
        """El Oráculo con su comité. `extras`: mercado, estimación por partes y clase
        de referencia (según las opciones). La Práctica no pasa por aquí: es a ciegas."""
        provider, r, members, weights, source_model, issue = self._team(
            "oraculo", self.config.forecast.samples
        )
        advice, recal = self._learned(source_model)
        options = self.options() if extras else {}
        ledger = self.store.ledger
        finder = None
        if options.get("markets"):
            from oraqlo.forecaster.markets import MarketFinder

            rp, rr = self._role("investigador")
            finder = MarketFinder(rp, rr.model)
        supervisor = None
        if options.get("supervisor"):
            from oraqlo.forecaster.supervisor import Supervisor

            web = OllamaWebClient()
            rp, rr = self._role("investigador")
            supervisor = Supervisor(
                provider,
                r.model,
                blind_researcher(web, rp, rr.model) if web.is_available() else None,
            )
        series_finder = None
        if options.get("series"):
            from oraqlo.forecaster.series import SeriesFinder, default_sources

            rp, rr = self._role("investigador")
            series_finder = SeriesFinder(rp, rr.model, default_sources())
        reference = None
        if options.get("reference"):
            from oraqlo.memory.reference import reference_block

            reference = lambda question: reference_block(ledger, question)
        return LLMForecaster(
            provider,
            model=r.model,
            source=llm_source(source_model, "prevision"),
            advice=advice,
            recalibration=recal,
            samples=self.config.forecast.samples,
            on_progress=lambda msg: emit("log", {"msg": msg}),
            members=members,
            weights=weights,
            market_finder=finder,
            decompose=bool(options.get("decompose")),
            reference=reference,
            weigh=lambda names: model_weights(ledger, names),
            market_share=lambda platform: market_share(ledger, platform),
            mix_correction=lambda platform, share: mix_correction(ledger, platform, share),
            notices=[issue] if issue else [],
            supervisor=supervisor,
            series_finder=series_finder,
        )

    def _record_voices(self, forecast: Forecast, oracle: LLMForecaster) -> None:
        """Lo que dijo cada voz del comité (modelos, mercado, estructura), aparte: al
        resolver la previsión se resuelven con ella y así sus pesos aprenden."""
        assumptions = ["Lo que dijo esta voz del comité, antes de combinar."]
        for voice, dist in oracle.last_members.items():
            self.store.ledger.record(
                Forecast(
                    id=f"{forecast.id}{MEMBER_SEP}{voice}",
                    question=forecast.question,
                    distribution=Distribution(outcomes=dict(dist)),
                    horizon=forecast.horizon,
                    assumptions=list(assumptions),
                    source=member_source(voice),
                    created_at=forecast.created_at,
                    post_hoc=forecast.post_hoc,  # tampoco enseña nada sobre los pesos
                )
            )

    def _reforecast(
        self,
        w: watching.Watch,
        brief: ResearchBrief,
        why: str,
        triggered: list[str],
        emit: Emit,
    ) -> dict | None:
        ledger = self.store.ledger
        previous = next((f for f in ledger.open_forecasts if f.id == w.latest), None)
        if previous is None:  # se resolvió o descartó mientras se investigaba
            self._job_save(w)
            return None
        days_left = max(1, int((w.deadline - datetime.now(UTC)).total_seconds() // 86400))
        oracle = self._oracle(emit)
        # Los mismos escenarios que la versión anterior: si no, no se pueden comparar.
        forecast = oracle.forecast(
            self._state_from(brief),
            w.question,
            timedelta(days=days_left),
            labels=list(previous.distribution.outcomes),
            bins=numeric.bins_of(previous),
        )
        forecast.assumptions.append(watching.update_note(previous))
        forecast.assumptions.append(f"Qué cambió: {why}")
        provider, r = self._role("oraculo")
        with contextlib.suppress(Exception):  # la explicación es un adorno: la cifra ya está
            forecast = explain(provider, r.model, w.question, forecast)
        if not self._still_watching(w):
            # Mientras el Oráculo pensaba, el usuario la resolvió, descartó o dejó de
            # vigilar: una versión nueva reabriría lo que ya cerró.
            self._job_save(w)
            return None
        ledger.record(forecast)
        self._record_voices(forecast, oracle)
        old = previous.distribution.outcomes
        new = forecast.distribution.outcomes
        w.chain.append(forecast.id)
        w.history.append(
            {"at": datetime.now(UTC).isoformat(), "id": forecast.id, "outcomes": new, "why": why}
        )
        notify = self._should_alert(watching.moved(w.baseline, new), triggered)
        if notify:
            w.alerted = dict(new)
        self._job_save(w)
        delta = watching.moved(old, new)
        top = max(new, key=lambda k: new[k])
        body = f"{why} Ahora: «{top}» {new[top]:.0%}"
        if top in old:
            body += f" (antes {old[top]:.0%})."
        if triggered:
            body += " Señal: " + triggered[0]
        return {
            "root": w.root,
            "question": w.question,
            "id": forecast.id,
            "before": old,
            "after": new,
            "moved": delta,
            "why": why,
            "triggered": triggered,
            "alert": {
                "title": "Cambió una previsión",
                "body": f"{w.question[:80]} — {body}"[:300],
                "url": "/predicciones",
                "tag": f"watch-{w.root}",
            }
            if notify
            else None,
        }

    def research(
        self,
        question: str,
        horizon_days: int,
        emit: Emit = _noop,
        resume: ResearchBrief | None = None,
    ) -> ResearchBrief | None:
        """Investigación web (opcional). Degrada con aviso; nunca bloquea el flujo.

        `resume`: brief de un tramo anterior con las respuestas del usuario."""
        web = OllamaWebClient()
        if not web.is_available():
            emit(
                "log",
                {
                    "msg": "Sin clave de búsqueda web: continúo sin investigar en internet.",
                    "level": "warn",
                    "code": "no_websearch_key",
                },
            )
            return None
        emit("phase", {"name": "investigar"})
        provider, r = self._role("investigador")
        try:
            brief = blind_researcher(web, provider, r.model).investigate(
                question,
                timedelta(days=horizon_days),
                on_progress=lambda msg: emit("log", {"msg": msg}),
                resume=resume,
            )
        except Exception as e:  # la investigación es opcional por diseño
            emit(
                "log",
                {"msg": f"Investigación no disponible ({e}); continúo sin ella.", "level": "warn"},
            )
            return None
        for fact in brief.facts:
            emit("fact", {"text": fact.text, "url": fact.source_url})
        return brief

    def gather(
        self,
        kind: str,
        question: str,
        horizon_days: int,
        research: bool,
        emit: Emit = _noop,
        ask_user: bool = False,
        clarify: dict | None = None,
    ) -> ResearchBrief | None:
        """Investiga y, si internet no basta y `ask_user`, pausa para preguntar.

        `clarify` llega al reanudar: {"brief": checkpoint, "skip": bool}. Con
        `skip` (el usuario pulsó «Continuar sin responder») no se vuelve a preguntar.
        Lanza `NeedsInput` cuando hay preguntas; si no, devuelve el brief (con las
        respuestas del usuario dentro, si las hubo) o None.
        """
        resume = ResearchBrief.from_dict(clarify["brief"]) if clarify else None
        if resume is not None:
            emit("answers", {"items": [q.to_dict() for q in resume.clarifications]})
        brief = self.research(question, horizon_days, emit, resume=resume) if research else None
        if brief is None:
            brief = resume  # sin internet: al menos lo que contó el usuario
        if not ask_user or (clarify and clarify.get("skip")):
            return brief
        if brief is not None and not brief.can_ask:
            emit("log", {"msg": "Ya te pregunté bastante: sigo con lo que sé."})
            return brief
        provider, r = self._role("investigador")
        try:
            questions = blind_researcher(OllamaWebClient(), provider, r.model).clarify(
                question, timedelta(days=horizon_days), brief
            )
        except Exception as e:  # preguntar es una ayuda: si falla, se sigue sin ella
            emit("log", {"msg": f"No pude decidir si preguntarte algo ({e}).", "level": "warn"})
            return brief
        if not questions:
            return brief
        emit("phase", {"name": "preguntar"})
        items = [q.to_dict() for q in questions]
        emit("questions", {"items": items})
        checkpoint = (brief or ResearchBrief(facts=[], queries=[])).to_dict()
        checkpoint["ask_rounds"] += 1
        params = {"goal" if kind == "goal" else "question": question}
        raise NeedsInput(
            {
                "kind": "questions",
                "mode": kind,
                "question": question,
                "params": {**params, "horizon_days": horizon_days, "research": research},
                "questions": items,
                "checkpoint": checkpoint,
                "facts": [{"text": f.text, "url": f.source_url} for f in brief.facts]
                if brief
                else [],
            }
        )

    @staticmethod
    def _state_from(brief: ResearchBrief | None) -> WorldState:
        world = WorldModel()
        if brief is not None:
            for obs in brief.as_observations():
                world.apply(obs)
        return world.current()

    # ── flujos (los ejecuta el JobRunner) ─────────────────────────────────

    def ask_forecast(
        self,
        question: str,
        horizon_days: int = 90,
        research: bool = True,
        emit: Emit = _noop,
        ask_user: bool = False,
        clarify: dict | None = None,
    ) -> dict:
        brief = self.gather("forecast", question, horizon_days, research, emit, ask_user, clarify)
        emit("phase", {"name": "prever"})
        provider, r = self._role("oraculo")
        oracle = self._oracle(emit)
        forecast = oracle.forecast(self._state_from(brief), question, timedelta(days=horizon_days))
        emit("log", {"msg": "Redactando la respuesta en palabras llanas…"})
        forecast = explain(provider, r.model, question, forecast)
        self.store.ledger.record(forecast)
        self._record_voices(forecast, oracle)
        emit("forecast", forecast_json(forecast))
        watch = self._start_watch(
            forecast,
            emit,
            brief.as_context() if brief else "",
            market=watching.market_ref(oracle.last_extras.get("market")),
        )
        facts = [(f.text, f.source_url) for f in brief.facts] if brief else None
        markdown = render_report_markdown(
            question,
            forecast,
            [],
            None,
            r.model,
            r.provider,
            research_facts=facts,
            clarifications=_qa(brief),
        )
        result = {
            "kind": "forecast",
            "question": question,
            "forecast": forecast_json(forecast),
            "facts": [{"text": t, "url": u} for t, u in facts or []],
            "clarifications": _qa_json(brief),
            "model": self._label("oraculo"),
            "markdown": markdown,
            "voices": _voices_json(oracle),
            "watch": watch,
        }
        result["run_id"] = self._save_run("forecast", question, result)
        return result

    def run_case(
        self,
        case: dict | CaseSpec,
        research: bool = False,
        emit: Emit = _noop,
        brief: ResearchBrief | None = None,
        forecast: Forecast | None = None,
    ) -> dict:
        """`forecast`: previsión ya calculada para esta pregunta (el análisis completo
        la hace antes de redactar el caso); si no, la calcula el oráculo aquí."""
        spec = case if isinstance(case, CaseSpec) else parse_case(case)
        if research and brief is None:
            brief = self.research(spec.question, spec.horizon.days, emit)
        _provider, r = self._role("oraculo")
        world = WorldModel()
        if brief is not None:
            for obs in brief.as_observations():
                world.apply(obs)
        agent = OraqloAgent(
            connectors=[],
            world_model=world,
            forecaster=_Precomputed(forecast) if forecast is not None else self._oracle(emit),
            simulator=TreeSearchEngine(spec.outcome_model(), spec.utility_fn()),
            planner=ExpectedUtilityPlanner(),
            panel=self._panel(),
            ledger=self.store.ledger,
            risk=spec.risk,
        )
        report = agent.cycle(
            spec.question,
            spec.actions,
            spec.horizon,
            depth=spec.depth,
            on_event=emit,
            extra_context=brief.as_context() if brief else "",
        )
        if report.verdict.p_success is not None and report.verdict.decision == "emitir":
            p = self._record_panel(spec, report, r.model)
            report.verdict = replace(report.verdict, p_success=p)
        emit("phase", {"name": "sensibilidad"})
        analysis = sensitivity_analysis(spec)
        facts = [(f.text, f.source_url) for f in brief.facts] if brief else None
        ranking = [report.recommendation]
        markdown = render_report_markdown(
            spec.question,
            report.forecast,
            ranking,
            report.verdict,
            self._label("juez"),
            "panel",
            research_facts=facts,
            clarifications=_qa(brief),
        )
        result = {
            "kind": "cycle",
            "question": spec.question,
            "case": case_to_dict(spec),
            "forecast": forecast_json(report.forecast),
            "recommendation": to_jsonable(report.recommendation),
            "verdict": to_jsonable(report.verdict),
            "revisions": report.revisions,
            "candidates_tried": report.candidates_tried,
            "facts": [{"text": t, "url": u} for t, u in facts or []],
            "clarifications": _qa_json(brief),
            "markdown": markdown + _analysis_markdown(analysis, report.verdict, spec),
            "analysis": analysis,
            "rival": _rival_json(spec),
        }
        signals = watching.signals_from_texts(
            [
                *(p["signal"] for p in report.verdict.premortem if p.get("signal")),
                *report.verdict.review_triggers,
            ]
        )
        if signals:
            result["watch"] = self._start_watch(
                report.forecast, emit, signals=signals, question=spec.question
            )
        result["run_id"] = self._save_run("cycle", spec.question, result)
        return result

    def _record_panel(self, spec: CaseSpec, report: Any, model: str) -> float:
        """La probabilidad de éxito del Oráculo, recalibrada y anotada en el ledger.

        Así se puede resolver más adelante y la cifra del análisis completo aprende
        del historial como las demás. Devuelve la probabilidad ya recalibrada."""
        p = float(report.verdict.p_success)
        outcomes = {"sí": p, "no": 1.0 - p}
        assumptions = [
            f"Probabilidad de éxito que dio el Oráculo del panel para «{spec.question}»."
        ]
        _advice, recal = self._learned(model)
        group = recalibration.group_key("panel", 2, spec.horizon.days)
        if recal.active_for(group):
            outcomes = clamp(recal.apply(outcomes, group))
            assumptions.append(recal.note(group))
        distribution = Distribution(outcomes=outcomes)
        distribution.validate()
        self.store.ledger.record(
            Forecast(
                id=str(uuid.uuid4()),
                question=f"¿Saldrá bien «{report.recommendation.action.description}»?",
                distribution=distribution,
                horizon=spec.horizon,
                assumptions=assumptions,
                source=llm_source(model, "panel"),
                created_at=datetime.now(UTC),
                post_hoc=event_passed(spec.question),
            )
        )
        return outcomes["sí"]

    def ask_full(
        self,
        question: str,
        horizon_days: int = 90,
        research: bool = True,
        emit: Emit = _noop,
        ask_user: bool = False,
        clarify: dict | None = None,
    ) -> dict:
        """Análisis completo: previsión calibrada → el LLM redacta el caso anclado en
        ella → ciclo con panel (que reutiliza esa misma previsión)."""
        brief = self.gather("full", question, horizon_days, research, emit, ask_user, clarify)
        emit("phase", {"name": "prever"})
        oracle_provider, oracle_role = self._role("oraculo")
        world = WorldModel()
        if brief is not None:
            for obs in brief.as_observations():
                world.apply(obs)
        oracle = self._oracle(emit)
        forecast = oracle.forecast(world.current(), question, timedelta(days=horizon_days))
        emit("log", {"msg": "Redactando la respuesta en palabras llanas…"})
        forecast = explain(oracle_provider, oracle_role.model, question, forecast)
        self._record_voices(forecast, oracle)
        emit("phase", {"name": "redactar"})
        provider, r = self._role("redactor")
        context = "\n\n".join(
            part for part in (brief.as_context() if brief else None, anchor_text(forecast)) if part
        )
        spec = draft_case(
            provider,
            r.model,
            question,
            horizon_days,
            temperature=r.temperature,
            context=context,
        )
        emit("log", {"msg": f"Caso redactado: {len(spec.actions)} acciones candidatas."})
        if spec.rival is not None:
            emit("log", {"msg": f"Con rival: {spec.rival.description} (responde a cada jugada)."})
        result = self.run_case(spec, emit=emit, brief=brief, forecast=forecast)
        result["voices"] = _voices_json(oracle)
        return result

    def achieve_goal(
        self,
        goal: str,
        horizon_days: int = 90,
        research: bool = True,
        emit: Emit = _noop,
        ask_user: bool = False,
        clarify: dict | None = None,
    ) -> dict:
        brief = self.gather("goal", goal, horizon_days, research, emit, ask_user, clarify)
        provider, r, members, weights, source_model, _issue = self._team(
            "estratega", self.config.forecast.samples
        )
        advice, recal = self._learned(source_model)
        plan = GoalStrategist(
            provider,
            r.model,
            advice=advice,
            recalibration=recal,
            samples=self.config.forecast.samples,
            members=members,
            weights=weights,
            source_model=source_model,
        ).pursue(
            goal,
            timedelta(days=horizon_days),
            self._panel(),
            self.store.ledger,
            state=self._state_from(brief) if brief else None,
            brief=brief,
            on_progress=lambda msg: emit("log", {"msg": msg}),
            on_phase=lambda name: emit("phase", {"name": name}),
        )
        tracked = GoalTracker(self.store.goals, self.store.ledger).track(plan)
        watch = self._start_watch(
            plan.with_plan,
            emit,
            signals=watching.signals_from_texts(
                [c.text for c in plan.external_conditions]
                + [p["signal"] for p in (plan.verdict.premortem if plan.verdict else [])]
            ),
            kind="goal",
            goal_id=tracked.id,
            question=goal,
        )
        facts = [(f.text, f.source_url) for f in brief.facts] if brief else None
        markdown = render_goal_report_markdown(
            plan,
            r.model,
            r.provider,
            research_facts=facts,
            tracked=tracked,
            clarifications=_qa(brief),
        )
        result = {
            "kind": "goal",
            "question": goal,
            "goal_id": tracked.id,
            "horizon_days": horizon_days,  # para «Repetir pregunta» con el mismo plazo
            "baseline_p": plan.baseline_p,
            "with_plan_p": plan.with_plan_p,
            "uplift": plan.uplift,
            "plan": {
                "summary": plan.summary,
                "levers": to_jsonable(plan.levers),
                "external_conditions": to_jsonable(plan.external_conditions),
                "steps": to_jsonable(plan.steps),
                "milestones": to_jsonable(plan.milestones),
                "revised": plan.revised,
            },
            "verdict": to_jsonable(plan.verdict),
            "facts": [{"text": t, "url": u} for t, u in facts or []],
            "clarifications": _qa_json(brief),
            "markdown": markdown,
            "watch": watch,
        }
        result["run_id"] = self._save_run("goal", goal, result)
        return result

    def _experiments(self, provider, model: str, researcher: Researcher | None) -> list:
        """Las variantes de la Práctica que pide la configuración (oraqlo.experiments)."""
        out = []
        for name in self.config.practice.experiments:
            if name == "supervisor":
                from oraqlo.forecaster.supervisor import Supervisor, SupervisorExperiment

                out.append(SupervisorExperiment(Supervisor(provider, model, researcher)))
            elif name == "angulos":
                if researcher is not None:  # sin búsqueda web no hay nada que probar
                    from oraqlo.forecaster.angles import AnglesExperiment

                    out.append(AnglesExperiment(researcher))
            elif name == "series":
                from oraqlo.forecaster.series import (
                    SeriesExperiment,
                    SeriesFinder,
                    default_sources,
                )

                rp, rr = self._role("investigador")
                out.append(SeriesExperiment(SeriesFinder(rp, rr.model, default_sources())))
            else:
                log.warning("experimento desconocido en la configuración: %s", name)
        return out

    def practice(self, research: bool = True, emit: Emit = _noop) -> dict:
        from oraqlo.autopractice import PracticeEngine
        from oraqlo.manifold import ManifoldPractice
        from oraqlo.polymarket import PolymarketClient

        provider, r, members, weights, _source, _issue = self._team(
            "practica", self.config.forecast.samples
        )
        web = OllamaWebClient()
        researcher = None
        if research and web.is_available():
            rp, rr = self._role("investigador")
            # Sin lo que digan los mercados de predicción: el duelo es a ciegas.
            researcher = blind_researcher(web, rp, rr.model)
        engine = PracticeEngine(
            PolymarketClient(),
            provider,
            r.model,
            self.store.ledger,
            researcher=researcher,
            markets_per_run=self.config.practice.markets,
            members=members,
            weights=weights,
            manifold=ManifoldPractice() if self.config.practice.diverse else None,
            experiments=self._experiments(provider, r.model, researcher),
        )
        report = engine.run_once(
            research=researcher is not None, on_progress=lambda msg: emit("log", {"msg": msg})
        )
        if report.offline and not report.predicted and not report.resolved:
            # Sin conexión (PC dormido, red caída): no es un fallo de Oraqlo ni merece aviso.
            emit("log", {"msg": "Sin conexión con Polymarket: se reintenta en la próxima pasada."})
            return {
                "kind": "practice",
                "offline": True,
                "predicted": [],
                "resolved": [],
                "advice": None,
                "reliability_oraqlo": None,
                "reliability_market": None,
                "errors": [],
            }
        if report.errors and not report.predicted and not report.resolved:
            # Nada salió bien: es un fallo (rojo y con aviso), no un "listo" engañoso.
            raise PracticeFailed("; ".join(dict.fromkeys(report.errors))[:400])
        if report.market_status:
            # Vacío también si la consulta a Polymarket falló: no borrar lo que se sabía.
            self.store.settings.set(PRACTICE_STATUS_KEY, report.market_status)
        for error in report.errors:
            emit("log", {"msg": f"Aviso: {error}"})
        result = {
            "kind": "practice",
            "predicted": [
                {"market": to_jsonable(m), "forecast": forecast_json(f)}
                for m, f in report.predicted
            ],
            "resolved": [resolved_json(x) for x in report.resolved],
            "advice": report.advice,
            "reliability_oraqlo": report.reliability_oraqlo,
            "reliability_market": report.reliability_market,
            "errors": report.errors,
        }
        self.store.settings.set("practice_last_run", datetime.now(UTC).isoformat())
        return result

    def goal_checkin(self, goal_id: str, note: str, emit: Emit = _noop) -> dict:
        provider, r = self._role("oraculo")
        checkin = GoalTracker(self.store.goals, self.store.ledger, provider, r.model).check_in(
            goal_id, note
        )
        return {"checkin": to_jsonable(checkin), "goal": goal_json(self.store.goals.get(goal_id))}

    def goal_replan(self, goal_id: str, emit: Emit = _noop) -> dict:
        provider, r = self._role("estratega")
        goal = GoalTracker(self.store.goals, self.store.ledger, provider, r.model).replan(goal_id)
        return {"goal": goal_json(goal)}

    def resolve_check(self, emit: Emit = _noop) -> dict:
        """Busca cómo acabaron las vencidas y guarda propuestas. No resuelve ninguna."""
        found, errors, checked = [], [], 0
        web = OllamaWebClient()
        provider, r = self._role("investigador")
        for f in self.resolve_due():
            emit("log", {"msg": f"Buscando qué pasó: {f.question[:80]}"})
            checked += 1
            today = date.today().isoformat()
            self.store.settings.update(
                "resolution-checks",
                lambda state, day=today: {day: int((state or {}).get(day, 0)) + 1},
            )
            now = datetime.now(UTC)
            try:
                proposal = resolver.propose(f, provider, r.model, web, now)
            except Exception as e:
                log.exception("No se pudo buscar el resultado de %s", f.id)
                errors.append(f"{f.question[:60]}: {e}")
                proposal = resolver.Proposal(resolver.UNKNOWN, now.isoformat())
            # Mientras se buscaba, el usuario pudo resolverla o descartarla.
            if all(o.id != f.id for o in self.store.ledger.open_forecasts):
                continue
            self.proposals.save(f.id, proposal)
            if proposal.status == resolver.FOUND:
                found.append({"id": f.id, "question": f.question, "label": proposal.label})
        return {"kind": "resolve_check", "checked": checked, "found": found, "errors": errors}

    def providers_view(self) -> dict:
        import os

        from oraqlo.config import ROLES
        from oraqlo.services.userconfig import key_hint, toml_roles

        def entry(n: str) -> dict:
            info = provider_info(n, self.config)
            return {
                "name": n,
                "kind": info.kind,
                "api_key_env": info.api_key_env,
                "key_present": info.key_present,
                "key_hint": key_hint(os.environ.get(info.api_key_env))
                if info.api_key_env
                else None,
            }

        web_key = os.environ.get(WEB_SEARCH_KEY_ENV)
        return {
            "providers": [entry(n) for n in self.registry.names()],
            "roles": [self.config.role(r).model_dump() for r in ROLES],
            "configured": toml_roles(self.config.home),
            # Para que la app resuelva un rol igual que config.role() con cambios aún
            # sin guardar (p. ej. qué modelo se usará si el campo queda vacío).
            "auto": dict(zip(("provider", "model"), default_provider_and_model(), strict=True)),
            "default_models": {n: default_model_for(n) for n in self.registry.names()},
            "web_search": {
                "api_key_env": WEB_SEARCH_KEY_ENV,
                "key_present": bool(web_key),
                "key_hint": key_hint(web_key),
            },
        }

    def key_envs(self) -> set[str]:
        """Variables de clave que la app puede escribir: las de proveedores conocidos y
        la de la búsqueda web (que se usa con cualquier proveedor, también Ollama local)."""
        from oraqlo.forecaster.markets import METACULUS_TOKEN_ENV

        return {
            env
            for n in self.registry.names()
            if (env := provider_info(n, self.config).api_key_env) is not None
        } | {WEB_SEARCH_KEY_ENV, METACULUS_TOKEN_ENV, "FRED_API_KEY"}

    def custom_providers_view(self) -> list[dict]:
        """Las APIs propias que se añadieron desde Ajustes (o a mano en el toml)."""
        import os

        from oraqlo.config import ROLES
        from oraqlo.services.userconfig import key_hint

        out = []
        for name, p in sorted(self.config.providers.items()):
            env = provider_info(name, self.config).api_key_env
            key = os.environ.get(env) if env else None
            out.append(
                {
                    "name": name,
                    "type": p.type,
                    "base_url": p.base_url,
                    "key_present": bool(key),
                    "key_hint": key_hint(key),
                    "used_by": [r for r in ROLES if self.config.role(r).provider == name],
                }
            )
        return out

    def reload_config(self, config: OraqloConfig | None = None) -> None:
        """Aplica una config nueva sin reiniciar. Se actualiza el MISMO objeto (otras
        piezas guardan referencias a él) y se vacía la caché de proveedores: los
        análisis en curso terminan con el proveedor que ya tenían."""
        new = config or load_config(home=self.config.home)
        for field in type(self.config).model_fields:
            setattr(self.config, field, getattr(new, field))
        self.registry.config = self.config
        self.registry.clear()

    def needs_setup(self) -> bool:
        """¿Falta algo para poder preguntar? Una clave de un proveedor en uso, o un
        Ollama local que no responde o no tiene descargado el modelo elegido."""
        from oraqlo.config import ROLES

        roles = [self.config.role(r) for r in ROLES]
        for name in {r.provider for r in roles}:
            if provider_info(name, self.config).key_present is False:
                return True
        wanted = {r.model for r in roles if r.provider == "ollama-local"}
        if wanted:
            try:
                models = self.registry.get("ollama-local").list_models()
            except Exception:
                return True
            have = set(models) | {m.removesuffix(":latest") for m in models}
            # Un modelo en la nube («…:cloud») no se descarga: basta con que Ollama responda.
            if not {m for m in wanted if not is_cloud_model(m)} <= have:
                return True
        return False

    def ollama_status(self) -> dict:
        """Lo que hace falta saber de Ollama en una pantalla: el del PC, la clave de
        ollama.com y la búsqueda web (que usa esa misma clave)."""
        import os

        from oraqlo.services.userconfig import key_hint

        try:
            self.registry.get("ollama-local").list_models()
            local = True
        except Exception:
            local = False
        key = os.environ.get(WEB_SEARCH_KEY_ENV)
        return {
            "local": local,
            "key_present": bool(key),
            "key_hint": key_hint(key) if key else None,
            "key_env": WEB_SEARCH_KEY_ENV,
            "web_search": bool(key),
        }

    def report_filename(self, run: dict) -> str:
        return f"{run['created_at'][:10]}-{slugify(run['title'])}.md"


def committee_issue(count: int, error: Exception) -> str:
    """La nota que acompaña a una previsión cuyo comité no pudo reunirse."""
    voices = "1 modelo" if count == 1 else f"{count} modelos"
    return (
        f"El comité ({voices}) no estuvo disponible ({error}): esta previsión la hizo "
        "un solo modelo y puede estar menos calibrada."
    )


def _voices_json(oracle: LLMForecaster) -> dict:
    """Qué dijo cada voz del comité y el detalle del mercado y de la estimación por partes."""
    return {
        "members": {k: dict(v) for k, v in oracle.last_members.items()},
        **oracle.last_extras,
    }


def sensitivity_analysis(spec: CaseSpec) -> dict | None:
    from oraqlo.strategy.sensitivity import analyze

    try:
        return analyze(spec)
    except Exception:  # un análisis extra nunca tumba la recomendación
        log.exception("El análisis de sensibilidad falló")
        return None


def _rival_json(spec: CaseSpec) -> dict | None:
    if spec.rival is None:
        return None
    return {
        "description": spec.rival.description,
        "responses": {
            a.id: [{"response": r.description, "p": p} for r, p in spec.rival.likely_responses(a)]
            for a in spec.actions
        },
    }


def _analysis_markdown(analysis: dict | None, verdict: Any, spec: CaseSpec) -> str:
    lines: list[str] = []
    if analysis and analysis.get("summary"):
        lines += ["", "## Qué haría cambiar la recomendación", ""]
        lines += [f"- {line}" for line in analysis["summary"]]
    premortem = getattr(verdict, "premortem", None) or []
    if premortem:
        lines += ["", "## Pre-mortem: si sale mal, probablemente será por…", ""]
        lines += [
            f"- {p['cause']}" + (f" — señal temprana: {p['signal']}" if p.get("signal") else "")
            for p in premortem
        ]
    rival = _rival_json(spec)
    if rival:
        lines += ["", f"## Cómo respondería {rival['description']}", ""]
        names = {a.id: a.description for a in spec.actions}
        for aid, responses in rival["responses"].items():
            top = max(responses, key=lambda x: x["p"])
            lines.append(
                f"- Si «{names[aid]}»: lo más probable es «{top['response']}» ({top['p']:.0%})."
            )
    return "\n".join(lines) + ("\n" if lines else "")


def _qa(brief: ResearchBrief | None) -> list[tuple[str, str | None]] | None:
    """Pares (pregunta, respuesta o None) que se le hicieron al usuario."""
    if brief is None or not brief.clarifications:
        return None
    return [(q.text, q.answer) for q in brief.clarifications]


def _qa_json(brief: ResearchBrief | None) -> list[dict]:
    return [{"question": q, "answer": a} for q, a in _qa(brief) or []]


def _dumps(value: Any) -> str:
    from oraqlo.store.db import dumps

    return dumps(value)


class _Precomputed(Forecaster):
    """Devuelve una previsión ya hecha (el ciclo la registra igual en el ledger)."""

    def __init__(self, forecast: Forecast) -> None:
        self._forecast = forecast

    def forecast(self, state: WorldState, question: str, horizon: timedelta) -> Forecast:
        return self._forecast


def anchor_text(forecast: Forecast) -> str:
    """La previsión calibrada como ancla del redactor (que si no inventa las cifras)."""
    lines = [
        "Previsión calibrada de Oraqlo para esta pregunta (escenario sin intervenir). "
        "Úsala como referencia: los resultados de esperar o no hacer nada deberían "
        "parecerse a ella, y cada acción solo debería moverlos lo que justifique:"
    ]
    for label, prob in sorted(forecast.distribution.outcomes.items(), key=lambda kv: -kv[1]):
        lines.append(f"- {label}: {prob:.0%}")
    return "\n".join(lines)
