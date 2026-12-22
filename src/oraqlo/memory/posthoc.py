"""La regla de `post_hoc` sobre lo ya resuelto: qué marcaría y cómo cambia la calibración.

La regla es `events.predicted_late`. Las previsiones nuevas la pasan al guardarse
(`CalibrationLedger.record`); esto la aplica a las que se resolvieron antes de que existiera
o de que aprendiera a leer una fecha. La limpieza diaria la repite, y `oraqlo post-hoc`
enseña el efecto antes de aplicarla."""

from __future__ import annotations

from collections import Counter

from oraqlo.memory import recalibration, scorecard
from oraqlo.memory.calibration import CalibrationLedger


def _shadow(ledger: CalibrationLedger) -> CalibrationLedger:
    """Una copia en memoria para probar sin escribir."""
    copy = CalibrationLedger()
    copy._open = {f.id: f for f in ledger.open_forecasts}
    copy._resolved = ledger.resolved_forecasts
    return copy


def snapshot(ledger: CalibrationLedger) -> dict:
    mine, _market = scorecard.split_market(ledger.scored_resolved, ledger.open_forecasts)
    committee = recalibration.for_model(ledger, "comite")
    return {
        "marked": sum(r.forecast.post_hoc for r in ledger.resolved_forecasts),
        "n": len(mine),
        "brier": sum(r.brier for r in mine) / len(mine) if mine else None,
        "committee_a": committee.a,
        "committee_n": committee.n,
    }


def run(ledger: CalibrationLedger, apply: bool = False) -> dict:
    """Antes, después y filas por fuente. Sin `apply` no escribe nada."""
    before = snapshot(ledger)
    target = ledger if apply else _shadow(ledger)
    late = target.mark_late()
    return {
        "applied": apply,
        "rows": len(late),
        "sources": dict(Counter(r.forecast.source for r in late).most_common()),
        "before": before,
        "after": snapshot(target),
    }


def format_report(report: dict) -> str:
    verb = "Marcadas" if report["applied"] else "Se marcarían"
    lines = [f"{verb} {report['rows']} filas predichas después del evento."]
    lines += [f"  {n:>4}  {source}" for source, n in report["sources"].items()]
    for title, key in (("Antes", "before"), ("Después", "after")):
        s = report[key]
        brier = "—" if s["brier"] is None else f"{s['brier']:.4f}"
        lines.append(
            f"{title + ':':<9}{s['marked']} marcadas · Brier global {brier} (n={s['n']}) · "
            f"factor del comité {s['committee_a']:.2f} (n={s['committee_n']})"
        )
    if report["rows"] and not report["applied"]:
        lines.append("No se ha escrito nada. Para aplicarlo: oraqlo post-hoc --aplicar")
    return "\n".join(lines)
