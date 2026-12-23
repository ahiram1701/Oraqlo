import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import { fmtAgo } from "../lib/api";
import { UpdatesCard } from "./SystemCards";
import { FeedbackProvider } from "./ui";

function renderCard(last_result: object) {
  const update = { available: null, mode: "auto", managed: true, last_check: null, last_result };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const body = String(url).endsWith("/health") ? { status: "ok", version: "0.25.2", active_jobs: 0, update } : {};
      return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <FeedbackProvider>
          <UpdatesCard />
        </FeedbackProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("Último intento de actualización", () => {
  it("un fallo dice hace cuánto fue", async () => {
    const at = new Date(Date.now() - 3 * 3_600_000).toISOString();
    renderCard({ status: "error", detail: "Sin conexión con GitHub", at });
    expect(await screen.findByText("Último intento fallido hace 3 horas: Sin conexión con GitHub")).toBeInTheDocument();
  });

  it("los guardados por versiones anteriores, sin fecha, se siguen mostrando", async () => {
    renderCard({ status: "error", detail: "Sin conexión con GitHub" });
    expect(await screen.findByText("Último intento fallido: Sin conexión con GitHub")).toBeInTheDocument();
  });

  it("si la última salió bien no hay aviso", async () => {
    renderCard({ status: "up-to-date", detail: "Al día", at: new Date().toISOString() });
    await screen.findByText("0.25.2");
    expect(screen.queryByText(/Último intento fallido/)).toBeNull();
  });

  it("fmtAgo elige la unidad", () => {
    const now = Date.parse("2026-12-22T21:00:00Z");
    expect(fmtAgo("2026-12-22T20:59:50Z", now)).toBe("hace un momento");
    expect(fmtAgo("2026-12-22T20:45:00Z", now)).toBe("hace 15 minutos");
    expect(fmtAgo("2026-12-12T21:00:00Z", now)).toBe("hace 10 días");
  });
});
