import { Link, useNavigate } from "react-router-dom";
import { parseDate, pct } from "../lib/api";
import { Icon } from "./icons";
import { BreakPoints, LeversRanked, Premortem, RivalNote, VoicesNote, WatchNote } from "./Insights";
import { ProbBars } from "./ProbBars";
import { Badge, VerdictBadge, cx, plainProbability, verdictInfo } from "./ui";

function topOutcome(outcomes: Record<string, number>): [string, number] | null {
  const sorted = Object.entries(outcomes ?? {}).sort((a, b) => b[1] - a[1]);
  return sorted[0] ?? null;
}

/** Cuándo se sabrá: fecha de la previsión + horizonte. */
export function resolvesOn(forecast: any): string | null {
  const days = Number(forecast?.horizon_days);
  if (!Number.isFinite(days) || days <= 0) return null;
  const start = forecast?.created_at ? parseDate(forecast.created_at) : new Date();
  if (Number.isNaN(start.getTime())) return null;
  const end = new Date(start.getTime() + days * 86_400_000);
  return end.toLocaleDateString("es", { day: "numeric", month: "long", year: "numeric" });
}

/** Lo que más explica la previsión primero: tasa base y razonamiento. */
export function rankAssumptions(assumptions: string[]): string[] {
  const weight = (a: string) => (a.startsWith("Tasa base") ? 0 : a.startsWith("Razonamiento") ? 1 : 2);
  return [...assumptions].sort((a, b) => weight(a) - weight(b));
}

const num = (x: number) => x.toLocaleString("es", { maximumFractionDigits: 2 });

function confidenceWords(c: number) {
  return c >= 0.8 ? "alta" : c >= 0.6 ? "media" : "baja";
}

/** Texto plano del resultado, para compartirlo. */
export function resultText(question: string, result: any): string {
  if (result?.kind === "goal") {
    return `${question}\nProbabilidad de lograrlo: ${pct(result.baseline_p)} → ${pct(result.with_plan_p)} con el plan.\n${result.plan?.summary ?? ""}`;
  }
  const top = topOutcome(result?.forecast?.outcomes ?? {});
  const lines = Object.entries(result?.forecast?.outcomes ?? {})
    .sort((a: any, b: any) => b[1] - a[1])
    .map(([k, v]) => `• ${k}: ${pct(v as number)}`);
  const plain = splitAnswer(result?.forecast?.assumptions ?? []).answer;
  const answer = [plain ?? "", top ? `Lo más probable: ${top[0]} (${pct(top[1])})` : "", ...lines].filter(Boolean);
  if (result?.kind === "cycle") {
    const v = verdictInfo(result.verdict?.decision);
    const todo = [`Qué hacer (${v.label}): ${result.recommendation?.action?.description ?? ""}`, result.verdict?.rationale ?? ""];
    return [question, ...answer, ...(answer.length ? [""] : []), ...todo.filter(Boolean)].join("\n");
  }
  return [question, ...answer].join("\n");
}

/** La respuesta, arriba y grande; los detalles, debajo. */
export function ResultCard({ result }: { result: any }) {
  if (result?.kind === "goal") {
    const up = result.uplift as number;
    return (
      <div className="result-glow -mx-4 -mt-4 space-y-4 rounded-t-2xl px-4 pt-5 pb-1 sm:-mx-5 sm:-mt-5 sm:px-5">
        <p className="text-sm text-muted">Probabilidad de lograrlo</p>
        <div className="flex flex-wrap items-end gap-3">
          <span className="display-number text-muted">{pct(result.baseline_p)}</span>
          <Icon name="back" className="mb-2 size-6 rotate-180 text-muted" />
          <span className="display-number brand-text">{pct(result.with_plan_p)}</span>
          <Badge tone={up > 0 ? "good" : "bad"}>
            {up >= 0 ? "+" : ""}
            {Math.round(up * 100)} puntos con el plan
          </Badge>
        </div>
        {up <= 0 && <p className="text-sm text-bad">El plan no mejora tus probabilidades: revísalo antes de invertir esfuerzo.</p>}
        <p className="text-sm">{result.plan.summary}</p>
        <LeversRanked levers={result.plan.levers} />
        <ol className="space-y-2 text-sm">
          {result.plan.steps.map((s: any) => (
            <li key={s.order} className="flex gap-3">
              <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-accent/15 text-xs font-semibold text-accent">
                {s.order}
              </span>
              <span>
                {s.action} <span className="text-muted">· {s.when}</span>
              </span>
            </li>
          ))}
        </ol>
        <Premortem items={result.verdict?.premortem} />
        <WatchNote watch={result.watch} />
        <Link to={`/objetivos/${result.goal_id}`} className="inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent">
          Seguir este objetivo
          <Icon name="back" className="size-4 rotate-180" />
        </Link>
      </div>
    );
  }

  if (result?.kind === "cycle") {
    const v = result.verdict ?? {};
    const info = verdictInfo(v.decision);
    const hasAnswer = !!result.forecast;
    return (
      <div className="result-glow -mx-4 -mt-4 space-y-5 rounded-t-2xl px-4 pt-5 pb-1 sm:-mx-5 sm:-mt-5 sm:px-5">
        {hasAnswer && (
          <section aria-labelledby="respuesta" className="space-y-4">
            <h3 id="respuesta" className="text-xs font-semibold tracking-wide text-muted uppercase">
              Respuesta
            </h3>
            <ForecastAnswer forecast={result.forecast} />
            <VoicesNote voices={result.voices} />
          </section>
        )}
        <section aria-labelledby="que-hacer" className={cx("space-y-3", hasAnswer && "border-t border-line pt-4")}>
          <h3 id="que-hacer" className="text-xs font-semibold tracking-wide text-muted uppercase">
            Qué hacer
          </h3>
          <div className="flex flex-wrap items-center gap-2">
          <VerdictBadge decision={v.decision} />
          <span className="text-sm text-muted">confianza {confidenceWords(v.confidence)} ({pct(v.confidence)})</span>
        </div>
        <p className="text-xl leading-snug font-semibold">
          {result.recommendation?.action?.description ?? "El panel no llegó a una recomendación."}
        </p>
        {info.meaning && <p className="text-sm text-muted">{info.meaning}</p>}
        {typeof v.p_success === "number" && (
          <p className="text-sm">
            Probabilidad de que salga bien: <b>{pct(v.p_success)}</b>
          </p>
        )}
        {v.rationale && <p className="text-sm">{v.rationale}</p>}
        {v.review_triggers?.length > 0 && (
          <details className="rounded-xl bg-surface-2 p-3 text-sm">
            <summary className="cursor-pointer text-muted">Vuelve a pensarlo si… ({v.review_triggers.length})</summary>
            <ul className="mt-1 list-disc space-y-1 pl-5">
              {v.review_triggers.map((t: string) => (
                <li key={t}>{t}</li>
              ))}
            </ul>
          </details>
        )}
        </section>
        <BreakPoints analysis={result.analysis} />
        <RivalNote rival={result.rival} actions={result.case?.actions} />
        <Premortem items={v.premortem} />
        <WatchNote watch={result.watch} />
        {result.case && <EditCaseLink data={result.case} />}
      </div>
    );
  }

  return (
    <div className="result-glow -mx-4 -mt-4 space-y-4 rounded-t-2xl px-4 pt-5 pb-1 sm:-mx-5 sm:-mt-5 sm:px-5">
      <ForecastAnswer forecast={result?.forecast ?? {}} />
      <VoicesNote voices={result?.voices} />
      <WatchNote watch={result?.watch} />
      <p className="text-xs text-muted">
        Guardada en{" "}
        <Link to="/predicciones" className="text-accent underline">
          Predicciones
        </Link>
        : cuando sepas qué pasó, márcalo ahí y Oraqlo aprenderá.
      </p>
    </div>
  );
}

export const CASE_DRAFT_KEY = "oraqlo.case.draft"; // el mismo que usa el editor de casos

/** Lleva el caso de este análisis al editor para cambiar opciones o cifras y volver a simular. */
function EditCaseLink({ data }: { data: unknown }) {
  const navigate = useNavigate();
  return (
    <button
      type="button"
      className="inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent"
      onClick={() => {
        try {
          localStorage.setItem(CASE_DRAFT_KEY, JSON.stringify(data, null, 2));
        } catch {
          /* sin almacenamiento: el editor abre con la plantilla */
        }
        navigate("/caso");
      }}
    >
      Editar y volver a simular
      <Icon name="back" className="size-4 rotate-180" />
    </button>
  );
}

/** La respuesta a la pregunta: lo más probable, las probabilidades, cuándo se sabrá y en qué se basa. */
const ANSWER = "Respuesta: ";
const WHY = "En pocas palabras: ";

/** Separa la respuesta en palabras llanas y su porqué del resto de supuestos. */
export function splitAnswer(assumptions: string[]): { answer: string | null; why: string | null; rest: string[] } {
  const find = (prefix: string) => assumptions.find((a) => a.startsWith(prefix))?.slice(prefix.length).trim() || null;
  return {
    answer: find(ANSWER),
    why: find(WHY),
    rest: assumptions.filter((a) => !a.startsWith(ANSWER) && !a.startsWith(WHY)),
  };
}

function Label({ children }: { children: string }) {
  return <p className="mb-1 text-xs font-semibold tracking-wide text-muted uppercase">{children}</p>;
}

/** La respuesta a la pregunta: en palabras llanas si las hay, los escenarios, cuándo se sabrá y el porqué. */
export function ForecastAnswer({ forecast }: { forecast: any }) {
  const outcomes = forecast.outcomes ?? {};
  const top = topOutcome(outcomes);
  const interval: [number, number] | null = Array.isArray(forecast.interval) ? forecast.interval : null;
  const when = resolvesOn(forecast);
  const { answer, why, rest } = splitAnswer(forecast.assumptions ?? []);
  const assumptions = rankAssumptions(rest);
  // Con respuesta llana, los supuestos técnicos van plegados; sin ella, como antes.
  const shown = answer ? [] : assumptions.slice(0, 3);
  const folded = answer ? assumptions : assumptions.slice(3);
  return (
    <>
      {answer && <p className="text-xl leading-snug font-semibold">{answer}</p>}
      {!answer && top && (
        <div>
          <p className="text-sm text-muted">Lo más probable</p>
          <p className="mt-1 text-xl leading-snug font-semibold">{top[0]}</p>
          <div className="mt-2 flex flex-wrap items-baseline gap-3">
            <span className="display-number brand-text">{pct(top[1])}</span>
            <span className={cx("text-sm", top[1] >= 0.55 ? "text-fg" : "text-muted")}>{plainProbability(top[1])}</span>
          </div>
        </div>
      )}
      {!top && (forecast.point != null || interval) && (
        <div>
          <p className="text-sm text-muted">Estimación</p>
          {forecast.point != null && <span className="display-number brand-text">{num(forecast.point)}</span>}
          {interval && (
            <p className="mt-1 text-sm">
              Entre <b>{num(interval[0])}</b> y <b>{num(interval[1])}</b>
              <span className="text-muted"> con un {Math.round((forecast.interval_level ?? 0.9) * 100)}% de probabilidad</span>
            </p>
          )}
        </div>
      )}
      {top && (
        <div>
          {answer && <Label>Escenarios</Label>}
          <ProbBars outcomes={outcomes} />
        </div>
      )}
      {when && (
        <p className="flex items-center gap-1.5 text-sm text-muted">
          <Icon name="calendar" className="size-4" />
          Se sabrá hacia el {when}.
        </p>
      )}
      {forecast.post_hoc && (
        <p className="text-sm text-muted">
          El evento ya pudo haber terminado cuando se predijo: no cuenta en la calibración.
        </p>
      )}
      {why && (
        <div className="text-sm">
          <Label>Por qué</Label>
          <p>{why}</p>
        </div>
      )}
      {shown.length > 0 && (
        <div className="text-sm">
          <Label>En qué se basa</Label>
          <ul className="list-disc space-y-1 pl-5">
            {shown.map((a) => (
              <li key={a}>{a}</li>
            ))}
          </ul>
        </div>
      )}
      {folded.length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer text-muted">
            {answer ? `Ver en qué se basa (${folded.length})` : `Ver ${folded.length} supuesto(s) más`}
          </summary>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-muted">
            {folded.map((a) => (
              <li key={a}>{a}</li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}
