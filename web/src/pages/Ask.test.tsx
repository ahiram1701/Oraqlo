import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import { FeedbackProvider } from "../components/ui";
import Ask from "./Ask";

class SilentSource {
  static CLOSED = 2;
  readyState = 0;
  onerror: (() => void) | null = null;
  constructor(public url: string) {}
  addEventListener() {}
  close() {
    this.readyState = SilentSource.CLOSED;
  }
}

const calls: { url: string; method: string; body: unknown }[] = [];

function renderAsk() {
  vi.stubGlobal("EventSource", SilentSource);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      calls.push({ url: String(url), method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const body = String(url).endsWith("/api/ask")
        ? { job_id: "j1" }
        : String(url).includes("/api/jobs/j1")
          ? { id: "j1", status: "queued", kind: "forecast" }
          : String(url).includes("/api/runs")
            ? []
            : {};
      return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <FeedbackProvider>
        <MemoryRouter>
          <Ask />
        </MemoryRouter>
      </FeedbackProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  calls.length = 0;
  localStorage.clear();
});
afterEach(() => vi.unstubAllGlobals());

describe("Preguntar", () => {
  it("no deja preguntar con menos de 3 letras", () => {
    renderAsk();
    const send = screen.getByRole("button", { name: "Preguntar a Oraqlo" });
    expect(send).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Tu pregunta"), { target: { value: "¿y?" } });
    expect(send).toBeEnabled();
  });

  it("envía la pregunta con el modo y el plazo elegidos", async () => {
    renderAsk();
    fireEvent.change(screen.getByLabelText("Tu pregunta"), { target: { value: "  ¿Lloverá mañana en Madrid?  " } });
    fireEvent.click(screen.getByRole("button", { name: "Preguntar a Oraqlo" }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/api/ask"))).toBe(true));
    const sent = calls.find((c) => c.url.endsWith("/api/ask"));
    expect(sent).toBeDefined();
    const { method, body } = sent!;
    expect(method).toBe("POST");
    expect(body).toMatchObject({ question: "¿Lloverá mañana en Madrid?", mode: "forecast", research: true });
    expect((body as { horizon_days: number }).horizon_days).toBeGreaterThan(0);
    // Mientras trabaja, la pregunta queda a la vista y no se puede lanzar otra.
    expect(await screen.findByText("«¿Lloverá mañana en Madrid?»")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Trabajando…" })).toBeDisabled();
  });

  it("el modo se elige con las flechas, como un grupo de radio", () => {
    renderAsk();
    const group = screen.getByRole("radiogroup", { name: "Qué quieres" });
    const radios = screen.getAllByRole("radio");
    expect(radios[0]).toHaveAttribute("aria-checked", "true");
    fireEvent.keyDown(group, { key: "ArrowRight" });
    expect(radios[1]).toHaveAttribute("aria-checked", "true");
    expect(radios[1]).toHaveFocus();
    fireEvent.keyDown(group, { key: "ArrowLeft" });
    fireEvent.keyDown(group, { key: "ArrowLeft" });
    expect(radios[radios.length - 1]).toHaveAttribute("aria-checked", "true");
  });
});
