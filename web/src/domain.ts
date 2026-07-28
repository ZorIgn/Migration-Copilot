export type MappingLike = {
  transform: {
    kind: string;
    source?: string;
    sources?: string[];
  };
};

export function sourceLabel(mapping: MappingLike): string {
  if (mapping.transform.source) return mapping.transform.source;
  if (mapping.transform.sources) return mapping.transform.sources.join(" + ");
  return mapping.transform.kind === "constant" ? "constant" : "expression";
}

export function gateLabel(allowed: boolean, findingCount: number): string {
  return allowed ? "READY" : `HOLD · ${findingCount}`;
}

export function canApprove(status: string, reviewer: string): boolean {
  return status !== "approved" && reviewer.trim().length > 0;
}
