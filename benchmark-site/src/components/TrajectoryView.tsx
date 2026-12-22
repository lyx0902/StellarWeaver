import { useMemo, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Info,
  Terminal,
  Wrench,
} from "lucide-react";
import type { ToolCallItem, TrajectoryData, TrajectoryStep } from "../types";
import { copyToClipboard, formatBytes, formatDurationMs, formatTokens } from "../format";

interface TrajectoryViewProps {
  trajectory: TrajectoryData;
  agentLabel: string;
  idPrefix?: string;
}

const PREVIEW_LINES = 24;

function CopyBtn({ text, label = "Copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="btn btn-xs"
      onClick={async () => {
        const ok = await copyToClipboard(text);
        if (ok) {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        }
      }}
    >
      {copied ? <Check size={11} /> : <Copy size={11} />}
      {copied ? "Copied" : label}
    </button>
  );
}

function ToolCallCard({ tool, forceExpanded }: { tool: ToolCallItem; forceExpanded: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const isExpanded = forceExpanded || expanded;

  const combinedOut = useMemo(() => {
    const parts: string[] = [];
    if (tool.stdout) parts.push(tool.stdout);
    if (tool.stderr) parts.push(`[stderr]\n${tool.stderr}`);
    return parts.join("\n");
  }, [tool.stdout, tool.stderr]);

  const lines = useMemo(() => (combinedOut ? combinedOut.split("\n") : []), [combinedOut]);
  const hiddenLines = Math.max(0, lines.length - PREVIEW_LINES);
  const shownText = isExpanded || hiddenLines === 0 ? combinedOut : lines.slice(0, PREVIEW_LINES).join("\n");

  const argsText = tool.command
    ? tool.command
    : tool.arguments
      ? JSON.stringify(tool.arguments, null, 2)
      : "";

  const isFailed =
    tool.timed_out ||
    tool.status === "error" ||
    (tool.exit_code !== null && tool.exit_code !== undefined && tool.exit_code !== 0);

  return (
    <div className="tool-card">
      <div className="tool-card-head">
        <div className="tool-name">
          {tool.tool_name === "bash" ? <Terminal size={13} /> : <Wrench size={13} />}
          <span>{tool.tool_name}</span>
          {tool.exit_code !== null && tool.exit_code !== undefined && (
            <span className={`badge ${tool.exit_code === 0 ? "badge-pass" : "badge-fail"}`}>
              exit {tool.exit_code}
            </span>
          )}
          {tool.timed_out && <span className="badge badge-warn">timed out</span>}
          {tool.duration_ms !== null && tool.duration_ms !== undefined && (
            <span className="mono" style={{ color: "var(--text-muted)", fontWeight: 400 }}>
              {formatDurationMs(tool.duration_ms)}
            </span>
          )}
        </div>
        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
          {argsText && <CopyBtn text={argsText} label="Copy arguments" />}
        </div>
      </div>

      {argsText && <pre className="tool-cmd-block">{argsText}</pre>}

      {(combinedOut || isFailed) && (
        <>
          <div className="tool-output-header">
            <span>
              {tool.tool_name} output
              {tool.stdout_total_bytes > 0 ? ` · ${formatBytes(tool.stdout_total_bytes)}` : ""}
              {tool.stdout_truncated ? " (truncated)" : ""}
            </span>
            {combinedOut && <CopyBtn text={combinedOut} label="Copy output" />}
          </div>
          {combinedOut ? (
            <>
              <pre className="code-viewer wrap">{shownText}</pre>
              {hiddenLines > 0 && !forceExpanded && (
                <div style={{ padding: "6px 12px", borderTop: "1px solid var(--border)", background: "var(--bg-subtle)" }}>
                  <button
                    type="button"
                    className="btn btn-xs"
                    onClick={() => setExpanded((v) => !v)}
                  >
                    {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                    {expanded ? "Show fewer lines" : `Show ${hiddenLines} more lines`}
                  </button>
                </div>
              )}
            </>
          ) : (
            <div style={{ padding: "8px 12px", fontSize: 12, color: "var(--text-muted)" }}>
              (empty output)
            </div>
          )}
        </>
      )}
    </div>
  );
}

function StepCard({
  step,
  agentLabel,
  idPrefix,
  forceExpanded,
}: {
  step: TrajectoryStep;
  agentLabel: string;
  idPrefix: string;
  forceExpanded: boolean;
}) {
  const [userExpanded, setUserExpanded] = useState(false);

  if (step.kind === "user") {
    const content = step.content || "";
    const isLong = content.length > 900;
    const displayContent = forceExpanded || userExpanded || !isLong ? content : `${content.slice(0, 900)}…`;
    return (
      <article id={`${idPrefix}step-${step.index}`} className="step-card user-step">
        <div className="step-head">
          <a href={`#${idPrefix}step-${step.index}`} className="step-title">
            <span>User</span>
            <span className="mono" style={{ color: "var(--text-muted)", fontWeight: 500 }}>
              Step {step.index}
            </span>
          </a>
          <div className="step-meta">
            <span>{content.length.toLocaleString()} chars</span>
            <CopyBtn text={content} label="Copy prompt" />
          </div>
        </div>
        <div className="step-body">
          <div className="prose-block">
            <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml disallowedElements={["img"]}>
              {displayContent}
            </ReactMarkdown>
          </div>
          {isLong && !forceExpanded && (
            <div>
              <button
                type="button"
                className="btn btn-xs"
                onClick={() => setUserExpanded((v) => !v)}
              >
                {userExpanded ? "Show less" : "Show full prompt"}
              </button>
            </div>
          )}
        </div>
      </article>
    );
  }

  return (
    <article id={`${idPrefix}step-${step.index}`} className="step-card">
      <div className="step-head">
        <a href={`#${idPrefix}step-${step.index}`} className="step-title">
          <span>{agentLabel}</span>
          <span className="mono" style={{ color: "var(--text-muted)", fontWeight: 500 }}>
            Step {step.index}
          </span>
          {step.stop_reason && step.stop_reason !== "tool_use" && step.stop_reason !== "tool_calls" && (
            <span className="badge badge-neutral">{step.stop_reason}</span>
          )}
        </a>
        <div className="step-meta">
          <span>{formatDurationMs(step.duration_ms)}</span>
          {step.input_tokens != null && <span>· {formatTokens(step.input_tokens)} in</span>}
          {step.cached_input_tokens != null && step.cached_input_tokens > 0 && (
            <span>· {formatTokens(step.cached_input_tokens)} cache</span>
          )}
          {step.output_tokens != null && <span>· {formatTokens(step.output_tokens)} out</span>}
          {step.reasoning_tokens != null && step.reasoning_tokens > 0 && (
            <span className="badge badge-purple" style={{ fontSize: 10.5, padding: "0 6px" }}>
              {formatTokens(step.reasoning_tokens)} reasoning
            </span>
          )}
        </div>
      </div>

      <div className="step-body">
        {step.markers && step.markers.length > 0 && (
          <div className="marker-strip">
            {step.markers.map((m, idx) => {
              const cls =
                m.type === "context.compacted"
                  ? "badge-purple"
                  : m.type.startsWith("critic.")
                    ? "badge-info"
                    : m.type.includes("failed") || m.type.includes("diverged")
                      ? "badge-warn"
                      : "badge-neutral";
              return (
                <span key={`${m.type}-${idx}`} className={`badge ${cls}`} title={m.detail || m.label}>
                  {m.label}
                  {m.detail ? ` · ${m.detail}` : ""}
                </span>
              );
            })}
          </div>
        )}

        {step.assistant_text && (
          <div className="prose-block">
            <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml disallowedElements={["img"]}>
              {step.assistant_text}
            </ReactMarkdown>
          </div>
        )}

        {step.tool_calls && step.tool_calls.length > 0 && (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {step.tool_calls.map((tc) => (
              <ToolCallCard key={tc.call_id} tool={tc} forceExpanded={forceExpanded} />
            ))}
          </div>
        )}

        {!step.assistant_text && (!step.tool_calls || step.tool_calls.length === 0) && (
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            (model turn without emitted prose or tool calls)
          </div>
        )}
      </div>
    </article>
  );
}

export function TrajectoryView({ trajectory, agentLabel, idPrefix = "" }: TrajectoryViewProps) {
  const [expandAll, setExpandAll] = useState(false);
  const [query, setQuery] = useState("");
  const [filterMode, setFilterMode] = useState<"all" | "errors" | "milestones">("all");
  const [visibleLimit, setVisibleLimit] = useState(80);

  const filteredSteps = useMemo(() => {
    const q = query.trim().toLowerCase();
    return trajectory.steps.filter((s) => {
      if (filterMode === "errors") {
        const hasErr =
          (s.tool_calls || []).some(
            (t) => t.timed_out || t.status === "error" || (t.exit_code != null && t.exit_code !== 0)
          ) || (s.markers || []).some((m) => m.type.includes("failed"));
        if (!hasErr) return false;
      } else if (filterMode === "milestones") {
        if (!s.markers || s.markers.length === 0) return false;
      }
      if (!q) return true;
      if ((s.content || "").toLowerCase().includes(q)) return true;
      if ((s.assistant_text || "").toLowerCase().includes(q)) return true;
      if ((s.markers || []).some((m) => `${m.label} ${m.detail}`.toLowerCase().includes(q))) return true;
      if (
        (s.tool_calls || []).some(
          (t) =>
            (t.tool_name || "").toLowerCase().includes(q) ||
            (t.command || "").toLowerCase().includes(q) ||
            (t.stdout || "").toLowerCase().includes(q) ||
            (t.stderr || "").toLowerCase().includes(q)
        )
      ) {
        return true;
      }
      return false;
    });
  }, [trajectory.steps, query, filterMode]);

  const totalStepDuration = useMemo(
    () => Math.max(1, trajectory.steps.reduce((acc, s) => acc + Math.max(100, s.duration_ms || 0), 0)),
    [trajectory.steps]
  );

  const shownSteps = filteredSteps.slice(0, visibleLimit);

  return (
    <div>
      <div className="traj-header-bar">
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <span style={{ fontWeight: 600, fontSize: 13.5 }} className="tabular">
            {trajectory.total_steps} {trajectory.total_steps === 1 ? "step" : "steps"} ·{" "}
            {formatDurationMs(trajectory.total_duration_ms)}
          </span>
          {trajectory.total_reasoning_tokens > 0 && (
            <span className="badge badge-purple tabular">
              {formatTokens(trajectory.total_reasoning_tokens)} reasoning tokens
            </span>
          )}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <div className="segmented">
            <button
              type="button"
              className={filterMode === "all" ? "active" : ""}
              onClick={() => setFilterMode("all")}
            >
              All
            </button>
            <button
              type="button"
              className={filterMode === "errors" ? "active" : ""}
              onClick={() => setFilterMode("errors")}
            >
              Tool Errors
            </button>
            <button
              type="button"
              className={filterMode === "milestones" ? "active" : ""}
              onClick={() => setFilterMode("milestones")}
            >
              Milestones
            </button>
          </div>

          <input
            type="search"
            className="search-input"
            placeholder="Search commands, outputs..."
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setVisibleLimit(80);
            }}
          />

          <button type="button" className="btn" onClick={() => setExpandAll((v) => !v)}>
            {expandAll ? "Collapse outputs" : "Expand all"}
          </button>
        </div>
      </div>

      <div className="notice-banner">
        <Info size={15} style={{ flexShrink: 0, marginTop: 2, color: "var(--text-muted)" }} />
        <span>
          Per-step <code>reasoning_tokens</code> counts are recorded from DeepSeek usage telemetry; raw chain-of-thought
          prose is not persisted in local session logs. Purple timeline segments mark context compactions, Critic
          handoffs, or Harness gates; red segments mark non-zero tool exits.
        </span>
      </div>

      <div className="step-timeline-wrap">
        <div className="step-timeline-label">
          <span>Time spent in each step (click a segment to jump)</span>
          <span className="mono">{trajectory.steps.length} steps</span>
        </div>
        <div className="step-timeline-bar" role="list" aria-label="Step duration timeline">
          {trajectory.steps.map((s) => {
            const pct = (Math.max(100, s.duration_ms || 0) / totalStepDuration) * 100;
            const hasErr = (s.tool_calls || []).some(
              (t) => t.timed_out || t.status === "error" || (t.exit_code != null && t.exit_code !== 0)
            );
            const hasMarker = Boolean(s.markers && s.markers.length > 0);
            const cls = hasMarker ? "has-marker" : hasErr ? "has-error" : "";
            return (
              <button
                key={s.index}
                type="button"
                className={`step-timeline-seg ${cls}`}
                style={{ width: `${Math.max(pct, 0.35)}%` }}
                title={`Step ${s.index} · ${formatDurationMs(s.duration_ms)}${s.input_tokens ? ` · ${formatTokens(s.input_tokens)} in` : ""}${s.tool_calls?.length ? ` · ${s.tool_calls.length} tool(s)` : ""}`}
                onClick={() => {
                  if (s.index > visibleLimit) setVisibleLimit(s.index + 20);
                  requestAnimationFrame(() => {
                    document
                      .getElementById(`${idPrefix}step-${s.index}`)
                      ?.scrollIntoView({ behavior: "smooth", block: "start" });
                  });
                }}
              />
            );
          })}
        </div>
      </div>

      {shownSteps.length === 0 ? (
        <div className="card">
          <div className="empty-state">
            <AlertTriangle size={18} style={{ marginBottom: 6 }} />
            <div>No steps match the current filter.</div>
          </div>
        </div>
      ) : (
        <div className="step-list">
          {shownSteps.map((step) => (
            <StepCard
              key={step.index}
              step={step}
              agentLabel={agentLabel}
              idPrefix={idPrefix}
              forceExpanded={expandAll}
            />
          ))}
        </div>
      )}

      {filteredSteps.length > visibleLimit && (
        <div style={{ marginTop: 14, textAlign: "center", display: "flex", justifyContent: "center", gap: 10 }}>
          <button
            type="button"
            className="btn"
            onClick={() => setVisibleLimit((v) => v + 80)}
          >
            Load 80 more steps ({filteredSteps.length - visibleLimit} remaining)
          </button>
          <button
            type="button"
            className="btn"
            onClick={() => setVisibleLimit(filteredSteps.length)}
          >
            Show all {filteredSteps.length} steps
          </button>
        </div>
      )}
    </div>
  );
}
