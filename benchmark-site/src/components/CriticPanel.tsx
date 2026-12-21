import { useState } from "react";
import { ChevronDown, ChevronRight, ShieldAlert, ShieldCheck, ShieldQuestion } from "lucide-react";
import type { CriticData, CriticRound } from "../types";
import { TrajectoryView } from "./TrajectoryView";

interface CriticPanelProps {
  critic: CriticData;
}

function statusBadgeClass(status: string | null | undefined): string {
  const s = (status || "").toLowerCase();
  if (s === "pass" || s === "verified" || s === "accepted_and_fixed") return "badge-pass";
  if (s === "fail" || s === "blocking" || s === "contradicted") return "badge-fail";
  if (s === "inconclusive" || s === "warning" || s === "unresolved") return "badge-warn";
  return "badge-neutral";
}

function RoundView({ round }: { round: CriticRound }) {
  const [showTraj, setShowTraj] = useState(false);
  const [showReqs, setShowReqs] = useState(false);

  const blocking = round.findings.filter((f) => f.severity === "blocking");
  const warnings = round.findings.filter((f) => f.severity !== "blocking");
  const cov = round.coverage_summary || {};

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {/* Verdict summary card */}
      <div className="card">
        <div className="card-header">
          <div className="card-title">
            {round.status === "pass" ? (
              <ShieldCheck size={15} style={{ color: "var(--green)" }} />
            ) : round.status === "fail" ? (
              <ShieldAlert size={15} style={{ color: "var(--red)" }} />
            ) : (
              <ShieldQuestion size={15} style={{ color: "var(--amber)" }} />
            )}
            <span>Round {round.round} Verdict</span>
            <span className={`badge ${statusBadgeClass(round.status)}`}>{round.status || "unknown"}</span>
            {round.verdict_source && <span className="badge badge-neutral">{round.verdict_source}</span>}
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <span className={`badge ${round.handoff_allowed ? "badge-info" : "badge-warn"}`}>
              {round.handoff_allowed ? "Handoff delivered" : `Handoff blocked (${round.handoff_blocked_reason || "gate"})`}
            </span>
            {round.candidate_scope_status && (
              <span className="badge badge-neutral">scope: {round.candidate_scope_status}</span>
            )}
          </div>
        </div>
        <div className="card-body">
          {round.verdict?.summary ? (
            <p style={{ margin: 0, fontSize: 13.5, lineHeight: 1.6, color: "var(--text)" }}>
              {round.verdict.summary}
            </p>
          ) : (
            <p style={{ margin: 0, fontSize: 13, color: "var(--text-muted)" }}>No summary recorded.</p>
          )}
          {round.verdict?.inconclusive_reason && (
            <div
              style={{
                marginTop: 10,
                padding: "8px 12px",
                borderRadius: 6,
                background: "var(--amber-bg)",
                border: "1px solid var(--amber-border)",
                color: "var(--amber)",
                fontSize: 12.5,
                lineHeight: 1.5,
                whiteSpace: "normal",
                wordBreak: "break-word",
              }}
            >
              <strong>Inconclusive reason:</strong> {round.verdict.inconclusive_reason}
            </div>
          )}

          <div
            style={{
              display: "flex",
              gap: 16,
              flexWrap: "wrap",
              marginTop: 12,
              paddingTop: 12,
              borderTop: "1px solid var(--border)",
              fontSize: 12,
              color: "var(--text-muted)",
            }}
            className="mono"
          >
            <span>Blocking: <strong style={{ color: "var(--text)" }}>{blocking.length}</strong></span>
            <span>Warnings: <strong style={{ color: "var(--text)" }}>{warnings.length}</strong></span>
            {round.omitted_blocking > 0 && (
              <span style={{ color: "var(--amber)" }}>Omitted blocking: {round.omitted_blocking}</span>
            )}
            {typeof cov.critical_verified_with_evidence === "number" && (
              <span>
                Critical verified: <strong style={{ color: "var(--text)" }}>{cov.critical_verified_with_evidence}</strong>
                /{String(cov.critical_total ?? "?")}
              </span>
            )}
            {typeof cov.contradicted_count === "number" && (
              <span>Contradicted: <strong style={{ color: "var(--text)" }}>{cov.contradicted_count}</strong></span>
            )}
            {round.provenance_status && <span>Provenance: {round.provenance_status}</span>}
          </div>
        </div>
      </div>

      {/* Findings */}
      <div className="card">
        <div className="card-header">
          <h3 className="card-title">Findings ({round.findings.length})</h3>
          <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
            {blocking.length} blocking · {warnings.length} warning
          </span>
        </div>
        <div className="card-body">
          {round.findings.length === 0 ? (
            <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
              No blocking or warning findings emitted in Round {round.round}.
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {round.findings.map((f, idx) => (
                <div
                  key={f.internal_finding_id || f.id || idx}
                  className={`finding-card ${f.severity === "blocking" ? "blocking" : "warning"}`}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <span className={`badge ${statusBadgeClass(f.severity)}`}>{f.severity}</span>
                      <span className="mono" style={{ fontWeight: 650, fontSize: 13 }}>{f.id}</span>
                      {f.internal_finding_id && (
                        <span className="mono" style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
                          ({f.internal_finding_id})
                        </span>
                      )}
                    </div>
                    <span className={`badge ${f.shown_to_parent ? "badge-info" : "badge-neutral"}`}>
                      {f.shown_to_parent ? "Shown to parent" : "Not shown to parent"}
                    </span>
                  </div>

                  {f.location && (
                    <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      <strong>Location:</strong> <span className="mono">{f.location}</span>
                    </div>
                  )}
                  {f.expected && (
                    <div style={{ fontSize: 12.5 }}>
                      <strong>Expected:</strong> {f.expected}
                    </div>
                  )}
                  {f.observed && (
                    <div style={{ fontSize: 12.5 }}>
                      <strong>Observed:</strong> {f.observed}
                    </div>
                  )}
                  {f.minimal_fix_direction && (
                    <div style={{ fontSize: 12.5, color: "var(--text-secondary)" }}>
                      <strong>Minimal fix direction:</strong> {f.minimal_fix_direction}
                    </div>
                  )}

                  {f.matched_evidences && f.matched_evidences.length > 0 && (
                    <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 4 }}>
                      {f.matched_evidences.map((ev, eIdx) => (
                        <div
                          key={`${ev.call_id || eIdx}`}
                          style={{
                            border: "1px solid var(--border)",
                            borderRadius: 6,
                            padding: "7px 10px",
                            background: "var(--bg-code)",
                            fontSize: 12,
                          }}
                        >
                          <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 4, flexWrap: "wrap" }}>
                            <span className="badge badge-neutral mono">{ev.alias || `Evidence #${eIdx + 1}`}</span>
                            {ev.exit_code != null && (
                              <span className={`badge ${ev.exit_code === 0 ? "badge-pass" : "badge-fail"}`}>
                                exit {ev.exit_code}
                              </span>
                            )}
                            {ev.evidence_kind && <span className="mono" style={{ color: "var(--text-muted)" }}>{ev.evidence_kind}</span>}
                          </div>
                          {ev.excerpt && (
                            <pre className="mono" style={{ margin: 0, whiteSpace: "pre-wrap", wordBreak: "break-word", fontSize: 11.5 }}>
                              {ev.excerpt}
                            </pre>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Requirement coverage (collapsible) */}
      {round.requirement_coverage && round.requirement_coverage.length > 0 && (
        <div className="card">
          <div className="card-header">
            <button
              type="button"
              className="btn btn-xs"
              style={{ border: "none", background: "transparent", padding: 0, fontWeight: 600, fontSize: 13 }}
              onClick={() => setShowReqs((v) => !v)}
            >
              {showReqs ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
              Requirement Coverage Matrix ({round.requirement_coverage.length})
            </button>
          </div>
          {showReqs && (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Importance</th>
                    <th>Mode</th>
                    <th>Status</th>
                    <th>Requirement</th>
                  </tr>
                </thead>
                <tbody>
                  {round.requirement_coverage.map((req, idx) => (
                    <tr key={`${req.requirement_id || idx}`}>
                      <td className="mono" style={{ fontWeight: 600 }}>{req.requirement_id || `R${idx + 1}`}</td>
                      <td><span className="badge badge-neutral">{req.importance || "—"}</span></td>
                      <td className="mono" style={{ fontSize: 11.5 }}>{req.evidence_mode || req.kind || "—"}</td>
                      <td>
                        <span className={`badge ${statusBadgeClass(req.status)}`}>
                          {req.status || "unknown"}
                        </span>
                      </td>
                      <td style={{ fontSize: 12.5 }}>
                        <div>{req.requirement}</div>
                        {req.reason && (
                          <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 2 }}>
                            {req.reason}
                          </div>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Independent Critic Trajectory */}
      {round.trajectory && (
        <div className="card">
          <div className="card-header">
            <button
              type="button"
              className="btn btn-xs"
              style={{ border: "none", background: "transparent", padding: 0, fontWeight: 600, fontSize: 13 }}
              onClick={() => setShowTraj((v) => !v)}
            >
              {showTraj ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
              Independent Critic R{round.round} Execution Trajectory ({round.trajectory.total_steps}{" "}
              {round.trajectory.total_steps === 1 ? "step" : "steps"})
            </button>
            <button type="button" className="btn btn-xs" onClick={() => setShowTraj((v) => !v)}>
              {showTraj ? "Hide trajectory" : "Inspect full Critic steps"}
            </button>
          </div>
          {showTraj && (
            <div className="card-body">
              <TrajectoryView
                trajectory={round.trajectory}
                agentLabel={`Critic R${round.round}`}
                idPrefix={`critic-r${round.round}-`}
              />
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function CriticPanel({ critic }: CriticPanelProps) {
  const [selectedRound, setSelectedRound] = useState<number>(critic.rounds[0]?.round ?? 1);
  const activeRound = critic.rounds.find((r) => r.round === selectedRound) || critic.rounds[0];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {/* Round selector & protocol summary */}
      <div className="toolbar" style={{ marginBottom: 0 }}>
        <div className="segmented">
          {critic.rounds.map((r) => (
            <button
              key={r.round}
              type="button"
              className={selectedRound === r.round ? "active" : ""}
              onClick={() => setSelectedRound(r.round)}
            >
              Round {r.round} · {r.status || "?"} ({r.findings.length})
            </button>
          ))}
        </div>

        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          {critic.protocol_version && (
            <span className="badge badge-neutral mono">{critic.protocol_version}</span>
          )}
          {critic.reconciliation_ok !== null && (
            <span className={`badge ${critic.reconciliation_ok ? "badge-pass" : "badge-warn"}`}>
              Usage reconciled: {critic.reconciliation_ok ? "OK" : "Mismatch"}
            </span>
          )}
          {critic.wall_seconds_reconciliation_ok !== null && (
            <span className={`badge ${critic.wall_seconds_reconciliation_ok ? "badge-pass" : "badge-warn"}`}>
              Wall-time reconciled: {critic.wall_seconds_reconciliation_ok ? "OK" : "Mismatch"}
            </span>
          )}
        </div>
      </div>

      {activeRound && <RoundView round={activeRound} />}

      {/* Parent Agent Dispositions */}
      {critic.parent_dispositions && critic.parent_dispositions.length > 0 && (
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">
              Parent Agent Dispositions ({critic.parent_dispositions.length})
            </h3>
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
              How the primary agent responded to each Critic finding
            </span>
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Round</th>
                  <th>Finding</th>
                  <th>Severity</th>
                  <th>Decision</th>
                  <th>Verification</th>
                  <th>Evidence Summary</th>
                </tr>
              </thead>
              <tbody>
                {critic.parent_dispositions.map((d, idx) => (
                  <tr key={`${d.internal_finding_id || idx}`}>
                    <td className="mono">R{d.round}</td>
                    <td className="mono" style={{ fontWeight: 600 }}>
                      {d.reviewer_finding_id || d.internal_finding_id || "—"}
                    </td>
                    <td>
                      <span className={`badge ${statusBadgeClass(d.severity)}`}>{d.severity || "—"}</span>
                    </td>
                    <td>
                      <span className={`badge ${statusBadgeClass(d.decision)}`}>{d.decision || "—"}</span>
                    </td>
                    <td>
                      <span className={`badge ${statusBadgeClass(d.verification_status)}`}>
                        {d.verification_status || "—"}
                      </span>
                    </td>
                    <td style={{ fontSize: 12.5, maxWidth: 420 }}>
                      <div>{d.evidence_summary || "—"}</div>
                      {d.limitation && (
                        <div style={{ fontSize: 11.5, color: "var(--amber)", marginTop: 2 }}>
                          Limitation: {d.limitation}
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
