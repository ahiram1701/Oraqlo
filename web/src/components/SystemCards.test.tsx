import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import { ImportCard } from "./SystemCards";

const posted: unknown[] = [];

function renderCard(local: boolean) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (String(url).endsWith("/api/import-legacy")) {
        posted.push(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify({ open_forecasts: 2, resolved_forecasts: 5, goals: 1, settings: 0 }), {
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ local, ready: true }), { headers: { "Content-Type": "application/json" } });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <ImportCard />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  posted.length = 0;
});
afterEach(() => vi.unstubAllGlobals());

describe("Copia de seguridad", () => {
  it("ofrece descargar la copia y restaurarla subiendo el archivo", async () => {
    renderCard(true);
    const link = screen.getByRole("link", { name: "Descargar copia de seguridad" });
    expect(link).toHaveAttribute("href", "/api/backup.json");
    expect(link).toHaveAttribute("download");

    const button = await screen.findByRole("button", { name: "Elegir archivos…" });
    await waitFor(() => expect(button).toBeEnabled());
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(['{"format":"oraqlo-backup"}'], "oraqlo_backup-2026-12-09.json", { type: "application/json" });
    fireEvent.change(input, { target: { files: [file] } });
    expect(await screen.findByText(/Importadas 2 predicciones abiertas, 5 resueltas y 1 objetivos/)).toBeInTheDocument();
    expect(posted).toEqual([{ files: { "oraqlo_backup-2026-12-09.json": '{"format":"oraqlo-backup"}' } }]);
  });

  it("desde otro dispositivo no deja restaurar", async () => {
    renderCard(false);
    const button = await screen.findByRole("button", { name: "Elegir archivos…" });
    await waitFor(() => expect(button).toHaveAttribute("title"));
    expect(button).toBeDisabled();
  });
});
