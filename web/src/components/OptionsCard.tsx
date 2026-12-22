import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type OptionsView } from "../lib/api";
import { LOCAL_ONLY_NOTE, useSetup } from "../lib/setup";
import { FredKey } from "./FredKey";
import { MetaculusToken } from "./MetaculusToken";
import { Card, ErrorNote, Notice, SectionTitle, Skeleton, Toggle, inputClass } from "./ui";

function NumberField({
  value,
  label,
  min,
  max,
  suffix,
  disabled,
  onSave,
}: {
  value: number;
  label: string;
  min: number;
  max: number;
  suffix: string;
  disabled: boolean;
  onSave: (value: number) => void;
}) {
  return (
    <label className="flex flex-wrap items-center gap-2 text-sm">
      <span className="min-w-40">{label}</span>
      <input
        type="number"
        min={min}
        max={max}
        disabled={disabled}
        defaultValue={value}
        className={`${inputClass} w-24`}
        onBlur={(e) => {
          const next = Number(e.target.value);
          if (Number.isFinite(next) && next >= min && next <= max && next !== value) onSave(next);
        }}
      />
      <span className="text-muted">{suffix}</span>
    </label>
  );
}

/** Cómo predice Oraqlo (voces extra del comité) y qué vigila por su cuenta. */
export default function OptionsCard() {
  const qc = useQueryClient();
  const setup = useSetup();
  const local = !!setup.data?.local;
  const view = useQuery({
    queryKey: ["options"],
    queryFn: () => api.get<OptionsView>("/options"),
  });
  const save = useMutation({
    mutationFn: (changes: Partial<OptionsView>) => api.put<OptionsView>("/options", changes),
    onSuccess: (data) => qc.setQueryData(["options"], data),
  });
  const o = view.data;

  return (
    <Card id="prediccion">
      <SectionTitle>Predicción y vigilancia</SectionTitle>
      {view.isLoading || !o ? (
        view.error ? (
          <ErrorNote error={view.error} onRetry={() => view.refetch()} />
        ) : (
          <Skeleton className="h-24" />
        )
      ) : (
        <div className="space-y-4">
          {!local && <Notice tone="info">{LOCAL_ONLY_NOTE}</Notice>}
          <div className="space-y-2">
            <Toggle
              checked={o.markets}
              onChange={(v) => local && save.mutate({ markets: v })}
              label="Usar mercados de predicción como una voz más"
            />
            <p className="text-xs text-muted">
              Si en {o.metaculus ? "Polymarket, Manifold o Metaculus" : "Polymarket o Manifold"} se apuesta sobre exactamente lo mismo, su precio se mezcla
              con los modelos según lo que haya acertado. Solo lectura: no se apuesta nada.
            </p>
            {o.markets && <MetaculusToken options={o} local={local} />}
            <Toggle
              checked={o.decompose}
              onChange={(v) => local && save.mutate({ decompose: v })}
              label="Estimar por partes las preguntas compuestas"
            />
            <Toggle
              checked={o.reference}
              onChange={(v) => local && save.mutate({ reference: v })}
              label="Recordar preguntas parecidas ya resueltas"
            />
            <Toggle
              checked={!!o.supervisor}
              onChange={(v) => local && save.mutate({ supervisor: v })}
              label="Revisar los desacuerdos del comité con búsquedas dirigidas"
            />
            <p className="text-xs text-muted">
              Cuando los modelos discrepan mucho, un supervisor busca qué dato los separa y da su estimación. Cuesta más
              llamadas; mira en Calibración, en «Experimentos en marcha», si de verdad acierta más.
            </p>
            <Toggle
              checked={!!o.series}
              onChange={(v) => local && save.mutate({ series: v })}
              label="Usar series oficiales (paro, inflación, PIB…) como dato y como voz"
            />
            <p className="text-xs text-muted">
              Si la pregunta se resuelve con la cifra de una serie de FRED o del Banco Mundial, Oraqlo la descarga, proyecta su
              tendencia hasta la fecha y la suma al comité.
            </p>
            {o.series && <FredKey options={o} local={local} />}
          </div>
          <div className="space-y-2 border-t border-line pt-4">
            <Toggle
              checked={o.watch}
              onChange={(v) => local && save.mutate({ watch: v })}
              label="Vigilar lo nuevo: revisar las noticias y avisar si algo cambia"
            />
            {!o.web_search && (
              <Notice tone="warn">Vigilar necesita la búsqueda web (la clave de ollama.com en «Búsqueda web»).</Notice>
            )}
            <NumberField
              value={o.watch_interval_hours}
              label="Revisar cada"
              min={1}
              max={720}
              suffix="horas"
              disabled={!local || save.isPending}
              onSave={(v) => save.mutate({ watch_interval_hours: v })}
            />
            <NumberField
              value={o.watch_daily_budget}
              label="Como mucho"
              min={0}
              max={100}
              suffix="revisiones al día"
              disabled={!local || save.isPending}
              onSave={(v) => save.mutate({ watch_daily_budget: v })}
            />
            <NumberField
              value={o.watch_min_gap_hours ?? 6}
              label="Entre dos actualizaciones de la misma pregunta, al menos"
              min={0}
              max={168}
              suffix="horas"
              disabled={!local || save.isPending}
              onSave={(v) => save.mutate({ watch_min_gap_hours: v })}
            />
            <NumberField
              value={o.watch_alert_points}
              label="Avisar si se mueve"
              min={1}
              max={100}
              suffix="puntos o más"
              disabled={!local || save.isPending}
              onSave={(v) => save.mutate({ watch_alert_points: v })}
            />
          </div>
          <div className="space-y-2 border-t border-line pt-4">
            <Toggle
              checked={o.propose_results}
              onChange={(v) => local && save.mutate({ propose_results: v })}
              label="Buscar cómo acabaron las predicciones vencidas y proponérmelo"
            />
            <p className="text-xs text-muted">
              Siempre decides tú. Los objetivos no se buscan, y las preguntas que el modelo reconoce como privadas tampoco.
            </p>
          </div>
          <ErrorNote error={save.error} />
        </div>
      )}
    </Card>
  );
}
