import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import type { Goal } from "../lib/api";
import { GoalsList, filterGoals, sortGoals } from "./Goals";

function goal(over: Partial<Goal>): Goal {
  return {
    id: "g",
    goal: "Objetivo",
    created_at: "2026-11-01",
    deadline: "2027-01-01",
    summary: "",
    steps: [],
    milestones: [],
    checkins: [],
    baseline_p: 0.2,
    initial_p: 0.3,
    current_p: 0.4,
    trajectory: [0.3, 0.4],
    days_left: 30,
    status: "activo",
    plan_version: 1,
    overdue: [],
    ...over,
  };
}

function renderList(goals: Goal[]) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(goals), { headers: { "Content-Type": "application/json" } })),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <GoalsList />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Objetivos", () => {
  it("sin objetivos, explica cómo crear uno", async () => {
    renderList([]);
    expect(await screen.findByText(/Aún no hay objetivos/)).toBeInTheDocument();
  });

  it("lista los objetivos", async () => {
    renderList([goal({ id: "a", goal: "Correr un maratón" }), goal({ id: "b", goal: "Aprender alemán" })]);
    expect(await screen.findByText("Correr un maratón")).toBeInTheDocument();
    expect(screen.getByText("Aprender alemán")).toBeInTheDocument();
  });

  it("filtra por estado y texto, y ordena por fecha, probabilidad o mejora", () => {
    const goals = [
      goal({ id: "a", goal: "Correr", deadline: "2027-03-01", current_p: 0.9, initial_p: 0.8 }),
      goal({ id: "b", goal: "Leer", deadline: "2027-01-01", current_p: 0.5, initial_p: 0.1, status: "logrado" }),
      goal({ id: "c", goal: "Ahorrar", deadline: "2027-02-01", current_p: 0.7, initial_p: 0.6, overdue: [0] }),
    ];
    expect(filterGoals(goals, "activo", "").map((g) => g.id)).toEqual(["a", "c"]);
    expect(filterGoals(goals, "vencidos", "").map((g) => g.id)).toEqual(["c"]);
    expect(filterGoals(goals, "todos", "lee").map((g) => g.id)).toEqual(["b"]);
    expect(sortGoals(goals, "fecha").map((g) => g.id)).toEqual(["b", "c", "a"]);
    expect(sortGoals(goals, "probabilidad").map((g) => g.id)).toEqual(["a", "c", "b"]);
    expect(sortGoals(goals, "mejora").map((g) => g.id)).toEqual(["b", "a", "c"]);
  });
});
