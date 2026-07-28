import { useCallback, useEffect, useMemo, useState } from "react";
import { canApprove, gateLabel, sourceLabel } from "./domain";

type PlanSummary = {
  id: string;
  name: string;
  fingerprint: string;
  coverage: string;
  gate_allowed: boolean;
  mapping_count: number;
  blocked_count: number;
};

type Approval = {
  status: "proposed" | "approved" | "rejected" | "stale";
  reviewer?: string | null;
};

type Mapping = {
  id: string;
  target: string;
  target_type?: string | null;
  transform: { kind: string; source?: string; sources?: string[]; [key: string]: unknown };
  null_policy: string;
  error_policy: string;
  risk: "LOW" | "MEDIUM" | "HIGH" | "BLOCKED";
  evidence: string[];
  issue_codes: string[];
  approval: Approval;
};

type EntityMap = {
  id: string;
  source_table: string;
  target_table: string;
  row_identity: string[];
  target_identity: string[];
  mappings: Mapping[];
  validations: Array<{ id: string; kind: string; target: string }>;
};

type PlanDetail = {
  plan: {
    metadata: { id: string; name: string; compiler_version: string };
    coverage: string;
    target_postgres_major: number;
    source_fingerprint: string;
    target_fingerprint: string;
    entity_maps: EntityMap[];
    risks: Array<{ code: string; level: string; message: string }>;
  };
  fingerprint: string;
  gate: { allowed: boolean; errors: string[]; warnings: string[] };
};

function sessionToken(): string {
  const hash = new URLSearchParams(window.location.hash.replace(/^#/, ""));
  const incoming = hash.get("token");
  if (incoming) {
    sessionStorage.setItem("semigrate-token", incoming);
    history.replaceState(null, "", window.location.pathname);
  }
  return incoming ?? sessionStorage.getItem("semigrate-token") ?? "";
}

const token = sessionToken();

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(body.detail ?? "Request failed");
  }
  return response.json() as Promise<T>;
}

function RiskMark({ risk }: { risk: Mapping["risk"] }) {
  return <span className={`risk-mark risk-${risk.toLowerCase()}`}>{risk}</span>;
}

export default function App() {
  const [plans, setPlans] = useState<PlanSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [detail, setDetail] = useState<PlanDetail | null>(null);
  const [selectedMapping, setSelectedMapping] = useState<string | null>(null);
  const [reviewer, setReviewer] = useState("local-reviewer");
  const [transformDraft, setTransformDraft] = useState("");
  const [compiledFiles, setCompiledFiles] = useState<string[]>([]);
  const [status, setStatus] = useState("Connecting to local review service…");
  const [error, setError] = useState<string | null>(null);

  const loadPlans = useCallback(async () => {
    try {
      const data = await api<PlanSummary[]>("/api/plans");
      setPlans(data);
      setStatus(data.length ? `${data.length} plan${data.length === 1 ? "" : "s"} loaded` : "No plans");
      if (!activeId && data[0]) setActiveId(data[0].id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
      setStatus("Connection failed");
    }
  }, [activeId]);

  const loadDetail = useCallback(async (planId: string) => {
    try {
      const data = await api<PlanDetail>(`/api/plans/${planId}`);
      setDetail(data);
      const first = data.plan.entity_maps[0]?.mappings[0]?.id ?? null;
      setSelectedMapping((current) =>
        data.plan.entity_maps.some((entity) =>
          entity.mappings.some((mapping) => mapping.id === current),
        )
          ? current
          : first,
      );
      setError(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  }, []);

  useEffect(() => {
    void loadPlans();
  }, [loadPlans]);

  useEffect(() => {
    if (activeId) void loadDetail(activeId);
  }, [activeId, loadDetail]);

  const mappings = useMemo(
    () => detail?.plan.entity_maps.flatMap((entity) => entity.mappings) ?? [],
    [detail],
  );
  const current = mappings.find((mapping) => mapping.id === selectedMapping) ?? null;
  const currentEntity =
    detail?.plan.entity_maps.find((entity) =>
      entity.mappings.some((mapping) => mapping.id === selectedMapping),
    ) ?? null;

  useEffect(() => {
    setTransformDraft(current ? JSON.stringify(current.transform, null, 2) : "");
  }, [current]);

  async function saveCurrent() {
    if (!activeId || !current) return;
    setStatus(`Saving ${current.id}…`);
    try {
      const transform = JSON.parse(transformDraft) as Mapping["transform"];
      await api(`/api/plans/${activeId}/mappings/${current.id}`, {
        method: "PATCH",
        body: JSON.stringify({ mapping: { ...current, transform } }),
      });
      await loadDetail(activeId);
      await loadPlans();
      setStatus(`${current.id} saved; approval reset`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
      setStatus("Mapping update failed");
    }
  }

  async function compileCurrent() {
    if (!activeId || !detail?.gate.allowed) return;
    setStatus(`Compiling ${activeId}…`);
    try {
      const result = await api<{ files: string[] }>(`/api/plans/${activeId}/compile`, {
        method: "POST",
      });
      setCompiledFiles(result.files);
      setError(null);
      setStatus(`${result.files.length} deterministic artifacts compiled`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
      setStatus("Compilation failed");
    }
  }

  async function approveCurrent() {
    if (!activeId || !current) return;
    setStatus(`Binding approval for ${current.id}…`);
    try {
      await api(`/api/plans/${activeId}/approve`, {
        method: "POST",
        body: JSON.stringify({
          mapping_id: current.id,
          reviewer,
          acknowledge_issue_codes: current.issue_codes,
        }),
      });
      await loadDetail(activeId);
      await loadPlans();
      setStatus(`${current.id} approved`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
      setStatus("Approval failed");
    }
  }

  return (
    <main className="shell">
      <header className="masthead">
        <div className="brand-lockup">
          <span className="brand-index">SM / 01</span>
          <h1>Semantic Migration<br />Workbench</h1>
        </div>
        <div className="masthead-meta">
          <span className={`connection-dot ${error ? "is-error" : ""}`} />
          <span>{status}</span>
          <span className="rule" />
          <span>LOCAL · READ-ONLY SOURCE</span>
        </div>
      </header>

      {error && (
        <section className="error-strip" role="alert">
          <strong>Review service unavailable.</strong>
          <span>{error}</span>
          {!token && <span>Launch with `semigrate review` and use its tokenized URL.</span>}
        </section>
      )}

      <section className="workbench">
        <aside className="plan-rail" aria-label="Migration plans">
          <p className="eyebrow">Migration register</p>
          <div className="plan-list">
            {plans.map((plan, index) => (
              <button
                key={plan.id}
                className={`plan-item ${activeId === plan.id ? "is-active" : ""}`}
                onClick={() => setActiveId(plan.id)}
              >
                <span className="plan-number">{String(index + 1).padStart(2, "0")}</span>
                <span>
                  <strong>{plan.name}</strong>
                  <small>{plan.mapping_count} mappings · {plan.coverage}</small>
                </span>
                <span className={plan.gate_allowed ? "gate-pass" : "gate-stop"}>
                  {gateLabel(plan.gate_allowed, plan.blocked_count)}
                </span>
              </button>
            ))}
          </div>
          {plans.length === 0 && !error && (
            <div className="empty-state">
              <span>∅</span>
              <p>No reviewable plan yet.</p>
              <code>semigrate plan …</code>
            </div>
          )}
          {detail && (
            <dl className="plan-facts">
              <div><dt>Target</dt><dd>PostgreSQL {detail.plan.target_postgres_major}</dd></div>
              <div><dt>Coverage</dt><dd>{detail.plan.coverage}</dd></div>
              <div><dt>Compiler</dt><dd>{detail.plan.metadata.compiler_version}</dd></div>
              <div><dt>Plan hash</dt><dd title={detail.fingerprint}>{detail.fingerprint.slice(0, 12)}</dd></div>
            </dl>
          )}
        </aside>

        <section className="mapping-stage" aria-label="Mapping review">
          <div className="stage-heading">
            <div>
              <p className="eyebrow">Mapping ledger</p>
              <h2>{detail?.plan.metadata.name ?? "Choose a plan"}</h2>
            </div>
            {detail && (
              <div className="release-actions">
                <div className={`gate-seal ${detail.gate.allowed ? "is-pass" : "is-stop"}`}>
                  <span>{detail.gate.allowed ? "ALLOW" : "HOLD"}</span>
                  <small>{detail.gate.errors.length} gate findings</small>
                </div>
                <button
                  className="compile-button"
                  disabled={!detail.gate.allowed}
                  onClick={() => void compileCurrent()}
                >
                  Compile reviewed plan
                </button>
              </div>
            )}
          </div>

          {detail && detail.gate.errors.length > 0 && (
            <section className="gate-findings" aria-label="Release gate findings">
              <p className="eyebrow">Release gate findings</p>
              <ol>
                {detail.gate.errors.map((finding) => <li key={finding}>{finding}</li>)}
              </ol>
            </section>
          )}
          {compiledFiles.length > 0 && (
            <section className="compiled-result" aria-live="polite">
              <strong>Compiled locally.</strong>
              <span>{compiledFiles.length} files are ready under .semigrate/artifacts.</span>
            </section>
          )}

          {detail?.plan.entity_maps.map((entity) => (
            <section className="entity-section" key={entity.id}>
              <header className="entity-route">
                <span>{entity.source_table}</span>
                <span className="route-line" aria-hidden="true">→</span>
                <span>{entity.target_table}</span>
                <small>
                  source key: {entity.row_identity.join(", ") || "BLOCKED"}
                  {" · "}target key: {entity.target_identity.join(", ") || "none"}
                </small>
              </header>
              <div className="mapping-table" role="table" aria-label={entity.id}>
                <div className="mapping-row table-header" role="row">
                  <span>Source</span><span>Transform</span><span>Target</span><span>State</span>
                </div>
                {entity.mappings.map((mapping) => (
                  <button
                    className={`mapping-row ${selectedMapping === mapping.id ? "is-selected" : ""}`}
                    key={mapping.id}
                    onClick={() => setSelectedMapping(mapping.id)}
                    role="row"
                  >
                    <span className="source-field">{sourceLabel(mapping)}</span>
                    <span className="transform-name">{mapping.transform.kind}</span>
                    <span className="target-field">{mapping.target}</span>
                    <span className={`approval-state state-${mapping.approval.status}`}>
                      {mapping.approval.status}
                    </span>
                  </button>
                ))}
              </div>
            </section>
          ))}
        </section>

        <aside className="evidence-drawer" aria-label="Evidence and risk">
          <p className="eyebrow">Decision record</p>
          {current ? (
            <>
              <div className="decision-title">
                <RiskMark risk={current.risk} />
                <h3>{current.target}</h3>
                <code>{current.id}</code>
              </div>
              <section className="drawer-section">
                <h4>Proposed operation</h4>
                <textarea
                  className="transform-editor"
                  aria-label="Transform JSON"
                  spellCheck={false}
                  value={transformDraft}
                  onChange={(event) => setTransformDraft(event.target.value)}
                />
                <button className="save-button" onClick={() => void saveCurrent()}>
                  Save proposal · reset approval
                </button>
              </section>
              <section className="drawer-section">
                <h4>Machine evidence</h4>
                <ol className="evidence-list">
                  {current.evidence.map((item) => <li key={item}>{item}</li>)}
                </ol>
              </section>
              <section className="drawer-section">
                <h4>Validation coverage</h4>
                <ul className="validation-list">
                  {currentEntity?.validations.map((validation) => (
                    <li key={validation.id}>
                      <span>✓</span>
                      <span>{validation.kind}<small>{validation.id}</small></span>
                    </li>
                  ))}
                </ul>
              </section>
              <section className="approval-panel">
                <label>
                  Reviewer identity
                  <input value={reviewer} onChange={(event) => setReviewer(event.target.value)} />
                </label>
                {current.issue_codes.length > 0 && (
                  <p className="acknowledgement">
                    Approval acknowledges {current.issue_codes.join(", ")}
                  </p>
                )}
                <button
                  className="approve-button"
                  onClick={() => void approveCurrent()}
                  disabled={!canApprove(current.approval.status, reviewer)}
                >
                  {current.approval.status === "approved" ? "Hash-bound approval recorded" : "Approve exact proposal"}
                </button>
                <p className="approval-note">
                  Any mapping, schema, validation, or compiler change makes this decision stale.
                </p>
              </section>
            </>
          ) : (
            <div className="empty-state compact">
              <span>↳</span><p>Select a mapping to inspect its evidence.</p>
            </div>
          )}
        </aside>
      </section>
    </main>
  );
}

