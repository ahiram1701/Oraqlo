import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type OptionsView } from "../lib/api";
import { LOCAL_ONLY_NOTE } from "../lib/setup";
import { Badge, Button, ErrorNote, cx, inputClass } from "./ui";

export const FRED_KEY_URL = "https://fred.stlouisfed.org/docs/api/api_key.html";
const ENV = "FRED_API_KEY";

/** La clave de FRED: con ella, las series económicas de EE. UU. y del mundo. */
export function FredKey({ options, local }: { options: OptionsView; local: boolean }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState("");
  const refresh = () => qc.invalidateQueries({ queryKey: ["options"] });
  const save = useMutation({
    mutationFn: (key: string) => api.put(`/keys/${ENV}`, { value: key }),
    onSuccess: () => {
      refresh();
      setEditing(false);
      setValue("");
    },
  });
  const remove = useMutation({ mutationFn: () => api.del(`/keys/${ENV}`), onSuccess: refresh });

  return (
    <div className="rounded-xl bg-surface-2 p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">Clave de FRED</span>
        <span className="ml-auto">
          {options.fred ? <Badge tone="good">clave {options.fred_hint}</Badge> : <Badge>sin clave</Badge>}
        </span>
      </div>
      <p className="mt-0.5 text-xs text-muted">
        Opcional y gratis: paro, inflación, tipos, PIB… Sin ella solo se usa el Banco Mundial (datos anuales).
      </p>
      {editing ? (
        <form
          className="mt-2 flex flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (value.trim()) save.mutate(value.trim());
          }}
        >
          <input
            className={cx(inputClass, "min-w-0 flex-1")}
            type="password"
            autoComplete="off"
            placeholder="Pega aquí tu clave"
            aria-label="Clave de FRED"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            autoFocus
          />
          <Button type="submit" disabled={!value.trim() || save.isPending}>
            Guardar
          </Button>
          <Button type="button" variant="ghost" onClick={() => setEditing(false)}>
            Cancelar
          </Button>
          <a className="w-full text-xs text-accent underline" href={FRED_KEY_URL} target="_blank" rel="noreferrer">
            ¿No tienes clave? Consíguela aquí
          </a>
        </form>
      ) : (
        <div className="mt-2 flex flex-wrap gap-2">
          <Button
            variant="secondary"
            disabled={!local}
            title={local ? undefined : LOCAL_ONLY_NOTE}
            onClick={() => setEditing(true)}
          >
            {options.fred ? "Cambiar clave" : "Añadir clave"}
          </Button>
          {options.fred && local && (
            <Button variant="ghost" className="hover:text-bad" onClick={() => remove.mutate()}>
              Quitar
            </Button>
          )}
        </div>
      )}
      <ErrorNote error={save.error ?? remove.error} />
    </div>
  );
}
