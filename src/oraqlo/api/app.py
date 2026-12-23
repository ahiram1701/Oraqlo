"""API web de Oraqlo (FastAPI). Sirve también el frontend compilado.

    oraqlo serve   →   http://127.0.0.1:8765   (+ `tailscale serve` para el celular)

Todo lo lento (LLM) es un job: POST devuelve {job_id} al instante y el progreso
llega por SSE en /api/jobs/{id}/events (reanudable con Last-Event-ID).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
)
from pydantic import BaseModel, Field

from oraqlo import __version__, windows_handover
from oraqlo.api.auth import AuthError, check_request, identify
from oraqlo.api.cases import cases_router
from oraqlo.api.common import _message, require_local
from oraqlo.api.goals import goals_router
from oraqlo.api.jobs import jobs_router
from oraqlo.api.ledger import ledger_router
from oraqlo.api.practice import practice_router
from oraqlo.api.push import push_router
from oraqlo.services.core import OraqloService
from oraqlo.services.doctor import probe_model, probe_provider, probe_web_search, run_checks
from oraqlo.services.jobs import JobRunner
from oraqlo.services.network import (
    HTTPS_PORT,
    MAX_PORT,
    MIN_PORT,
    TailscaleServe,
    port_in_use,
    published_https,
    set_published_https,
    write_port_file,
)
from oraqlo.services.notify import SETTING as NOTIFY_SETTING
from oraqlo.services.notify import DesktopNotifier
from oraqlo.services.notify import supported as notify_supported
from oraqlo.services.push import PushService, job_notification, practice_alert
from oraqlo.services.scheduler import PeriodicTask, Scheduler
from oraqlo.services.userconfig import ConfigError, apply_changes, set_secret, toml_roles
from oraqlo.updater import (
    UpdateError,
    UpdateNetworkError,
    Updater,
    is_managed,
    is_newer,
    refresh_launcher,
)

log = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"


# ── esquemas de entrada ──────────────────────────────────────────────────


class ModelTestIn(BaseModel):
    model: str | None = Field(None, max_length=200)


class CustomProviderIn(BaseModel):
    type: Literal["openai", "anthropic", "ollama"] = "openai"
    base_url: str | None = Field(None, max_length=500)
    # None: se deja la clave que hubiera; "": sin clave (p. ej. un servidor local).
    key: str | None = Field(None, max_length=1000)


# ── fábrica ──────────────────────────────────────────────────────────────


JOB_RETENTION_DAYS = 60


def prune_backups(backups_dir: Path, daily: int = 7, pre_update: int = 3) -> None:
    """Conserva los últimos `daily` backups diarios y `pre_update` previos a updates."""
    for pattern, keep in (("daily-*.db", daily), ("pre-*.db", pre_update)):
        files = sorted(backups_dir.glob(pattern), key=lambda f: f.stat().st_mtime)
        for old in files[: max(0, len(files) - keep)]:
            old.unlink(missing_ok=True)


class PortChange(BaseModel):
    port: int = Field(ge=MIN_PORT, le=MAX_PORT)


class KeyIn(BaseModel):
    value: str = Field(min_length=1, max_length=1000)


class ConfigIn(BaseModel):
    # {rol: {provider, model, temperature, effort}}; None o "" quita el ajuste.
    roles: dict[str, dict[str, Any]] | None = None
    updates_mode: Literal["auto", "notify", "off"] | None = None
    allowed_users: list[str] | None = None


class CommitteeIn(BaseModel):
    # "auto": los recomendados del catálogo; "custom": `models`; "off": sin comité.
    mode: Literal["auto", "custom", "off"]
    models: list[str] = Field(default_factory=list, max_length=8)


class LegacyIn(BaseModel):
    # nombre de archivo (oraqlo_ledger.json, ...) -> contenido JSON como texto
    files: dict[str, str]


class TailscaleIn(BaseModel):
    enabled: bool


class ToggleIn(BaseModel):
    enabled: bool


def create_app(
    service: OraqloService | None = None,
    background: bool = True,
    tailscale: TailscaleServe | None = None,
) -> FastAPI:
    """`background=False` (tests): sin scheduler; los jobs siguen corriendo en hilos."""
    service = service or OraqloService()
    runner = JobRunner(service)
    scheduler = Scheduler(service.store.settings)
    push = PushService(service.store.db, service.store.settings)
    started = time.time()

    def notify_job(job: dict) -> None:
        if job.get("kind") == "watch":
            # La vigilancia corre sola: solo avisa de lo que cambió de verdad.
            for alert in (job.get("result") or {}).get("alerts") or []:
                push.send(alert["title"], alert["body"], url=alert["url"], tag=alert["tag"])
            return
        if job.get("kind") == "resolve_check":
            found = (job.get("result") or {}).get("found") or []
            if found:
                one = f"«{found[0]['question'][:80]}»: parece que pasó «{found[0]['label']}»."
                more = f" Y {len(found) - 1} más." if len(found) > 1 else ""
                push.send(
                    "Confirma qué pasó",
                    f"{one}{more} Confírmalo con un toque."[:300],
                    url="/predicciones",
                    tag="forecasts-due",
                )
            return
        if job.get("kind") == "practice":
            # Corre sola cada hora: se cuentan los fallos seguidos y solo se avisa al 2.º.
            failures = 0
            if job.get("status") == "failed":
                failures = int(service.store.settings.get("practice.failures", 0)) + 1
            service.store.settings.set("practice.failures", failures)
            alert = practice_alert(job, failures)
            if alert:
                push.send(*alert, tag="practice")
            return
        note = job_notification(job)
        if note:
            push.send(*note, tag=f"job-{job.get('id')}")

    runner.listeners.append(notify_job)

    def notify_overdue() -> None:
        """Un aviso por hito vencido (una sola vez por hito)."""
        from oraqlo.goaltrack import GoalTracker as _Tracker

        notified = set(service.store.settings.get("push.notified_milestones", []))
        overdue = _Tracker(service.store.goals, service.store.ledger).overdue_milestones()
        # Solo se recuerdan los que siguen vencidos: la lista no crece para siempre.
        notified &= {f"{goal.id}:{m.text}:{m.target_date}" for goal, m in overdue}
        for goal, m in overdue:
            key = f"{goal.id}:{m.text}:{m.target_date}"
            if key in notified:
                continue
            push.send(
                "Hito vencido",
                f"{goal.goal}: «{m.text}» era para el {m.target_date}. Márcalo o re-planifica.",
                url=f"/objetivos/{goal.id}",
                tag=f"milestone-{goal.id}",
            )
            notified.add(key)
        service.store.settings.set("push.notified_milestones", sorted(notified))

        # Predicciones que ya deberían saberse: sin resolverlas, la calibración no
        # aprende. Un aviso cuando aparecen nuevas, no uno por predicción.
        told = set(service.store.settings.get("push.notified_forecasts", []))
        due = [f for f in service.overdue_forecasts() if f.id not in told]
        if due:
            n = len(due)
            push.send(
                "Predicciones para resolver",
                f"{n} predicción{'es' if n > 1 else ''} ya debería{'n' if n > 1 else ''} "
                "saberse. Marca qué pasó para que Oraqlo aprenda.",
                url="/predicciones",
                tag="forecasts-due",
            )
            open_ids = {f.id for f in service.store.ledger.open_forecasts}
            told = (told & open_ids) | {f.id for f in due}  # sin crecer para siempre
            service.store.settings.set("push.notified_forecasts", sorted(told))

    scheduler.add(
        PeriodicTask(
            "milestones",
            lambda: timedelta(hours=6),
            lambda: push.count() > 0 or push.desktop_enabled(),
            notify_overdue,
            run_on_start=True,
        )
    )

    # Práctica autónoma: su tarea periódica y sus endpoints viven en api/practice.py.
    practice_routes = practice_router(service, runner, scheduler)

    def submit_watch() -> None:
        """Mira cada poco si alguna vigilancia toca; el intervalo de cada una y el
        presupuesto diario los respeta `watch_due`. Si no toca nada, también se apunta."""
        if runner.active("watch"):
            return
        if service.watch_due():
            runner.submit_unique("watch", {})
            return
        orphans = service.close_orphan_watches()
        detail = service.watch_idle()
        if orphans:  # solo si las hay: la fila del día la comparten las pasadas siguientes
            detail["orphans"] = orphans
        runner.note_idle("watch", detail)

    scheduler.add(
        PeriodicTask(
            "watch",
            # Cada 15 min (mirar es barato: no llama a nadie si nada toca). Con una
            # hora, una vigilancia de 1,5 h acababa corriendo cada 2 h.
            lambda: timedelta(minutes=15),
            lambda: bool(service.watches.roots()),
            submit_watch,
        )
    )

    def submit_resolve_check() -> None:
        if runner.active("resolve_check") == 0 and service.resolve_due():
            runner.submit_unique("resolve_check", {})

    scheduler.add(
        PeriodicTask(
            "resolve-check",
            lambda: timedelta(hours=6),
            lambda: True,
            submit_resolve_check,
            run_on_start=True,
        )
    )

    # ── auto-actualización ────────────────────────────────────────────────
    settings = service.store.settings
    cfg = service.config
    updater = Updater(cfg.home, cfg.updates.repo, cfg.updates.channel, db_path=cfg.db_path)
    managed = is_managed(updater.layout)
    if push.desktop is None and notify_supported(managed):
        push.desktop = DesktopNotifier(cfg.home)
    staging: dict[str, threading.Thread | None] = {"thread": None}

    def request_restart() -> None:
        """Pide al servidor salir con RESTART_EXIT_CODE: el lanzador arranca la versión nueva."""
        app.state.restart_requested = True
        server = getattr(app.state, "server", None)
        if server is not None:
            server.should_exit = True

    def note_update(status: str, detail: str) -> None:
        """Último resultado, con su fecha: sin ella, un error viejo parece el estado actual."""
        at = datetime.now(UTC).isoformat()
        settings.set("update.last_result", {"status": status, "detail": detail, "at": at})

    def stage_in_background() -> None:
        current = staging["thread"]
        if current is not None and current.is_alive():
            return

        def work() -> None:
            try:
                result = updater.stage(managed=managed)
                if result.status == "staged":
                    settings.set("update.staged", result.version)
                note_update(result.status, result.detail)
            except UpdateError as e:
                log.warning("Actualización abortada: %s", e)
                note_update("error", str(e))
                if isinstance(e, UpdateNetworkError):
                    # El tick que la lanzó ya terminó bien: el reintento se pide aquí.
                    scheduler.retry_soon("updates", str(e))
            except Exception as e:  # cualquier otro fallo debe verse, no matar el hilo en silencio
                log.exception("Actualización abortada por un error inesperado")
                note_update("error", f"Error inesperado: {e}"[:300])

        thread = threading.Thread(target=work, name="oraqlo-update", daemon=True)
        staging["thread"] = thread
        thread.start()

    def check_updates() -> dict:
        """Lanza UpdateError si no pudo comprobar (ya apuntado en `update.last_result`)."""
        try:
            result = updater.check()
        except UpdateError as e:
            note_update("error", str(e))
            raise
        # Antes de preparar nada: borra el error anterior, y si preparar falla lo repone.
        note_update(result.status, result.detail)
        settings.set("update.last_check", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        settings.set("update.available", result.version if result.status == "available" else None)
        if result.status == "available":
            if not managed:
                return {
                    "status": "unmanaged",
                    "detail": result.detail + " Esta copia es de desarrollo: actualízala con git.",
                }
            if settings.get("update.staged") == result.version:
                # Ya preparada: rehacerla borraría su entorno justo cuando puede activarse.
                return {
                    "status": "staged",
                    "detail": f"Versión {result.version} lista para activarse.",
                }
            if cfg.updates.mode == "auto" or settings.get("update.approved"):
                stage_in_background()
                return {
                    "status": "staging",
                    "detail": result.detail + " Preparándola en segundo plano…",
                }
        return {"status": result.status, "detail": result.detail}

    def apply_staged() -> None:
        version = settings.get("update.staged")
        if not version or runner.active():
            return  # con trabajos en curso se pospone al siguiente tick
        current = staging["thread"]
        if current is not None and current.is_alive():
            return  # aún se está instalando: activarla ahora la dejaría a medias
        if cfg.updates.mode != "auto" and not settings.get("update.approved"):
            return
        updater.activate(version, cfg.backups_dir)
        updater.layout.prune()
        settings.set("update.staged", None)
        settings.set("update.approved", False)
        settings.set("update.pending_notice", version)
        request_restart()

    def update_check_now() -> dict:
        """Para los botones: el fallo es una respuesta más, no un error HTTP."""
        try:
            return check_updates()
        except UpdateError as e:
            return {"status": "error", "detail": str(e)}

    def periodic_update_check() -> None:
        check_updates()  # si falla, la excepción hace que el planificador reintente pronto

    scheduler.add(
        PeriodicTask(
            "updates",
            lambda: timedelta(hours=cfg.updates.interval_hours),
            lambda: cfg.updates.mode != "off",
            periodic_update_check,
            run_on_start=True,
        )
    )
    scheduler.add(
        PeriodicTask(
            "update-apply",
            lambda: timedelta(minutes=1),
            lambda: managed and bool(settings.get("update.staged")),
            apply_staged,
            run_on_start=True,
        )
    )

    def daily_backup() -> None:
        stamp = time.strftime("%Y%m%d")
        service.store.db.backup_to(cfg.backups_dir / f"daily-{stamp}.db")
        prune_backups(cfg.backups_dir)

    def cleanup() -> None:
        """Lo que crecería sin límite: jobs y eventos viejos, hitos ya avisados."""
        removed = service.store.db.prune_jobs(days=JOB_RETENTION_DAYS)
        if removed:
            log.info("Limpieza: %d jobs de más de %d días", removed, JOB_RETENTION_DAYS)
        service.tidy_watches()
        late = service.store.ledger.mark_late()
        if late:
            log.info("Calibración: %d filas predichas después del evento ya no cuentan", len(late))
        notified = settings.get("push.notified_milestones", [])
        if len(notified) > 500:
            settings.set("push.notified_milestones", notified[-500:])

    scheduler.add(
        PeriodicTask(
            "cleanup", lambda: timedelta(hours=24), lambda: True, cleanup, run_on_start=True
        )
    )

    scheduler.add(
        PeriodicTask(
            "backup", lambda: timedelta(hours=24), lambda: True, daily_backup, run_on_start=True
        )
    )

    def startup_notices() -> None:
        pending = settings.get("update.pending_notice")
        if pending and pending == __version__:
            push.send(
                f"Oraqlo actualizado a {__version__}",
                "Toca para ver las novedades.",
                "/ajustes",
                tag="update",
            )
            settings.set("update.pending_notice", None)
        marker = updater.layout.root / "rolled_back.txt"
        if marker.exists():
            what = marker.read_text(encoding="utf-8").strip()
            push.send(
                "Actualización revertida",
                f"La versión nueva no arrancó ({what}). Sigues en la anterior.",
                "/ajustes",
            )
            marker.unlink(missing_ok=True)

    # ── puerto y tailnet ──────────────────────────────────────────────────
    ts = tailscale or TailscaleServe()
    app_dir = updater.layout.root

    def sync_tailscale() -> None:
        """Si el lanzador movió el puerto, `tailscale serve` debe seguirlo (la URL no
        cambia). Antes, deja la raíz de la tailnet si una versión vieja la ocupó."""
        port = getattr(app.state, "port", None)
        if not (managed and port and published_https(app_dir) is not None):
            return
        try:
            ts.migrate_from_root(app_dir, port)
            https = published_https(app_dir)
            if https is not None and https != 443:
                ts.ensure(port, https)
        except Exception:
            log.exception("No pude sincronizar tailscale serve")

    def refresh_launcher_file() -> None:
        if managed:
            try:
                refresh_launcher(updater.layout)
            except Exception:
                log.exception("No pude actualizar el lanzador")

    def replace_old_windows() -> None:
        # Tras actualizar, la ventana abierta puede ser de otra versión (y no saber
        # relanzarse sola): el servidor nuevo la cambia por la de su versión.
        time.sleep(5)  # que el servidor ya responda cuando la ventana nueva pregunte
        windows_handover.replace_old_windows(
            updater.layout.home, __version__, note=updater.layout.log
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        threading.Thread(target=sync_tailscale, name="oraqlo-tailscale", daemon=True).start()
        refresh_launcher_file()
        recovered = runner.recover()
        if recovered:
            log.warning("%d job(s) interrumpidos por reinicio marcados como fallidos", recovered)
        try:
            startup_notices()
        except Exception:
            log.exception("Avisos de arranque fallidos")
        if background:
            scheduler.start()
            if managed and windows_handover.supported():
                threading.Thread(
                    target=replace_old_windows, name="oraqlo-ventana", daemon=True
                ).start()
        yield
        scheduler.stop()
        runner.shutdown(wait=False)

    app = FastAPI(title="Oraqlo", version=__version__, lifespan=lifespan)
    app.state.service = service
    app.state.runner = runner
    app.state.scheduler = scheduler
    app.state.push = push
    app.state.notify_overdue = notify_overdue  # para los tests
    app.state.updater = updater
    app.state.restart_requested = False
    app.state.request_restart = request_restart
    app.state.check_updates = check_updates
    app.state.apply_staged = apply_staged

    @app.middleware("http")
    async def auth(request: Request, call_next):
        try:
            check_request(request)
            request.state.identity = identify(request, service.config.server.allowed_users)
        except AuthError as e:
            return JSONResponse({"detail": e.detail}, status_code=e.status)
        return await call_next(request)

    # ── sistema ───────────────────────────────────────────────────────────

    def _pending(key: str) -> str | None:
        # Tras actualizarse, lo guardado puede ser la versión que ya corre: no es novedad.
        value = settings.get(key)
        return value if isinstance(value, str) and is_newer(value, __version__) else None

    @app.get("/api/health")
    def health() -> dict:
        return {
            "app": "oraqlo",
            "status": "ok",
            "version": __version__,
            "db_version": service.store.db.version,
            "uptime_s": round(time.time() - started),
            "active_jobs": runner.active(),
            "update": {
                "available": _pending("update.available"),
                "staged": _pending("update.staged"),
                "mode": cfg.updates.mode,
                "managed": managed,
                "last_check": settings.get("update.last_check"),
                "last_result": settings.get("update.last_result"),
            },
        }

    @app.post("/api/update/check")
    def update_check() -> dict:
        return update_check_now()

    @app.post("/api/update/apply", dependencies=[Depends(require_local)])
    def update_apply() -> dict:
        """Modo `notify`: el usuario aprueba; se prepara y se activa cuando no haya trabajos."""
        if not managed:
            raise HTTPException(
                409, "Esta copia no es una instalación gestionada: actualízala con git."
            )
        settings.set("update.approved", True)
        result = update_check_now()
        return {
            **result,
            "detail": result["detail"] + " Se activará cuando no haya análisis en curso.",
        }

    @app.post("/api/update/rollback", dependencies=[Depends(require_local)])
    def update_rollback() -> dict:
        """Vuelve a la versión anterior instalada y reinicia."""
        if not managed:
            raise HTTPException(409, "Esta copia no es una instalación gestionada.")
        if runner.active():
            raise HTTPException(409, "Hay análisis en curso: inténtalo cuando terminen.")
        try:
            version = updater.rollback()
        except UpdateError as e:
            raise HTTPException(409, str(e)) from e
        settings.set("update.staged", None)
        settings.set("update.approved", False)
        request_restart()
        return {"version": version, "restarting": True, "detail": f"Volviendo a {version}..."}

    def tailscale_info() -> dict:
        status = ts.status() if ts.installed else {}
        published = published_https(app_dir)
        https = published or HTTPS_PORT
        return {
            "installed": ts.installed,
            "state": ts.state(status),
            "enabled": published is not None,
            "https_port": https,
            "url": ts.url(status, https) if ts.installed else None,
            "serving_port": ts.serving_port(https) if ts.installed else None,
        }

    @app.get("/api/server")
    def server_info() -> dict:
        port = getattr(app.state, "port", None)
        return {
            "port": port,
            "local_url": f"http://127.0.0.1:{port}" if port else None,
            "managed": managed,
            "tailscale": tailscale_info(),
        }

    @app.put("/api/server/tailscale", dependencies=[Depends(require_local)])
    def set_tailscale(body: TailscaleIn) -> dict:
        """Publica (o retira) Oraqlo en la tailnet para abrirlo desde el celular."""
        port = getattr(app.state, "port", None)
        if body.enabled:
            state = ts.state()
            if state == "missing":
                raise HTTPException(409, "Instala Tailscale en este PC primero.")
            if state != "running":
                raise HTTPException(409, "Abre Tailscale en este PC e inicia sesión.")
            if not port:
                raise HTTPException(409, "No sé en qué puerto corre Oraqlo.")
            if published_https(app_dir) == 443:
                ts.migrate_from_root(app_dir, port)
            https = published_https(app_dir) or ts.free_https_port(port)
            ts.ensure(port, https)
            if ts.serving_port(https) != port:
                raise HTTPException(502, "Tailscale no aceptó la publicación. Inténtalo de nuevo.")
            set_published_https(app_dir, https)
        else:
            https = published_https(app_dir)
            # Solo se retira lo que apunta a Oraqlo: la raíz u otros puertos son de otras apps.
            if https is not None and ts.serving_port(https) == port:
                ts.disable(https)
            set_published_https(app_dir, None)
        return tailscale_info()

    @app.put("/api/server/port", dependencies=[Depends(require_local)])
    def change_port(body: PortChange) -> dict:
        """Guarda el puerto nuevo y reinicia: el lanzador arranca Oraqlo en él."""
        if not managed:
            raise HTTPException(
                409,
                "Esta copia no es una instalación gestionada (copia de desarrollo).",
            )
        current = getattr(app.state, "port", None)
        if body.port == current:
            return {"port": current, "restarting": False, "detail": "Oraqlo ya usa ese puerto."}
        if port_in_use(body.port):
            raise HTTPException(
                409, f"El puerto {body.port} ya lo usa otra aplicación. Elige otro."
            )
        if runner.active():
            raise HTTPException(409, "Hay análisis en curso: cambia el puerto cuando terminen.")
        write_port_file(app_dir, body.port)
        request_restart()
        return {
            "port": body.port,
            "restarting": True,
            "local_url": f"http://127.0.0.1:{body.port}",
            "detail": f"Oraqlo se reinicia en el puerto {body.port}.",
        }

    @app.get("/api/me")
    def me(request: Request) -> dict:
        ident = request.state.identity
        return {"login": ident.login, "name": ident.name, "via": ident.via}

    @app.get("/api/providers")
    def providers() -> dict:
        return service.providers_view()

    @app.get("/api/providers/{name}/models")
    def provider_models(name: str) -> dict:
        try:
            provider = service.registry.get(name)
            models = provider.list_models()
        except KeyError as e:
            raise HTTPException(404, _message(e)) from e
        except Exception as e:
            raise HTTPException(502, str(e)) from e
        # Ollama: con los modelos de la nube y si están en el PC (para elegir sin teclear).
        catalog_fn = getattr(provider, "catalog", None)
        try:
            catalog = catalog_fn() if callable(catalog_fn) else None
        except Exception:
            catalog = None
        if catalog is None:
            catalog = [{"name": m, "cloud": False, "size": None, "installed": True} for m in models]
        return {"models": models, "catalog": catalog}

    @app.post("/api/providers/{name}/test")
    def provider_test(name: str, body: ModelTestIn | None = None) -> dict:
        if name not in service.registry.names():
            raise HTTPException(404, f"Proveedor desconocido: {name}")
        if body is not None and body.model:
            return probe_model(service.registry, name, body.model)
        return probe_provider(service.registry, name).as_dict()

    @app.get("/api/ollama")
    def ollama_status() -> dict:
        return service.ollama_status()

    @app.post("/api/metaculus/test", dependencies=[Depends(require_local)])
    def metaculus_test() -> dict:
        from oraqlo.forecaster.markets import MetaculusSource

        ok, detail = MetaculusSource().check()
        return {"ok": ok, "detail": detail}

    @app.get("/api/providers/custom")
    def custom_providers() -> list[dict]:
        return service.custom_providers_view()

    @app.put("/api/providers/custom/{name}", dependencies=[Depends(require_local)])
    def put_custom_provider(name: str, body: CustomProviderIn) -> dict:
        from oraqlo.services.doctor import probe_provider
        from oraqlo.services.userconfig import check_provider_name, provider_key_env

        try:
            check_provider_name(name)
            env = provider_key_env(name)
            existing = cfg.providers.get(name)
            has_key = bool(body.key) or (
                body.key is None and existing is not None and bool(existing.api_key_env)
            )
            new = apply_changes(
                cfg.home,
                {
                    "providers": {
                        name: {
                            "type": body.type,
                            "base_url": body.base_url,
                            "api_key_env": env if has_key else None,
                        }
                    }
                },
            )
            if body.key == "":
                set_secret(cfg.home, env, None, {env})
            elif body.key:
                set_secret(cfg.home, env, body.key, {env})
        except ConfigError as e:
            raise HTTPException(400, str(e)) from e
        service.reload_config(new)
        return {
            "providers": service.custom_providers_view(),
            "check": probe_provider(service.registry, name).as_dict(),
        }

    @app.delete("/api/providers/custom/{name}", dependencies=[Depends(require_local)])
    def delete_custom_provider(name: str) -> list[dict]:
        from oraqlo.config import ROLES
        from oraqlo.services.userconfig import provider_key_env

        if name not in cfg.providers:
            raise HTTPException(404, f"No hay ninguna API propia llamada «{name}».")
        using = [r for r in ROLES if cfg.role(r).provider == name]
        if using:
            raise HTTPException(
                409,
                f"La usa{'n' if len(using) > 1 else ''} {', '.join(using)}: cámbia"
                f"{'les' if len(using) > 1 else 'le'} el proveedor en «Modelos del panel» antes de quitarla.",
            )
        try:
            new = apply_changes(cfg.home, {"providers": {name: None}})
            env = provider_key_env(name)
            set_secret(cfg.home, env, None, {env})
        except ConfigError as e:
            raise HTTPException(400, str(e)) from e
        service.reload_config(new)
        return service.custom_providers_view()

    @app.post("/api/websearch/test")
    def websearch_test() -> dict:
        return probe_web_search().as_dict()

    # ── primer arranque y configuración desde la app ──────────────────────

    @app.get("/api/setup")
    def setup_status(request: Request) -> dict:
        ready = not service.needs_setup()
        return {
            "ready": ready,
            "needs_setup": not ready and not settings.get("setup.skipped"),
            "local": request.state.identity.via == "local",
            "legacy_imported": bool(settings.get("setup.legacy_imported")),
        }

    @app.post("/api/setup/skip")
    def setup_skip() -> dict:
        settings.set("setup.skipped", True)
        return {"ok": True}

    @app.put("/api/keys/{env}", dependencies=[Depends(require_local)])
    def put_key(env: str, body: KeyIn) -> dict:
        try:
            set_secret(cfg.home, env, body.value, service.key_envs())
        except ConfigError as e:
            raise HTTPException(400, str(e)) from e
        service.reload_config()
        return service.providers_view()

    @app.delete("/api/keys/{env}", dependencies=[Depends(require_local)])
    def delete_key(env: str) -> dict:
        try:
            set_secret(cfg.home, env, None, service.key_envs())
        except ConfigError as e:
            raise HTTPException(400, str(e)) from e
        service.reload_config()
        return service.providers_view()

    def config_view() -> dict:
        return {
            "roles": toml_roles(cfg.home),
            "updates_mode": cfg.updates.mode,
            "allowed_users": list(cfg.server.allowed_users),
        }

    @app.get("/api/config")
    def get_config() -> dict:
        return config_view()

    @app.put("/api/config", dependencies=[Depends(require_local)])
    def put_config(body: ConfigIn) -> dict:
        changes = body.model_dump(exclude_none=True)
        known = set(service.registry.names())
        for role, fields in (changes.get("roles") or {}).items():
            provider = (fields or {}).get("provider")
            if provider and provider not in known:
                raise HTTPException(400, f"Proveedor desconocido para {role}: {provider}")
        try:
            new = apply_changes(cfg.home, changes)
        except ConfigError as e:
            raise HTTPException(400, str(e)) from e
        service.reload_config(new)
        return config_view()

    @app.get("/api/committee")
    def get_committee() -> dict:
        return service.committee_view()

    @app.put("/api/committee", dependencies=[Depends(require_local)])
    def put_committee(body: CommitteeIn) -> dict:
        committee = {"auto": None, "off": [], "custom": body.models}[body.mode]
        if body.mode == "custom" and not body.models:
            raise HTTPException(400, "Elige al menos un modelo (o desactiva el comité).")
        try:
            new = apply_changes(cfg.home, {"committee": committee})
        except ConfigError as e:
            raise HTTPException(400, str(e)) from e
        service.reload_config(new)
        return service.committee_view()

    # ── avisos de Windows ────────────────────────────────────────────────

    def notify_view() -> dict:
        return {
            "supported": push.desktop is not None and push.desktop.available,
            "enabled": push.desktop_enabled(),
        }

    @app.get("/api/notify/windows")
    def get_notify_windows() -> dict:
        return notify_view()

    @app.put("/api/notify/windows", dependencies=[Depends(require_local)])
    def put_notify_windows(body: ToggleIn) -> dict:
        settings.set(NOTIFY_SETTING, body.enabled)
        return notify_view()

    @app.post("/api/notify/windows/test", dependencies=[Depends(require_local)])
    def test_notify_windows() -> dict:
        if not push.desktop_enabled():
            raise HTTPException(409, "Los avisos de Windows están desactivados o no disponibles.")
        ok = push.desktop.send("Oraqlo", "Así se verán los avisos en este PC.", "/ajustes")
        if not ok:
            raise HTTPException(502, "Windows no mostró el aviso.")
        return {"ok": True}

    @app.get("/api/doctor")
    def doctor() -> dict:
        checks = [
            c.as_dict()
            for c in run_checks(service.config, service.store, ping=True, registry=service.registry)
        ]
        names = {
            "backup": "Backup diario",
            "practice": "Práctica automática",
            "updates": "Actualizaciones",
            "milestones": "Avisos de hitos",
            "cleanup": "Limpieza",
            "watch": "Vigilancias",
            "resolve-check": "Buscar resultados",
            "update-apply": "Instalar actualización",
        }
        failed = scheduler.errors()
        for task, err in failed.items():
            checks.append(
                {
                    "name": names.get(task, task),
                    "ok": False,
                    "detail": f"Falló la última vez: {err['error']}",
                    # En UTC: la interfaz lo muestra en la hora local del usuario.
                    "at": err["at"],
                    "fix": "Se reintenta sola en unos minutos.",
                    "optional": False,
                }
            )
        last = settings.get("update.last_result") or {}
        if last.get("status") == "error" and "updates" not in failed and cfg.updates.mode != "off":
            # Falló al preparar la versión (p. ej. pip) y no hay reintento rápido: sin
            # decirlo, esperar horas parece una avería.
            checks.append(
                {
                    "name": names["updates"],
                    "ok": False,
                    "detail": last["detail"],
                    "at": last.get("at"),
                    "fix": "Se reintenta en la próxima comprobación automática, cada "
                    f"{cfg.updates.interval_hours:g} h. Para no esperar: Ajustes → Sistema → "
                    "Buscar actualización.",
                    "optional": False,
                }
            )
        return {"ok": all(c["ok"] or c["optional"] for c in checks), "checks": checks}

    @app.post("/api/import-legacy", dependencies=[Depends(require_local)])
    def import_legacy_files(body: LegacyIn) -> dict:
        """Importa una copia de seguridad o los JSON de la versión TUI (los sube el
        navegador; no hay rutas). Importar dos veces no duplica nada."""
        import tempfile

        from oraqlo.store.legacy import BackupError, import_legacy, legacy_files

        try:
            files = legacy_files(body.files)
        except BackupError as e:
            raise HTTPException(400, str(e)) from e
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in files.items():
                (Path(tmp) / name).write_text(text, encoding="utf-8")
            try:
                report = import_legacy(service.store.db, tmp)
            except Exception as e:
                raise HTTPException(400, f"No pude importar: {e}") from e
        # import_legacy escribe por su cuenta en la BD: el ledger y los objetivos en
        # memoria se releen para que lo importado se vea sin reiniciar.
        service.store.ledger.reload()
        service.store.goals.reload()
        settings.set("setup.legacy_imported", True)
        return {
            "open_forecasts": report.open_forecasts,
            "resolved_forecasts": report.resolved_forecasts,
            "goals": report.goals,
            "settings": report.settings,
        }

    # ── dominios con router propio ────────────────────────────────────────

    app.include_router(cases_router(service, runner))
    app.include_router(jobs_router(runner))
    app.include_router(ledger_router(service, runner))
    app.include_router(goals_router(service, runner))
    app.include_router(push_router(push, settings))

    # ── práctica ──────────────────────────────────────────────────────────

    app.include_router(practice_routes)

    # ── frontend estático (SPA) ───────────────────────────────────────────

    index = STATIC_DIR / "index.html"

    def index_page() -> HTMLResponse:
        # La versión va dentro del HTML: el service worker guarda este HTML junto con
        # su interfaz, así que la página sabe de qué versión es y puede notar que el
        # servidor ya es otra (ver web/src/lib/appVersion.ts).
        html = index.read_text(encoding="utf-8").replace(
            "</head>", f'<meta name="oraqlo-version" content="{escape(__version__)}" />\n</head>', 1
        )
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "Ruta de API desconocida")
        target = (STATIC_DIR / path).resolve()
        if target == index.resolve():
            return index_page()
        if path and target.is_file() and STATIC_DIR.resolve() in target.parents:
            return FileResponse(target)
        if index.exists():
            return index_page()
        return PlainTextResponse(
            "Oraqlo API en marcha. El frontend no está compilado (cd web && npm run build).",
            status_code=200,
        )

    return app
