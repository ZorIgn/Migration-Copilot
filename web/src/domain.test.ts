import { describe, expect, it } from "vitest";
import { canApprove, gateLabel, sourceLabel } from "./domain";

describe("review workbench domain helpers", () => {
  it("describes compound and constant transforms without guessing", () => {
    expect(sourceLabel({ transform: { kind: "concat", sources: ["first", "last"] } })).toBe(
      "first + last",
    );
    expect(sourceLabel({ transform: { kind: "constant" } })).toBe("constant");
  });

  it("reports gate findings as holds rather than calling everything blocked", () => {
    expect(gateLabel(false, 3)).toBe("HOLD · 3");
    expect(gateLabel(true, 0)).toBe("READY");
  });

  it("requires a reviewer and an unapproved decision", () => {
    expect(canApprove("proposed", "reviewer@example.test")).toBe(true);
    expect(canApprove("proposed", "  ")).toBe(false);
    expect(canApprove("approved", "reviewer@example.test")).toBe(false);
  });
});
