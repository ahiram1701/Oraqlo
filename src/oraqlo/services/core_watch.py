"""La vigilancia de las previsiones abiertas y de los objetivos (ver services.watch).

Es una parte de `OraqloService` (ver services.core), que hereda de esta clase:
los métodos usan el resto del servicio a través de `self`."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from oraqlo.events import event_passed
from oraqlo.forecaster.base import Forecast
from oraqlo.forecaster.markets import market_settled
from oraqlo.goaltrack import GoalTracker
from oraqlo.research import ResearchBrief
from oraqlo.services import watch as watching
from oraqlo.services.emit import Emit, _noop
from oraqlo.store import Store

log = logging.getLogger(__name__)


class WatchMixin:
    # Lo que esta parte usa del resto de OraqloService.
    if TYPE_CHECKING:
        store: Store

        def _role(self, name: str) -> tuple[Any, Any]: ...

        def options(self) -> dict: ...

        def research(
            self,
            question: str,
            horizon_days: int,
            emit: Emit = _noop,
            resume: ResearchBrief | None = None,
        ) -> ResearchBrief | None: ...

        def _reforecast(
            self,
            w: watching.Watch,
            brief: ResearchBrief,
            why: str,
            triggered: list[str],
            emit: Emit,
        ) -> dict | None: ...

    # ── vigilancia (ver services.watch) ───────────────────────────────────

    @property
    def watches(self) -> watching.WatchStore:
        return watching.WatchStore(self.store.settings)

    def _start_watch(
        self,
        forecast: Forecast,
        emit: Emit = _noop,
        context: str = "",
        signals: list[watching.Signal] | None = None,
        kind: str = "forecast",
        goal_id: str | None = None,
        question: str | None = None,
        market: dict[str, str] | None = None,
        ignore_event: bool = False,
    ) -> dict | None:
        """Empieza a vigilar una previsión (u objetivo). None si la vigilancia está
        apagada o no hay búsqueda web con la que vigilar."""
        options = self.options()
        if not options.get("watch") or not options.get("web_search"):
            return None
        late = forecast.post_hoc or event_passed(question or forecast.question)
        if kind == "forecast" and not ignore_event and late:
            msg = "El evento ya pudo haber terminado: no la vigilo"
            # Solo se dice si la fila quedó marcada de verdad (ver CalibrationLedger.record).
            msg += " ni cuenta para calibrar." if forecast.post_hoc else "."
            emit("log", {"msg": msg})
            return None
        if signals is None:
            provider, r = self._role("investigador")
            try:
                signals = watching.extract_signals(
                    provider, r.model, forecast.question, forecast.distribution.outcomes, context
                )
            except Exception as e:  # vigilar es una ayuda: nunca tumba el análisis
                emit("log", {"msg": f"No pude preparar la vigilancia ({e}).", "level": "warn"})
                signals = []
        created = forecast.created_at or datetime.now(UTC)
        w = watching.Watch(
            root=forecast.id,
            question=question or forecast.question,
            horizon_days=forecast.horizon.total_seconds() / 86400,
            created_at=created.isoformat(),
            chain=[forecast.id],
            signals=signals,
            kind=kind,
            goal_id=goal_id,
            market=market,
            ignore_event=ignore_event,
            history=[
                {
                    "at": created.isoformat(),
                    "id": forecast.id,
                    "outcomes": dict(forecast.distribution.outcomes),
                    "why": "Previsión inicial.",
                }
            ],
        )
        self.watches.save(w)
        if signals:
            emit("log", {"msg": f"Vigilaré {len(signals)} señales y te avisaré si algo cambia."})
        return w.view()

    def set_watch(self, forecast_id: str, enabled: bool) -> dict | None:
        w = self.watches.find(forecast_id)
        if w is None and not enabled:
            # Apagar lo que no se vigilaba: nada que hacer (y nada de llamar al modelo).
            if all(f.id != forecast_id for f in self.store.ledger.open_forecasts):
                raise KeyError(f"No hay una previsión abierta con id {forecast_id}")
            return None
        if w is None:
            ledger = self.store.ledger
            forecast = next((f for f in ledger.open_forecasts if f.id == forecast_id), None)
            if forecast is None:
                raise KeyError(f"No hay una previsión abierta con id {forecast_id}")
            options = self.options()
            if not options.get("watch"):
                raise ValueError("La vigilancia está apagada en Ajustes.")
            # La pide el usuario a propósito: la hora del evento no la cierra.
            view = self._start_watch(forecast, ignore_event=True)
            if view is None:
                raise ValueError("Para vigilar hace falta la búsqueda web (clave de Ollama).")
            w = self.watches.find(forecast_id)
            assert w is not None
        if enabled and w.closed is not None:  # se aplazó, o se cerró por error
            w.closed, w.ignore_event = None, True
        w.enabled = enabled
        self.watches.save(w)
        return w.view()

    def forget_goal_watch(self, goal_id: str) -> None:
        """Al borrar un objetivo se borra su vigilancia (antes quedaba huérfana)."""
        for w in self.watches.all():
            if w.kind == "goal" and w.goal_id == goal_id:
                self.watches.delete(w.root)

    def close_orphan_watches(self) -> int:
        """Desactiva las vigilancias activas de objetivos que ya no existen. Antes `watch_due`
        las saltaba sin decir nada y parecían activas para siempre."""
        closed = 0
        for w in self.watches.all():
            if w.kind != "goal" or not w.enabled:
                continue
            try:
                self.store.goals.get(w.goal_id or "")
            except KeyError:
                log.warning("Vigilancia %s desactivada: su objetivo ya no existe", w.root)
                self._disable_orphan(w)
                closed += 1
        return closed

    def _disable_orphan(self, w: watching.Watch) -> None:
        w.enabled = False
        w.closed = {"at": datetime.now(UTC).isoformat(), "reason": "Su objetivo ya no existe."}
        self._job_save(w)

    def tidy_watches(self) -> int:
        """Limpia lo que dejaron las versiones anteriores: claves a null y vigilancias de
        objetivos que ya no existen. Devuelve cuántas quitó."""
        removed = self.watches.purge_empty()
        for w in self.watches.all():
            if w.kind != "goal":
                continue
            try:
                self.store.goals.get(w.goal_id or "")
            except KeyError:
                self.watches.delete(w.root)
                removed += 1
        return removed

    def watch_idle(self) -> dict:
        """Por qué no toca vigilar nada ahora: lo que queda apuntado en `jobs`."""
        watches = self.watches.all()
        options = self.options()
        return {
            "kind": "watch",
            "checked": 0,
            "enabled": sum(w.enabled for w in watches),
            "disabled": sum(not w.enabled for w in watches),
            "web_search": bool(options.get("web_search")),
            "budget_left": max(0, int(options["watch_daily_budget"]) - self._checks_today()),
        }

    def sync_goal_watch(self, goal_id: str) -> None:
        """Tras cambiar la fecha límite, la vigilancia del objetivo sigue hasta la nueva
        (si no, se paraba en silencio en la antigua)."""
        deadline = date.fromisoformat(self.store.goals.get(goal_id).deadline)
        end = datetime.combine(deadline + timedelta(days=1), time.min, tzinfo=UTC)
        for w in self.watches.all():
            if w.kind == "goal" and w.goal_id == goal_id:
                start = datetime.fromisoformat(w.created_at)
                w.horizon_days = max(0.0, (end - start).total_seconds() / 86400)
                self.watches.save(w)

    def _watch_interval(self) -> timedelta:
        return timedelta(hours=float(self.options()["watch_interval_hours"]))

    def _checks_today(self) -> int:
        # El día del usuario (hora local), no el de UTC: el presupuesto es «diario» para él.
        today = date.today().isoformat()
        state = self.store.settings.get("watch.checks", {}) or {}
        return int(state.get(today, 0))

    def _count_check(self) -> None:
        today = date.today().isoformat()
        self.store.settings.update(
            "watch.checks", lambda state: {today: int((state or {}).get(today, 0)) + 1}
        )

    def _job_save(self, w: watching.Watch) -> bool:
        """Guarda lo que hizo un trabajo de vigilancia sin pisar al usuario: si mientras
        investigaba la borró, no la resucita; si la apagó, sigue apagada."""
        with self.store.db.lock:
            stored = self.watches.get(w.root)
            if stored is None:
                return False
            w.enabled = stored.enabled and w.enabled  # aquí también se puede cerrar
            return self.watches.update(w)

    def _still_watching(self, w: watching.Watch) -> bool:
        """¿Sigue teniendo sentido re-predecir? (el usuario pudo resolverla, descartarla
        o apagar la vigilancia mientras se investigaba)."""
        stored = self.watches.get(w.root)
        if stored is None or not stored.enabled or stored.latest != w.latest:
            return False
        if w.kind == "goal":
            return True
        return any(f.id == w.latest for f in self.store.ledger.open_forecasts)

    def watch_due(self, now: datetime | None = None) -> list[watching.Watch]:
        """Vigilancias que tocan ya, dentro del presupuesto de hoy."""
        now = now or datetime.now(UTC)
        options = self.options()
        if not options.get("web_search"):
            return []
        budget = int(options["watch_daily_budget"]) - self._checks_today()
        if budget <= 0:
            return []
        open_ids = {f.id for f in self.store.ledger.open_forecasts}
        interval = self._watch_interval()
        due = []
        for w in self.watches.all():
            if not w.due(now, interval):
                continue
            if w.kind == "goal":
                try:
                    if self.store.goals.get(w.goal_id or "").status != "activo":
                        continue
                except KeyError:
                    continue
            elif w.latest not in open_ids:
                continue
            due.append(w)
        due.sort(key=lambda w: w.last_check or "")
        return due[:budget]

    def watch_run(self, emit: Emit = _noop) -> dict:
        """Una pasada de vigilancia (la lanza el planificador como un trabajo más)."""
        checked, updated, closed, alerts, errors = 0, [], [], [], []
        orphans = self.close_orphan_watches()
        for w in self.watch_due():
            checked += 1
            self._count_check()
            try:
                change = self._check_watch(w, emit)
            except Exception as e:
                log.exception("Vigilancia de %s falló", w.root)
                errors.append(f"{w.question[:60]}: {e}")
                w.last_check = datetime.now(UTC).isoformat()
                self._job_save(w)
                continue
            if change is None:
                continue
            (closed if change.get("closed") else updated).append(change)
            if change["alert"] is not None:
                alerts.append(change["alert"])
        return {
            "kind": "watch",
            "checked": checked,
            "updated": updated,
            "closed": closed,
            "orphans": orphans,
            "alerts": alerts,
            "errors": errors,
        }

    def _ended(self, w: watching.Watch) -> str | None:
        """Por qué el resultado ya puede saberse, con datos y sin preguntar al modelo
        (None si no consta): la hora del evento y, si no, el estado de su mercado."""
        if w.kind != "forecast":
            return None
        if not w.ignore_event and event_passed(w.question):
            return "Ya pasó la hora del evento."
        if w.market and market_settled(w.market["platform"], w.market["id"]):
            return "El mercado que preguntaba lo mismo ya cerró."
        return None

    def _close_watch(self, w: watching.Watch, reason: str) -> dict | None:
        """Deja de vigilar sin volver a predecir y pide al usuario que diga qué pasó."""
        now = datetime.now(UTC).isoformat()
        w.last_check = now
        w.enabled = False
        w.closed = {"at": now, "reason": reason}
        if not self._job_save(w):  # la borró mientras tanto
            return None
        return {
            "root": w.root,
            "question": w.question,
            "id": w.latest,
            "closed": True,
            "why": reason,
            "alert": {
                "title": "Confirma qué pasó",
                "body": f"{w.question[:80]} — {reason} Márcalo en Predicciones; si se aplazó, "
                "vuelve a vigilarla."[:300],
                "url": "/predicciones",
                "tag": f"watch-{w.root}",
            },
        }

    def _check_watch(self, w: watching.Watch, emit: Emit) -> dict | None:
        """Investiga lo nuevo; si importa, re-predice (o hace check-in del objetivo)."""
        emit("log", {"msg": f"Vigilando: {w.question[:80]}"})
        if (reason := self._ended(w)) is not None:
            return self._close_watch(w, reason)
        days_left = max(1, int((w.deadline - datetime.now(UTC)).total_seconds() // 86400))
        brief = self.research(watching.focus_question(w), days_left, emit)
        now = datetime.now(UTC).isoformat()
        w.last_check = now
        if brief is None:
            self._job_save(w)
            return None
        seen = {f.casefold() for f in w.facts}
        fresh = [f.text for f in brief.facts if f.text.casefold() not in seen]
        if not fresh:
            self._job_save(w)
            return None
        provider, r = self._role("investigador")
        current = self._current_text(w)
        verdict = watching.assess_news(provider, r.model, w, fresh, current)
        if w.kind == "forecast" and verdict.settled:
            return self._close_watch(w, verdict.summary or "El resultado ya se conoce.")
        gap = timedelta(hours=float(self.options()["watch_min_gap_hours"]))
        if (verdict.relevant or verdict.triggered) and w.reforecast_too_soon(
            datetime.now(UTC), gap
        ):
            # Sin apuntar los hechos ni las señales: se vuelven a valorar en la próxima.
            emit("log", {"msg": "Hay novedades, pero se actualizó hace poco: espero."})
            self._job_save(w)
            return None
        w.facts.extend(fresh)
        triggered = []
        for idx in verdict.triggered:
            if w.signals[idx].triggered_at is None:
                w.signals[idx].triggered_at = now
                triggered.append(w.signals[idx].text)
        if not verdict.relevant and not triggered:
            self._job_save(w)
            return None
        why = verdict.summary or "Hay novedades relevantes."
        if w.kind == "goal":
            return self._recheck_goal(w, why, triggered)
        return self._reforecast(w, brief, why, triggered, emit)

    def _current_text(self, w: watching.Watch) -> str:
        last = w.history[-1]["outcomes"] if w.history else {}
        if w.kind == "goal":
            try:
                return f"P(objetivo) = {self.store.goals.get(w.goal_id or '').current_p:.0%}"
            except KeyError:
                return ""
        return ", ".join(f"{k}: {v:.0%}" for k, v in sorted(last.items(), key=lambda kv: -kv[1]))

    def _should_alert(self, since_alert: float, triggered: list[str]) -> bool:
        """Se avisa si saltó una señal o si se movió bastante DESDE EL ÚLTIMO AVISO: ni
        uno diario por cambios pequeños ni silencio ante una deriva lenta."""
        threshold = float(self.options()["watch_alert_points"]) / 100.0
        return bool(triggered) or since_alert >= threshold - 1e-9

    def _recheck_goal(self, w: watching.Watch, why: str, triggered: list[str]) -> dict | None:
        goal_id = w.goal_id or ""
        try:
            goal = self.store.goals.get(goal_id)
        except KeyError:  # lo borraron mientras se investigaba
            self._disable_orphan(w)
            return None
        before = goal.current_p
        replan_before = bool(goal.checkins) and goal.checkins[-1].replan_recommended
        provider, r = self._role("oraculo")
        note = f"Vigilancia automática (no es del usuario): {why}"
        if triggered:
            note += " Condiciones que cambiaron: " + "; ".join(triggered)
        checkin = GoalTracker(self.store.goals, self.store.ledger, provider, r.model).check_in(
            goal_id, note
        )
        w.history.append(
            {
                "at": datetime.now(UTC).isoformat(),
                "id": goal_id,
                "outcomes": {"se logra": checkin.p_estimate, "no se logra": 1 - checkin.p_estimate},
                "why": why,
            }
        )
        # Sin avisos previos se parte de lo de antes de esta revisión (la primera entrada
        # de la historia lleva otras etiquetas) y se guarda, para ver también la deriva lenta.
        if w.alerted is None:
            w.alerted = {"se logra": before}
        now_p = {"se logra": checkin.p_estimate}
        new_replan = checkin.replan_recommended and not replan_before
        notify = new_replan or self._should_alert(watching.moved(w.alerted, now_p), triggered)
        if notify:
            w.alerted = now_p
        self._job_save(w)
        delta = abs(checkin.p_estimate - before)
        body = f"{why} P(objetivo): {before:.0%} → {checkin.p_estimate:.0%}."
        if checkin.replan_recommended:
            body += " Conviene re-planificar."
        return {
            "root": w.root,
            "question": w.question,
            "id": goal_id,
            "before": {"se logra": before},
            "after": {"se logra": checkin.p_estimate},
            "moved": delta,
            "why": why,
            "triggered": triggered,
            "alert": {
                "title": "Cambió un objetivo",
                "body": f"{w.question[:80]} — {body}"[:300],
                "url": f"/objetivos/{goal_id}",
                "tag": f"watch-{w.root}",
            }
            if notify
            else None,
        }
