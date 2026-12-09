import { expectedPhases, prettyTurn } from "./JobView";

describe("Progreso de un trabajo", () => {
  it("con investigación, «Investigando» va primero solo donde Oraqlo investiga", () => {
    expect(expectedPhases("forecast")).toEqual(["prever"]);
    expect(expectedPhases("forecast", true)).toEqual(["investigar", "prever"]);
    expect(expectedPhases("goal", true)[0]).toBe("investigar");
    expect(expectedPhases("case", true)[0]).toBe("observar"); // un caso trae ya sus datos
    expect(expectedPhases("desconocido", true)).toEqual([]);
  });

  it("los turnos JSON del debate se leen como texto", () => {
    expect(prettyTurn("red_team", JSON.stringify({ objections: ["Muy caro", "Poco tiempo"] }))).toBe(
      "- Muy caro\n- Poco tiempo",
    );
    const oracle = prettyTurn("oraculo", JSON.stringify({ p_exito: 0.62, p_objeciones: { "Muy caro": 0.3 } }));
    expect(oracle.split("\n")[0]).toMatch(/^\*\*Probabilidad de éxito: 62\s?%\*\*$/);
    expect(oracle).toContain("- Muy caro: 30");
    expect(prettyTurn("estratega", "Plan en texto libre")).toBe("Plan en texto libre");
    expect(prettyTurn("juez", "no es json")).toBe("no es json");
  });
});
