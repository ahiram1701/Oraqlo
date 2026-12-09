"""Importación de los JSON de la versión TUI (oraqlo_ledger/goals/settings.json), y la
copia de seguridad de la app en ese mismo formato.

Idempotente: importar dos veces no duplica nada. Conserva los Brier ya
calculados tal cual (no se re-puntúa nada: la historia de calibración es sagrada).

La copia (`export_backup`) es un único JSON con el ledger y los objetivos. Los ajustes
no van dentro: guardan claves (p. ej. la privada de Web Push) que no deben salir del PC.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from oraqlo.goaltrack import GoalStore, TrackedGoal, goals_payload
from oraqlo.memory.calibration import CalibrationLedger
from oraqlo.memory.store import JsonLedger, ledger_payload
from oraqlo.store.db import Database
from oraqlo.store.goals import SqliteGoalStore
from oraqlo.store.ledger import SqliteLedger
from oraqlo.store.settings import SettingsStore

LEGACY_FILES = ("oraqlo_ledger.json", "oraqlo_goals.json", "oraqlo_settings.json")
BACKUP_FORMAT = "oraqlo-backup"
BACKUP_PREFIX = "oraqlo_backup"  # oraqlo_backup-AAAA-MM-DD.json (y sus «(1)» del navegador)


class BackupError(ValueError):
    """El archivo no es una copia de seguridad de Oraqlo que se pueda leer."""


def export_backup(ledger: CalibrationLedger, goals: list[TrackedGoal], exported_at: str) -> dict:
    """Todo lo que hace falta para rehacer el historial en otro PC (o tras un desastre)."""
    return {
        "format": BACKUP_FORMAT,
        "version": 1,
        "exported_at": exported_at,
        "oraqlo_ledger.json": ledger_payload(ledger),
        "oraqlo_goals.json": goals_payload(goals),
    }


def legacy_files(files: dict[str, str]) -> dict[str, str]:
    """Los archivos subidos, con su nombre canónico (`LEGACY_FILES`). Una copia de
    seguridad se abre en los suyos. Lanza BackupError con un nombre desconocido o un
    JSON roto."""
    out: dict[str, str] = {}
    for raw_name, text in files.items():
        name = Path(raw_name).name
        try:
            data = json.loads(text)
        except ValueError as e:
            raise BackupError(f"{name} no es un JSON válido.") from e
        if name.startswith(BACKUP_PREFIX) and name.endswith(".json"):
            if not isinstance(data, dict) or data.get("format") != BACKUP_FORMAT:
                raise BackupError(f"{name} no es una copia de seguridad de Oraqlo.")
            for inner in LEGACY_FILES:
                if isinstance(data.get(inner), dict):
                    out[inner] = json.dumps(data[inner], ensure_ascii=False)
            continue
        # «oraqlo_ledger (1).json»: el navegador renombra lo que se descarga dos veces.
        canonical = next(
            (f for f in LEGACY_FILES if name.startswith(f.removesuffix(".json"))), None
        )
        if canonical is None or not name.endswith(".json"):
            raise BackupError(
                f"Elige una copia de seguridad ({BACKUP_PREFIX}-….json) o los archivos "
                f"{', '.join(LEGACY_FILES)} (recibí: {name})."
            )
        out[canonical] = text
    if not out:
        raise BackupError(
            f"Elige una copia de seguridad ({BACKUP_PREFIX}-….json) o los archivos "
            f"{', '.join(LEGACY_FILES)}."
        )
    return out


@dataclass
class ImportReport:
    open_forecasts: int = 0
    resolved_forecasts: int = 0
    goals: int = 0
    settings: int = 0
    missing: list[str] = field(default_factory=list)


def import_legacy(db: Database, directory: str | Path) -> ImportReport:
    directory = Path(directory)
    report = ImportReport()
    ledger = SqliteLedger(db)

    ledger_file = directory / "oraqlo_ledger.json"
    if ledger_file.exists():
        legacy = JsonLedger(ledger_file)
        for f in legacy.open_forecasts:
            if f.id not in {x.id for x in ledger.open_forecasts}:
                ledger.record(f)
                report.open_forecasts += 1
        known = {r.forecast.id for r in ledger.resolved_forecasts}
        for r in legacy.resolved_forecasts:
            if r.forecast.id not in known:
                ledger.import_resolved(r)
                report.resolved_forecasts += 1
    else:
        report.missing.append(ledger_file.name)

    goals_file = directory / "oraqlo_goals.json"
    if goals_file.exists():
        store = SqliteGoalStore(db)
        existing = {g.id for g in store.list_all()}
        for goal in GoalStore(goals_file).list_all():
            if goal.id not in existing:
                store.add(goal)
                report.goals += 1
    else:
        report.missing.append(goals_file.name)

    settings_file = directory / "oraqlo_settings.json"
    if settings_file.exists():
        settings = SettingsStore(db)
        for key, value in json.loads(settings_file.read_text(encoding="utf-8")).items():
            if settings.get(key) is None:
                settings.set(key, value)
                report.settings += 1
    else:
        report.missing.append(settings_file.name)
    return report
