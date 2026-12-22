"""Las predicciones guardadas: vencidas, propuestas de resultado, resolver, descartar y calibración.

Es una parte de `OraqloService` (ver services.core), que hereda de esta clase:
los métodos usan el resto del servicio a través de `self`."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from oraqlo.autopractice import extract_market_id
from oraqlo.forecaster import numeric
from oraqlo.forecaster.base import Forecast
from oraqlo.forecaster.ensemble import MEMBER_SEP, resolve_group
from oraqlo.memory import recalibration, scorecard
from oraqlo.memory.recalibration import user_resolvable
from oraqlo.services import resolver
from oraqlo.services import watch as watching
from oraqlo.services.serialize import forecast_json, resolved_json
from oraqlo.store import Store

log = logging.getLogger(__name__)

PRACTICE_STATUS_KEY = "practice.market_status"  # fase en Polymarket de las vencidas


class LedgerMixin:
    # Lo que esta parte usa del resto de OraqloService.
    if TYPE_CHECKING:
        store: Store

        def options(self) -> dict: ...

        @property
        def watches(self) -> watching.WatchStore: ...

    # ── operaciones rápidas (síncronas) ──────────────────────────────────

    def overdue_forecasts(
        self, now: datetime | None = None, old: set[str] | None = None
    ) -> list[Forecast]:
        """Abiertas que ya deberían saberse y que tiene que resolver el usuario.
        `old`: las versiones superadas, si ya se tienen (ahorra leer las vigilancias)."""
        now = now or datetime.now(UTC)
        old = self.watches.superseded() if old is None else old
        return [
            f
            for f in self.store.ledger.open_forecasts
            if user_resolvable(f.source, f.question)
            and not recalibration.is_member(f.source)
            and f.id not in old
            and f.created_at
            and f.created_at + f.horizon <= now
        ]

    # ── resolución asistida (ver services.resolver) ───────────────────────

    @property
    def proposals(self) -> resolver.ProposalStore:
        return resolver.ProposalStore(self.store.settings)

    def _resolve_checks_today(self) -> int:
        state = self.store.settings.get("resolution-checks", {}) or {}
        return int(state.get(date.today().isoformat(), 0))

    def resolve_due(self, now: datetime | None = None) -> list[Forecast]:
        """Vencidas cuyo resultado toca buscar, dentro del presupuesto de hoy. Los
        objetivos no: cómo acabaron solo lo sabe el usuario."""
        options = self.options()
        if not options.get("propose_results") or not options.get("web_search"):
            return []
        now = now or datetime.now(UTC)
        budget = resolver.DAILY_BUDGET - self._resolve_checks_today()
        if budget <= 0:
            return []
        due = []
        for f in self.overdue_forecasts(now):
            if scorecard.forecast_kind(f.source, f.question) == "objetivo":
                continue
            known = self.proposals.get(f.id)
            if known is None or known.due(now):
                due.append(f)
        return due[:budget]

    def reject_proposal(self, forecast_id: str) -> None:
        """«No es así»: no se vuelve a proponer para esta predicción."""
        known = self.proposals.get(forecast_id)
        if known is None or known.status != resolver.FOUND:
            raise KeyError(f"No hay una propuesta para {forecast_id}")
        known.status = resolver.REJECTED
        self.proposals.save(forecast_id, known)

    def ledger_view(self) -> dict:
        ledger = self.store.ledger
        # Las vigilancias se leen una vez (cada una es una consulta a la BD).
        watches = self.watches.all()
        by_latest = {w.latest: w for w in watches if w.kind == "forecast"}
        old = {fid for w in watches for fid in w.chain[:-1]}
        # Las que ya deberían saberse, primero (orden estable para el resto). Lo que dijo
        # cada modelo del comité no es una predicción más: no sale en la lista.
        overdue = {f.id for f in self.overdue_forecasts(old=old)}
        open_forecasts = sorted(
            (
                f
                for f in ledger.open_forecasts
                if not recalibration.is_member(f.source) and f.id not in old
            ),
            key=lambda f: f.id not in overdue,
        )

        def with_proposal(item: dict) -> dict:
            known = self.proposals.get(item["id"]) if item["id"] in overdue else None
            item["proposal"] = known.view() if known else None
            return item

        def with_watch(item: dict) -> dict:
            w = by_latest.get(item["id"])
            item["watch"] = w.view() if w else None
            return item

        # Las de Práctica las resuelve Polymarket: se dice en qué fase está cada una.
        market_status = self.store.settings.get(PRACTICE_STATUS_KEY) or {}

        def with_market(item: dict) -> dict:
            mid = extract_market_id(item["question"])
            item["market_status"] = market_status.get(mid) if mid else None
            return item

        def lite(item: dict) -> dict:
            # La lista no enseña los supuestos (eran ~3/4 de la respuesta, que va al móvil
            # entera): están en GET /api/ledger/{id} y en el CSV.
            item.pop("assumptions", None)
            return item

        return {
            "overdue": len(overdue),
            "open": [
                lite(with_proposal(with_market(with_watch(forecast_json(f)))))
                for f in open_forecasts
            ],
            "resolved": [
                lite(with_watch(resolved_json(r)))
                for r in reversed(ledger.resolved_forecasts)
                if not recalibration.is_member(r.forecast.source) and r.forecast.id not in old
            ],
        }

    def _members_of(self, forecast_id: str, forecasts) -> list[str]:
        prefix = forecast_id + MEMBER_SEP
        return [f.id for f in forecasts if f.id.startswith(prefix)]

    def _chain(self, forecast_id: str) -> tuple[list[str], watching.Watch | None]:
        """Todas las versiones de la previsión (la vigilancia las encadena)."""
        w = self.watches.find(forecast_id)
        if w is None or w.kind != "forecast":
            return [forecast_id], None
        return list(w.chain), w

    def discard(self, forecast_id: str) -> None:
        """Descarta una predicción abierta (con sus versiones) y lo que dijo cada voz."""
        ledger = self.store.ledger
        chain, w = self._chain(forecast_id)
        open_ids = {f.id for f in ledger.open_forecasts}
        if forecast_id not in open_ids:
            raise KeyError(f"No hay una predicción abierta con id {forecast_id}")
        for fid in chain:
            if fid not in open_ids:
                continue
            members = self._members_of(fid, ledger.open_forecasts)
            ledger.discard(fid)
            self.proposals.delete(fid)
            for mid in members:
                ledger.discard(mid)
        if w is not None:
            self.watches.delete(w.root)

    def delete_resolved(self, forecast_id: str) -> None:
        """Borra una resuelta (con sus versiones) y lo que dijo cada voz del comité."""
        ledger = self.store.ledger
        chain, w = self._chain(forecast_id)
        resolved_ids = {r.forecast.id for r in ledger.resolved_forecasts}
        if forecast_id not in resolved_ids:
            raise KeyError(f"No hay una predicción resuelta con id {forecast_id}")
        for fid in chain:
            if fid not in resolved_ids:
                continue
            members = self._members_of(fid, (r.forecast for r in ledger.resolved_forecasts))
            ledger.delete_resolved(fid)
            for mid in members:
                ledger.delete_resolved(mid)
        if w is not None:
            self.watches.delete(w.root)

    def _outcome_for(self, forecast_id: str, outcome: str) -> str:
        """En una previsión numérica se puede resolver con el número que salió."""
        forecast = next((f for f in self.store.ledger.open_forecasts if f.id == forecast_id), None)
        if forecast is None or outcome in forecast.distribution.outcomes:
            return outcome
        spec = numeric.bins_of(forecast)
        value = numeric.parse_number(outcome) if spec else None
        if spec is None or value is None:
            return outcome
        return numeric.label_for(spec[1], value)

    def resolve(self, forecast_id: str, outcome: str) -> list[dict]:
        from oraqlo.memory.calibration import canonical_outcome

        before = {r.forecast.id for r in self.store.ledger.resolved_forecasts}
        ledger = self.store.ledger
        by_id = {f.id: f for f in ledger.open_forecasts}
        if forecast_id not in by_id:
            raise KeyError(f"No hay una predicción abierta con id {forecast_id}")
        if not by_id[forecast_id].distribution.outcomes:
            # Antes de tocar las versiones anteriores: si no, quedarían resueltas y esta no.
            raise ValueError(
                "Esta predicción es un intervalo sin escenarios: no se puede puntuar. Descártala."
            )
        raw = outcome
        outcome = self._outcome_for(forecast_id, raw)
        foreseen = canonical_outcome(by_id[forecast_id].distribution.outcomes, outcome)
        foreseen_here = foreseen in by_id[forecast_id].distribution.outcomes
        chain, w = self._chain(forecast_id)
        for fid in chain:
            if fid not in by_id or fid == forecast_id:
                continue
            # Cada versión se resuelve con lo que salió traducido a SUS escenarios (sus
            # intervalos, sus etiquetas). Si la versión vigente lo contemplaba y esta no
            # (cambiaron los escenarios), no se puede puntuar con justicia: se descarta.
            own = by_id[fid].distribution.outcomes
            label = canonical_outcome(own, self._outcome_for(fid, raw))
            if label in own or not foreseen_here:
                resolve_group(ledger, fid, label)
            else:
                for mid in [fid, *self._members_of(fid, ledger.open_forecasts)]:
                    ledger.discard(mid)
        resolve_group(ledger, forecast_id, outcome)
        for fid in chain:
            self.proposals.delete(fid)
        if w is not None:
            w.enabled = False
            self.watches.save(w)
        return [
            resolved_json(r)
            for r in self.store.ledger.resolved_forecasts
            if r.forecast.id not in before
        ]

    def calibration(
        self,
        kind: str | None = None,
        model: str | None = None,
        days: int | None = None,
        bins: int = 10,
    ) -> dict:
        """Cómo de bien acierta: resumen frente al azar, fiabilidad, tendencia,
        desgloses y peores fallos (ver memory.scorecard), con filtros."""
        ledger = self.store.ledger
        # Solo las de Oraqlo: el mercado es el rival de la Práctica (sale aparte, como
        # referencia) y las preguntas que ya se sabían no cuentan, igual que en los duelos.
        everything, market = scorecard.split_market(ledger.scored_resolved, ledger.open_forecasts)
        items = scorecard.select(everything, kind=kind, model=model, days=days)
        members = scorecard.committee_members(ledger.scored_resolved, ledger.open_forecasts)
        reference = (
            scorecard.select([*market, *members], days=days)
            if kind in (None, "practica") and not model
            else []
        )
        decided = recalibration.decided_markets(
            [*ledger.open_forecasts, *(r.forecast for r in ledger.resolved_forecasts)]
        )
        open_n = sum(
            1
            for f in ledger.open_forecasts
            if not f.post_hoc
            and recalibration.counts_for_score(f, decided)
            and (not kind or scorecard.forecast_kind(f.source, f.question) == kind)
            and (not model or recalibration.model_of(f.source) == model)
        )
        card = scorecard.scorecard(items, bins=bins, reference=reference)
        card["summary"]["open"] = open_n
        return {
            "n": len(items),
            "filters": {
                "kinds": sorted(
                    {
                        scorecard.forecast_kind(r.forecast.source, r.forecast.question)
                        for r in everything
                    },
                    key=scorecard.KINDS.index,
                ),
                "models": sorted(
                    {m for r in everything if (m := recalibration.model_of(r.forecast.source))}
                ),
            },
            **card,
            # Las de cantidad, también con el RPS: cuánto se quedan cerca del intervalo.
            "quantity": scorecard.quantity_score(items),
            # Corrección aprendida por modelo de IA (se aplica a las previsiones nuevas).
            "recalibration": [
                {"model": m, **rc.as_dict()} for m, rc in recalibration.by_model(ledger).items()
            ],
        }
