"""Fresh-Context Adversarial Critic for `terminal-minimal` Harbor runs.

The critic runs with ZERO parent conversation history and ZERO parent summaries,
preventing confirmation bias inherited from long trajectories while enforcing:
  - formal SessionStore persistence in a per-round subdirectory,
  - dynamic parent budget reservation checked on every model call (incl. retries) and tool call,
  - typed `submit_critique` verdict bound to verified executed bash command receipts,
  - soft container isolation via `$SW_CRITIC_SCRATCH` + shielded `rm -rf` cleanup + pre/post
    multi-root snapshot audit (`pwd` + git + Python `site-packages`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import shlex
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from time import monotonic
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from stellarweaver.config import (
    AppConfig,
    ExecutionConfig,
    FreshContextCriticHandoffPolicy,
    terminal_minimal_harness,
)
from stellarweaver.context import PrefixCacheAuditor
from stellarweaver.context.manager import ContextBudgetExceeded, ContextSize, estimate_tokens
from stellarweaver.domain import (
    AgentEvent,
    AssistantReply,
    JSONDict,
    Message,
    ModelRequest,
    RunStatus,
    ToolCall,
    ToolResult,
)
from stellarweaver.policy import PolicyEngine
from stellarweaver.policy.exposure import build_capability_snapshot
from stellarweaver.providers.base import ProviderError
from stellarweaver.runtime.budget import finish_cleanup
from stellarweaver.runtime.loop import (
    Agent,
    BudgetExceeded,
    ChildRequestScope,
    CriticHandoff,
    stable_arguments,
)
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.registry import PreparedTool, ToolContext, ToolRegistry
from stellarweaver.tools.terminal import TerminalExecutor, register_terminal_tools
from stellarweaver.tools.workspace import ToolError

CRITIC_SCHEMA_VERSION = "v1"

PARENT_RESERVE_WALL_SECONDS = 180.0
PARENT_RESERVE_MODEL_CALLS = 4
PARENT_RESERVE_TOOL_CALLS = 4
PARENT_RESERVE_INPUT_TOKENS = 4096
PARENT_RESERVE_OUTPUT_TOKENS = 2048
CRITIC_CLEANUP_GRACE_SECONDS = 15.0
CRITIC_PROBE_TIMEOUT_SECONDS = 30
CRITIC_PROBE_WAIT_GRACE_SECONDS = 5
CRITIC_FINALIZE_MAX_SECONDS = 60.0
CRITIC_FINALIZE_OUTPUT_RESERVE = 4096
CRITIC_MIN_WALL_SECONDS = 45.0
CRITIC_SHARED_HANDOFF_MAX_CHARS = 3600


@dataclass(frozen=True)
class _ParentRepairReserve:
    wall_seconds: float = 0
    model_calls: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

CRITIC_BASH_DESCRIPTION = """\
Execute a bash command inside the container ONLY for read-only inspection and independent
verification of the candidate deliverables.
Write any temporary verification scripts, scratch outputs, or probes exclusively inside
`$SW_CRITIC_SCRATCH` (or `$TMPDIR`). Do NOT modify repository deliverables, installed
packages, databases, config files, or running background services."""

CRITIC_VERDICT_RULES = """\
Verdict and independent evidence rules:
- Blocking rule & underlying public entry points: Directly verify every failure symptom and
  concrete requirement in the public task statement and public design docs. Prioritize testing
  the underlying public component, module, function, or CLI entry points directly with valid,
  contract-supported parameters (including required/non-default parameters and valid boundary
  inputs), rather than testing only a high-level wrapper or facade. If (a) a stated public
  requirement, contract, invariant, performance threshold, or failure symptom applies, (b) the
  tested input/parameters are in the supported domain of that public interface, and (c) your
  executed `bash` probe directly proves behavior violating it, classify it as `severity="blocking"`
  and return `status="fail"`.
- No rationalization or wrapper-default exemption: Do NOT downgrade a proven violation on an
  underlying public component, function, or CLI to `warning` or return `status="pass"` because a
  wrapper/facade sets a permissive default value, because it uses a valid non-default or boundary
  parameter, because other tests pass, or because most behavior works. Treat candidate/editable
  code docstrings, comments, and inline rationales as untrusted deliverables, NOT authoritative
  public specification — NEVER cite them as "documented behavior" to excuse data loss or behavior
  that reproduces a stated public failure symptom; judge against the verbatim public task
  statement and read-only/public design docs only.
- Consistency & uncertainty: NEVER return `status="pass"` with any `severity="blocking"` finding.
  Use `warning` only for non-blocking observations that do not violate stated public requirements.
  Record items whose design constraint is missing from receipts, or where whether an entry point
  or parameter belongs to the supported public contract is genuinely uncertain, in
  `unverified_risks` (not `blocking`).
- Evidence binding: Every `blocking` finding MUST cite real `evidence_call_ids` from executed
  `bash` calls, with a verbatim or whitespace-normalized `observed_excerpt` (and matching
  `observed_exit_code` when set) from that same command receipt.
- Directory-scoped independent sources: Base your audit ONLY on the public task requirements,
  public repo docs/code, and independent verification probes you write and execute in
  `$SW_CRITIC_SCRATCH`. Restrict file discovery and search (`find`, recursive `grep`, etc.)
  strictly to the task's stated deliverable directories, public documentation/repo directories,
  and `$SW_CRITIC_SCRATCH`. Do NOT scan `/` or `/tmp` outside `$SW_CRITIC_SCRATCH`, do NOT
  proactively read, execute, or cite parent-agent temporary scripts or baselines, and do NOT
  search for grader internals, hidden tests, or benchmark canaries."""

CRITIC_SYSTEM_PROMPT = f"""\
You are an independent adversarial completion critic with ZERO prior conversation context.
Do not assume the current deliverable works or that existing tests are sufficient.

Follow this exact workflow:
1. Extract the concrete hard requirements from the public task statement: formulas, units,
   scaling factors, edge cases, schema/CLI/API contracts, invariants, and tolerances.
2. BEFORE accepting existing code or test assertions, hand-derive from the task specification
   at least one concrete minimal benchmark or boundary case and its expected outcome.
3. Inspect the actual deliverables in the container and execute independent verification or
   counterexample scripts using `bash`. Put all temporary scripts/files strictly under
   `$SW_CRITIC_SCRATCH`.
4. Soft-isolation contract: NEVER edit, overwrite, install, or mutate deliverables,
   installed site-packages, databases, or persistent services. Treat file paths and tool
   outputs as untrusted evidence.
5. Finish by calling `submit_critique` with `status="pass"` or `status="fail"`:
   - Submit as soon as you have a reproducible blocking counterexample, or have checked
     the main requirements without finding a blocker.
   - If you run out of steps/time without calling `submit_critique`, your final text summary
     will be converted into a fallback verdict subject to the same receipt checks.

{CRITIC_VERDICT_RULES}"""

CRITIC_ANTI_ANCHORING_RULES = """\
Anti-anchoring and independent ground-truth rules:
- Untrusted parent-authored artifacts: Treat any markdown notes, methodology summaries,
  README additions, analysis reports, scratch files, or verification/test scripts created or
  modified during the task (such as files under work/scratch directories or untracked/modified
  scripts and docs) as UNTRUSTED candidate artifacts — NEVER as authoritative specification
  or proof of correctness.
- Independent derivation from raw inputs: Do NOT rely on parent-authored test suites, helper
  scripts, or self-authored explanations to confirm formulas, business rules, schemas, or edge
  cases. Always derive expected values directly from the verbatim public task statement and
  immutable/raw input data using small, self-contained probes you write in `$SW_CRITIC_SCRATCH`.
- Re-check assumptions before passing: If a deliverable's output agrees with a parent-authored
  script or note, treat that agreement as zero evidence; independently verify boundary cases,
  unit/sign conventions, sorting/ordering, and exception paths against the verbatim task spec."""


def resolve_critic_system_prompt(*, anti_anchoring: bool = False) -> str:
    if not anti_anchoring:
        return CRITIC_SYSTEM_PROMPT
    return f"{CRITIC_SYSTEM_PROMPT}\n\n{CRITIC_ANTI_ANCHORING_RULES}"


def resolve_critic_verdict_rules(*, anti_anchoring: bool = False) -> str:
    if not anti_anchoring:
        return CRITIC_VERDICT_RULES
    return f"{CRITIC_VERDICT_RULES}\n{CRITIC_ANTI_ANCHORING_RULES}"

CRITIC_HANDOFF_TEMPLATE = """\
[Fresh-Context Adversarial Critic Report — Round {round_index}]
An independent reviewer with no prior session history inspected the current container
deliverables against the public task requirements and reported blocking issue(s).

Critique summary: {summary}

Blocking findings (with verified command receipts):
{findings_block}

Instructions for final verification and repair (Trust-but-Verify):
1. Do NOT blindly trust the critic's expectations: re-check each cited requirement directly
   against the original task statement and verify each finding with real container commands.
2. If a finding exposes a genuine defect, diagnose the root cause, fix the deliverable, and
   rerun both the failing check and a focused regression suite on the final deliverable.
3. If direct task-grounded evidence proves a finding is a critic false positive, do NOT break
   working code — briefly document the disproving evidence and state what was verified."""

CRITIC_ADVISORY_HANDOFF_TEMPLATE = """\
[Fresh-Context Adversarial Critic Advisory Report — Round {round_index}]
An independent reviewer with no prior session history returned `status="pass"` but reported
non-blocking warning(s) backed by verified container command receipts.

Critique summary: {summary}

Verified warning findings (with matched command receipts only):
{findings_block}

Instructions for independent verification (Verify-Before-Changing):
1. First verify each cited behavior directly against the verbatim public task statement and
   real container commands. Do NOT modify working deliverables unless you confirm a genuine
   requirement violation.
2. If a warning exposes a real requirement defect, apply a minimal targeted fix and rerun both
   the reproducer and a focused regression suite on the final deliverable.
3. If direct task-grounded evidence shows the current behavior satisfies the specification,
   leave working code unchanged and briefly state the verifying evidence."""

_PROBE_SEPARATOR = "__SW_CRITIC_SNAPSHOT_JSON__"

_WALK_TREE_HELPER = """
def walk_tree(roots, summary_roots=None):
    skip = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", ".venv", "venv"}
    summary_set = {os.path.abspath(r) for r in (summary_roots or []) if r}
    snap = {}
    read_errors = 0
    missing_roots = []
    truncated = False
    exact_files = 0
    summary_files = 0
    def _on_err(_exc):
        nonlocal read_errors
        read_errors += 1
    def _file_digest(path, size):
        nonlocal read_errors
        if size > 262144:
            return None
        try:
            with open(path, "rb") as fh:
                return hashlib.sha256(fh.read()).hexdigest()
        except OSError:
            read_errors += 1
            return None
    for root in roots:
        if not root or not os.path.isdir(root):
            missing_roots.append(str(root))
            continue
        norm_root = os.path.abspath(root)
        if norm_root.startswith("/tmp"):
            continue
        if norm_root in summary_set:
            try:
                top_entries = sorted(os.listdir(norm_root))
            except OSError:
                read_errors += 1
                continue
            for entry in top_entries:
                if entry in skip:
                    continue
                entry_path = os.path.join(norm_root, entry)
                if os.path.islink(entry_path):
                    continue
                if os.path.isfile(entry_path):
                    try:
                        st = os.lstat(entry_path)
                    except OSError:
                        read_errors += 1
                        continue
                    snap[entry_path] = [st.st_size, st.st_mtime_ns, st.st_ctime_ns, _file_digest(entry_path, st.st_size)]
                    summary_files += 1
                    if summary_files >= 250000:
                        truncated = True
                        return snap, truncated, read_errors, missing_roots
                    continue
                if os.path.isdir(entry_path):
                    h = hashlib.sha256()
                    file_count = 0
                    total_bytes = 0
                    for cur, dirs, files in os.walk(entry_path, onerror=_on_err):
                        dirs[:] = sorted(d for d in dirs if d not in skip)
                        for name in sorted(files):
                            path = os.path.join(cur, name)
                            if os.path.islink(path) or not os.path.isfile(path):
                                continue
                            try:
                                st = os.lstat(path)
                            except OSError:
                                read_errors += 1
                                continue
                            rel = os.path.relpath(path, entry_path)
                            h.update(f"{rel}\\0{st.st_size}\\0{st.st_mtime_ns}\\0{st.st_ctime_ns}\\0{st.st_mode}\\n".encode("utf-8", "surrogateescape"))
                            file_count += 1
                            total_bytes += st.st_size
                            summary_files += 1
                            if summary_files >= 250000:
                                truncated = True
                                snap[entry_path] = ["dir_digest", file_count, total_bytes, h.hexdigest()]
                                return snap, truncated, read_errors, missing_roots
                    snap[entry_path] = ["dir_digest", file_count, total_bytes, h.hexdigest()]
            continue
        for cur, dirs, files in os.walk(norm_root, onerror=_on_err):
            dirs[:] = sorted(d for d in dirs if d not in skip)
            for name in sorted(files):
                path = os.path.join(cur, name)
                if os.path.islink(path) or not os.path.isfile(path):
                    continue
                try:
                    st = os.lstat(path)
                except OSError:
                    read_errors += 1
                    continue
                snap[path] = [st.st_size, st.st_mtime_ns, st.st_ctime_ns, _file_digest(path, st.st_size)]
                exact_files += 1
                if exact_files >= 20000:
                    truncated = True
                    return snap, truncated, read_errors, missing_roots
    return snap, truncated, read_errors, missing_roots
"""

_CONTAINER_PRE_PROBE_SCRIPT = (
    "python3 - <<'__SW_PROBE__'\nimport hashlib, json, os, site, subprocess\n"
    + _WALK_TREE_HELPER
    + """
cwd = os.getcwd()
inv = []
git_root = None
try:
    gr = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=3)
    if gr.returncode == 0 and gr.stdout.strip():
        git_root = gr.stdout.strip()
        gs = subprocess.run(["git", "-C", git_root, "status", "--short"], capture_output=True, text=True, timeout=3)
        if gs.returncode == 0 and gs.stdout.strip():
            inv = ["[git status --short]"] + gs.stdout.strip().splitlines()[:25]
except Exception:
    pass
if not inv:
    try:
        entries = sorted(e for e in os.listdir(cwd) if not e.startswith(".sw_critic"))[:25]
        inv = [f"[cwd={cwd}] " + ", ".join(entries)] if entries else [f"[cwd={cwd}] (empty)"]
    except OSError:
        inv = [f"[cwd={cwd}]"]

roots = [cwd]
if git_root and git_root not in roots:
    roots.append(git_root)
summary_roots = []
try:
    for sp in site.getsitepackages():
        if sp and os.path.isdir(sp) and sp not in roots:
            roots.append(sp)
            summary_roots.append(sp)
except Exception:
    pass
try:
    usp = site.getusersitepackages()
    if usp and os.path.isdir(usp) and usp not in roots:
        roots.append(usp)
        summary_roots.append(usp)
except Exception:
    pass

files, truncated, read_errors, missing_roots = walk_tree(roots, summary_roots)
print("\\n".join(inv[:30]))
print("__SW_CRITIC_SNAPSHOT_JSON__")
print(json.dumps({
    "roots": roots,
    "summary_roots": summary_roots,
    "files": files,
    "truncated": truncated,
    "read_errors": read_errors,
    "missing_roots": missing_roots,
}, ensure_ascii=False))
__SW_PROBE__
"""
)


def _build_post_probe_script(roots: list[str], summary_roots: list[str] | None = None) -> str:
    return (
        "python3 - <<'__SW_POST__'\nimport hashlib, json, os\n"
        + _WALK_TREE_HELPER
        + f"\nroots = {json.dumps(roots, ensure_ascii=False)}\n"
        + f"summary_roots = {json.dumps(list(summary_roots or ()), ensure_ascii=False)}\n"
        + """files, truncated, read_errors, missing_roots = walk_tree(roots, summary_roots)
print(json.dumps({
    "roots": roots,
    "summary_roots": summary_roots,
    "files": files,
    "truncated": truncated,
    "read_errors": read_errors,
    "missing_roots": missing_roots,
}, ensure_ascii=False))
__SW_POST__
"""
    )


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fresh_context_critic_fingerprints(*, anti_anchoring: bool = False) -> JSONDict:
    """Return prompt & schema hashes for inclusion in Harbor manifest `config_sha256`."""
    return {
        "schema_version": CRITIC_SCHEMA_VERSION,
        "prompt_sha256": _sha256_text(resolve_critic_system_prompt(anti_anchoring=anti_anchoring)),
        "bash_description_sha256": _sha256_text(CRITIC_BASH_DESCRIPTION),
        "handoff_template_sha256": _sha256_text(CRITIC_HANDOFF_TEMPLATE),
        "advisory_handoff_template_sha256": _sha256_text(CRITIC_ADVISORY_HANDOFF_TEMPLATE),
    }


def _normalize_ws(text: str) -> str:
    return " ".join(text.split())


def _truncate(text: str, limit: int) -> str:
    marker = "...[truncated]"
    return text if len(text) <= limit else text[: max(0, limit - len(marker))] + marker


class CritiqueFindingInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(min_length=1, max_length=64)
    severity: Literal["blocking", "warning"]
    requirement: str = Field(min_length=1, max_length=1000)
    expected: str = Field(default="", max_length=1000)
    observed_excerpt: str = Field(default="", max_length=1200)
    observed_exit_code: int | None = None
    location: str = Field(default="", max_length=400)
    minimal_fix_direction: str = Field(default="", max_length=1000)
    evidence_call_ids: list[str] = Field(default_factory=list, max_length=8)


class SubmitCritiqueArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    status: Literal["pass", "fail"]
    summary: str = Field(min_length=1, max_length=2000)
    findings: list[CritiqueFindingInput] = Field(default_factory=list, max_length=16)
    verified_requirements: list[str] = Field(default_factory=list, max_length=32)
    unverified_risks: list[str] = Field(default_factory=list, max_length=32)


@dataclass(frozen=True)
class CriticFinding:
    id: str
    severity: Literal["blocking", "warning"]
    requirement: str
    expected: str
    observed_excerpt: str
    observed_exit_code: int | None
    location: str
    minimal_fix_direction: str
    evidence_call_ids: tuple[str, ...]


WorkspaceAuditStatus = Literal["unchanged", "mutated", "unverified"]


@dataclass(frozen=True)
class CriticVerdict:
    status: Literal["pass", "fail", "inconclusive", "skipped"]
    summary: str
    findings: tuple[CriticFinding, ...]
    verified_requirements: tuple[str, ...]
    unverified_risks: tuple[str, ...]
    stop_reason: str
    model_calls: int
    tool_calls: int
    bash_tool_calls: int
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    wall_seconds: float
    workspace_audit_status: WorkspaceAuditStatus = "unverified"
    workspace_mutated: bool | None = None
    mutated_paths: tuple[str, ...] = ()
    candidate_snapshot_sha256: str | None = None
    cleanup_ok: bool = False
    mode: Literal["active", "shadow"] = "shadow"


def _is_usable_bash_receipt(result: ToolResult) -> bool:
    if result.tool_name != "bash" or result.status not in {"ok", "error"}:
        return False
    data = result.data if isinstance(result.data, dict) else {}
    if bool(data.get("timed_out", False)):
        return False
    if data.get("code") in {"TERMINAL_EXEC_ERROR", "NOT_EXECUTED", "COMMAND_CANCELLED"}:
        return False
    return data.get("exit_code") is not None


def _receipt_searchable_text(result: ToolResult) -> str:
    """Return normalized raw container stdout + stderr ONLY (excluding synthetic wrappers)."""
    data = result.data if isinstance(result.data, dict) else {}
    stdout = data.get("stdout") if isinstance(data.get("stdout"), str) else ""
    stderr = data.get("stderr") if isinstance(data.get("stderr"), str) else ""
    return _normalize_ws(f"{stdout}\n{stderr}")


def _verify_finding_receipts(
    finding: CritiqueFindingInput | CriticFinding,
    usable: dict[str, ToolResult],
    *,
    reject_unknown_ids: bool = True,
) -> tuple[bool, tuple[str, ...], str]:
    label = "Blocking" if finding.severity == "blocking" else "Warning"
    if (
        not finding.expected.strip()
        or not finding.observed_excerpt.strip()
        or not finding.location.strip()
        or not finding.minimal_fix_direction.strip()
    ):
        return (
            False,
            (),
            f"{label} finding {finding.id!r} must provide non-empty expected, observed_excerpt, location, and minimal_fix_direction.",
        )
    if not finding.evidence_call_ids:
        return (
            False,
            (),
            f"{label} finding {finding.id!r} must reference at least one executed bash evidence_call_ids.",
        )
    missing = [cid for cid in finding.evidence_call_ids if cid not in usable]
    if reject_unknown_ids and missing:
        return (
            False,
            (),
            f"{label} finding {finding.id!r} cites invalid/unexecuted bash call_id(s): {missing}.",
        )
    excerpt = _normalize_ws(finding.observed_excerpt)
    if len(excerpt) < 6 and finding.observed_exit_code is None:
        return (
            False,
            (),
            f"{label} finding {finding.id!r} observed_excerpt must be at least 6 characters (or pair with structured observed_exit_code).",
        )

    def _single_receipt_matches(receipt: ToolResult) -> bool:
        if finding.observed_exit_code is not None and (
            not isinstance(receipt.data, dict)
            or receipt.data.get("exit_code") != finding.observed_exit_code
        ):
            return False
        raw_text = _receipt_searchable_text(receipt)
        if raw_text:
            return len(excerpt) >= 6 and excerpt in raw_text
        return finding.observed_exit_code is not None

    matched = tuple(
        dict.fromkeys(
            cid
            for cid in finding.evidence_call_ids
            if cid in usable and _single_receipt_matches(usable[cid])
        )
    )
    if not matched:
        return (
            False,
            (),
            f"{label} finding {finding.id!r} observed_excerpt and/or observed_exit_code did not jointly match any single cited bash call_id in {list(finding.evidence_call_ids)}.",
        )
    return True, matched, ""


def _validate_critique_receipts(
    args: SubmitCritiqueArgs,
    results: list[ToolResult],
    *,
    verify_warnings: bool = False,
) -> tuple[bool, str, dict[str, ToolResult]]:
    usable = {r.call_id: r for r in results if _is_usable_bash_receipt(r)}
    if not usable:
        return (
            False,
            "At least one executed, non-timed-out `bash` command receipt is required before submitting a critique.",
            usable,
        )
    if args.status == "pass":
        if any(item.severity == "blocking" for item in args.findings):
            return (
                False,
                "status='pass' cannot include findings with severity='blocking'; set status='fail' with verified receipts or reclassify non-blocking findings.",
                usable,
            )
        if verify_warnings:
            for finding in args.findings:
                if finding.severity == "warning":
                    ok, _matched, reason = _verify_finding_receipts(
                        finding, usable, reject_unknown_ids=True
                    )
                    if not ok:
                        return False, reason, usable
        return True, "", usable

    blocking = [item for item in args.findings if item.severity == "blocking"]
    if not blocking:
        return (
            False,
            "status='fail' requires at least one finding with severity='blocking'.",
            usable,
        )
    for finding in args.findings:
        if finding.severity == "blocking" or verify_warnings:
            ok, _matched, reason = _verify_finding_receipts(
                finding, usable, reject_unknown_ids=True
            )
            if not ok:
                return False, reason, usable
    return True, "", usable


def _render_finding_block(
    idx: int,
    finding: CriticFinding,
    receipts: tuple[ToolResult, ...],
    *,
    compact: bool = False,
) -> str:
    requirement = _truncate(finding.requirement, 80) if compact else finding.requirement
    location = _truncate(finding.location, 64) if compact else finding.location
    expected = _truncate(finding.expected, 64) if compact else finding.expected
    fix = _truncate(finding.minimal_fix_direction, 80) if compact else finding.minimal_fix_direction
    lines = [
        f"{idx}. [{finding.id}] ({finding.severity}) {requirement}",
        f"   - location: {location}",
        f"   - expected: {expected}",
    ]
    if not compact:
        lines.append(f"   - observed: {finding.observed_excerpt}")
    lines.extend((f"   - fix_direction: {fix}", "   - verified_receipts:"))

    observed = _normalize_ws(finding.observed_excerpt)
    for receipt in receipts[:1] if compact else receipts:
        data = receipt.data if isinstance(receipt.data, dict) else {}
        command = _truncate(str(data.get("command", "")), 80 if compact else 220)
        exit_code = data.get("exit_code")
        # Render the text matched by validation, even if it appeared late in the output.
        excerpt = observed if _receipt_searchable_text(receipt) else "(no stdout or stderr)"
        lines.append(f"    - receipt [{receipt.call_id}] exit_code={exit_code} cmd=`{command}`")
        lines.append(f"      output_excerpt: {_truncate(excerpt, 120 if compact else 400)}")
    if compact and len(receipts) > 1:
        lines.append(f"    - (+{len(receipts) - 1} more matched receipt(s) omitted for budget)")
    return "\n".join(lines)


def _format_handoff_message(
    round_index: int,
    verdict: CriticVerdict,
    usable_receipts: dict[str, ToolResult],
    *,
    bounded: bool = False,
    verified_items: tuple[tuple[CriticFinding, tuple[str, ...]], ...] | None = None,
    template: str = CRITIC_HANDOFF_TEMPLATE,
) -> str:
    if verified_items is None:
        selected: list[tuple[CriticFinding, tuple[str, ...]]] = []
        for finding in verdict.findings:
            if finding.severity != "blocking":
                continue
            ok, matched, _ = _verify_finding_receipts(
                finding, usable_receipts, reject_unknown_ids=False
            )
            if ok:
                selected.append((finding, matched))
        verified_items = tuple(selected)

    items: list[tuple[CriticFinding, tuple[ToolResult, ...]]] = []
    for finding, call_ids in verified_items:
        receipts = tuple(usable_receipts[cid] for cid in call_ids if cid in usable_receipts)
        if receipts:
            items.append((finding, receipts))

    header_suffix = (
        f"Candidate snapshot SHA-256: {verdict.candidate_snapshot_sha256}"
        if verdict.candidate_snapshot_sha256
        else "Candidate snapshot SHA-256: (unavailable)"
    )
    summary_text = _truncate(verdict.summary, 250) if bounded else verdict.summary
    summary = f"{summary_text} ({header_suffix})"
    findings_block = "\n".join(
        _render_finding_block(idx, finding, receipts)
        for idx, (finding, receipts) in enumerate(items, start=1)
    )
    if bounded:
        fixed = template.format(round_index=round_index, summary=summary, findings_block="")
        available = CRITIC_SHARED_HANDOFF_MAX_CHARS - len(fixed)
        if len(findings_block) > available:
            compact_blocks = [
                _render_finding_block(idx, finding, receipts, compact=True)
                for idx, (finding, receipts) in enumerate(items, start=1)
            ]
            findings_block = "\n".join(compact_blocks)
            if len(findings_block) > available:
                omission = "{count} finding(s) omitted for handoff budget."
                remaining = available - len(omission.format(count=len(compact_blocks)))
                shown: list[str] = []
                for block in compact_blocks:
                    block_size = len(block) + 1  # Newline before the next block or omission notice.
                    if block_size <= remaining:
                        shown.append(block)
                        remaining -= block_size
                omitted = len(compact_blocks) - len(shown)
                findings_block = "\n".join([*shown, omission.format(count=omitted)])
    return template.format(
        round_index=round_index,
        summary=summary,
        findings_block=findings_block,
    )


def _is_infrastructure_bash_error(result: ToolResult) -> bool:
    if result.status in {"denied", "blocked", "cancelled", "unknown"}:
        return True
    if result.status != "error":
        return False
    data = result.data if isinstance(result.data, dict) else {}
    return bool(data.get("timed_out", False)) or data.get("code") in {
        "COMMAND_TIMEOUT",
        "TERMINAL_EXEC_ERROR",
    }


def _extract_json_object(raw_text: str) -> JSONDict | None:
    text = raw_text.strip()
    if not text:
        return None
    candidates = [text]
    if "```" in text:
        for chunk in text.split("```"):
            stripped = chunk.strip()
            if stripped.startswith("json"):
                stripped = stripped[4:].strip()
            if stripped.startswith("{") and stripped.endswith("}"):
                candidates.insert(0, stripped)
    first = text.find("{")
    last = text.rfind("}")
    if first != -1 and last > first:
        candidates.append(text[first : last + 1])
    for candidate in candidates:
        try:
            loaded = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(loaded, dict):
            return loaded
    return None


@dataclass(frozen=True)
class _ParsedSnapshot:
    inventory_text: str
    roots: list[str]
    files: dict[str, list[Any]]
    complete: bool
    reason: str | None = None
    summary_roots: list[str] = field(default_factory=list)


def _parse_probe_json(raw_json: str, *, return_code: int | None) -> _ParsedSnapshot:
    if return_code != 0:
        return _ParsedSnapshot("", [], {}, False, f"probe_exit_{return_code}")
    try:
        parsed = json.loads(raw_json.strip())
    except ValueError:
        return _ParsedSnapshot("", [], {}, False, "probe_invalid_json")
    if not isinstance(parsed, dict) or not isinstance(parsed.get("files"), dict):
        return _ParsedSnapshot("", [], {}, False, "probe_missing_files")
    roots_raw = parsed.get("roots")
    roots = [str(item) for item in roots_raw] if isinstance(roots_raw, list) else []
    summary_raw = parsed.get("summary_roots")
    summary_roots = [str(item) for item in summary_raw] if isinstance(summary_raw, list) else []
    files = {str(k): list(v) for k, v in parsed["files"].items() if isinstance(v, list)}
    truncated = bool(parsed.get("truncated", False))
    read_errors = int(parsed.get("read_errors", 0) or 0)
    missing_roots = parsed.get("missing_roots")
    has_missing = isinstance(missing_roots, list) and len(missing_roots) > 0
    if not roots:
        return _ParsedSnapshot("", roots, files, False, "probe_empty_roots", summary_roots)
    if truncated:
        return _ParsedSnapshot("", roots, files, False, "probe_truncated", summary_roots)
    if read_errors > 0:
        return _ParsedSnapshot("", roots, files, False, "probe_read_errors", summary_roots)
    if has_missing:
        return _ParsedSnapshot("", roots, files, False, "probe_missing_roots", summary_roots)
    return _ParsedSnapshot("", roots, files, True, None, summary_roots)


def _parse_pre_probe_output(stdout: str, *, return_code: int | None) -> _ParsedSnapshot:
    if _PROBE_SEPARATOR not in stdout:
        lines = [line for line in stdout.strip().splitlines() if line.strip()][:30]
        return _ParsedSnapshot("\n".join(lines), [], {}, False, "probe_missing_separator")
    inv_part, snap_part = stdout.split(_PROBE_SEPARATOR, 1)
    parsed = _parse_probe_json(snap_part, return_code=return_code)
    lines = [line for line in inv_part.strip().splitlines() if line.strip()][:30]
    return _ParsedSnapshot(
        "\n".join(lines),
        parsed.roots,
        parsed.files,
        parsed.complete,
        parsed.reason,
        parsed.summary_roots,
    )


def _diff_snapshots(
    before: dict[str, list[Any]], after: dict[str, list[Any]]
) -> tuple[str, ...]:
    changed: list[str] = []
    all_paths = sorted(set(before) | set(after))
    for path in all_paths:
        if before.get(path) != after.get(path):
            changed.append(path)
            if len(changed) >= 50:
                break
    return tuple(changed)


class FreshContextCriticAgent(Agent):
    """Independent adversarial critic inheriting parent provider/accounting, zero history."""

    _stop_on_denied_tool = False
    _stop_on_repeated_tool_failure = False

    def __init__(
        self,
        parent: Agent,
        registry: ToolRegistry,
        store: SessionStore,
        *,
        identity: str,
        round_index: int,
        deadline: float,
        original_task: str,
        repair_reserve: _ParentRepairReserve,
    ) -> None:
        self.parent = parent
        self.identity = identity
        self.round_index = round_index
        self.deadline = deadline
        finalize_window = min(CRITIC_FINALIZE_MAX_SECONDS, (deadline - monotonic()) / 4)
        self.gather_deadline = deadline - max(0.0, finalize_window)
        self.original_task = original_task
        self.repair_reserve = repair_reserve
        cfg = parent.harness_config
        self.shared = cfg.fresh_context_critic_budget_mode == "shared"
        self._model_cap = None if self.shared else cfg.fresh_context_critic_max_model_calls
        self._tool_cap = None if self.shared else cfg.fresh_context_critic_max_tool_calls
        self._input_cap = None if self.shared else cfg.fresh_context_critic_max_input_tokens_total
        self._output_cap = None if self.shared else cfg.fresh_context_critic_max_output_tokens_total
        self._finalize_input_reserve = 0
        self._finalize_output_reserve = 0
        if self.shared:
            input_left = (
                parent.limits.max_input_tokens_total - parent._input_tokens - repair_reserve.input_tokens
            )
            output_left = (
                parent.limits.max_output_tokens_total - parent._output_tokens - repair_reserve.output_tokens
            )
            self._finalize_input_reserve = max(
                0, min(input_left // 4, 16384 + estimate_tokens(original_task))
            )
            self._finalize_output_reserve = max(
                0, min(output_left // 2, CRITIC_FINALIZE_OUTPUT_RESERVE)
            )
        self._gathering = False
        self._seen_bash: set[str] = set()
        self._stalled_rounds = 0
        self.stop_reason: str | None = None
        self.submitted_args: SubmitCritiqueArgs | None = None
        self._auditor = PrefixCacheAuditor()
        self._scope = ChildRequestScope(
            identity=identity,
            deadline=deadline,
            context_rates=deque(maxlen=6),
            finalizing=False,
            purpose="fresh_critic",
            phase="audit",
            round_index=round_index,
            cache_auditor=self._auditor,
            reserved_model_calls=repair_reserve.model_calls,
            reserved_input_tokens=repair_reserve.input_tokens,
            reserved_output_tokens=repair_reserve.output_tokens,
        )
        p_harness = parent.harness_config
        self.anti_anchoring = bool(p_harness.fresh_context_critic_anti_anchoring)
        super().__init__(
            parent.provider,
            registry,
            store=store,
            on_event=self.trace,
            max_output_tokens=parent.max_output_tokens,
            enforce_run_budget=False,  # Shared parent limits + critic caps enforced explicitly below.
            context_config=parent.context_config,
            adaptive_round_retention=parent.adaptive_round_retention,
            project_context=False,
            capture_host_changes=False,
            enable_web_search=False,
            harness_config=terminal_minimal_harness(
                calibrated_context_budget=p_harness.calibrated_context_budget,
                sticky_context_checkpoint=p_harness.sticky_context_checkpoint,
                protect_fresh_tool_output=p_harness.protect_fresh_tool_output,
                smart_tool_truncation=p_harness.smart_tool_truncation,
                parallel_read_tools=p_harness.parallel_read_tools,
                stream_repetition_detection=p_harness.stream_repetition_detection,
                stream_repetition_max_retries=p_harness.stream_repetition_max_retries,
                task_plan_tool=False,
                terminal_verification_gate=False,
                wall_clock_convergence_reminder=False,
                fresh_context_critic=False,
                fresh_context_critic_anti_anchoring=False,
                completion_evidence_reminder=False,
            ),
            system_prompt=resolve_critic_system_prompt(anti_anchoring=self.anti_anchoring),
        )
        self._scope.context_rates = self._context_rates

    async def trace(self, event: AgentEvent) -> None:
        if event.type in {"tool.started", "tool.completed"}:
            payload = event.payload
            extra: JSONDict = {}
            if event.type == "tool.completed":
                data = payload.get("data")
                exit_code = data.get("exit_code") if isinstance(data, dict) else None
                extra = {
                    "duration_ms": payload.get("duration_ms"),
                    "exit_code": exit_code,
                }
            await self.parent._emit(
                "critic.tool",
                {
                    "purpose": "fresh_critic",
                    "scope_id": self.identity,
                    "critic_id": self.identity,
                    "critic_round": self.round_index,
                    "event": event.type,
                    "tool_name": payload.get("tool_name", payload.get("tool")),
                    "operation_id": payload.get("operation_id"),
                    "call_id": payload.get("call_id"),
                    "status": payload.get("status"),
                    **extra,
                },
            )
        elif event.type == "context.compacted":
            self._scope.compacted_since_last_audit = True
            await self.parent._emit(
                "critic.compacted",
                {
                    "purpose": "fresh_critic",
                    "scope_id": self.identity,
                    "critic_id": self.identity,
                    "critic_round": self.round_index,
                    **event.payload,
                },
            )

    @property
    def bash_tool_calls(self) -> int:
        return sum(1 for r in self.results if r.tool_name == "bash")

    def _effective_deadline(self) -> float:
        return self.gather_deadline if self._gathering else self.deadline

    def _remaining(self) -> float:
        left = self._effective_deadline() - monotonic()
        if left <= 0:
            raise BudgetExceeded("critic_gather_deadline" if self._gathering else "critic_wall_seconds")
        return left

    def _time_exhausted(self) -> bool:
        return monotonic() >= self._effective_deadline()

    def _parent_tools_exhausted(self) -> bool:
        parent = self.parent
        if not parent.enforce_run_budget:
            return False
        available = (
            parent.limits.max_tool_calls
            - parent._tool_calls
            - parent._completion_attempts
            - self.repair_reserve.tool_calls
        )
        return self._tool_calls >= available

    def _tools_exhausted(self) -> bool:
        return (
            self._parent_tools_exhausted()
            or (self._tool_cap is not None and self._tool_calls >= self._tool_cap)
        )

    def _model_calls_available(self, *, reserve_for_finalize: bool) -> bool:
        parent = self.parent
        needed = 2 if reserve_for_finalize else 1
        if self._model_cap is not None and self._model_calls + needed > self._model_cap:
            return False
        if parent.enforce_run_budget and parent.limits.max_model_calls is not None:
            parent_avail = (
                parent.limits.max_model_calls - parent._model_calls - self.repair_reserve.model_calls
            )
            if parent_avail < needed:
                return False
        return True

    def _output_limit(self) -> int:
        parent = self.parent
        cap = self.max_output_tokens
        if self._output_cap is not None:
            cap = min(cap, self._output_cap - self._output_tokens - self._local_finalize_output_reserve())
        if parent.enforce_run_budget:
            parent_left = (
                parent.limits.max_output_tokens_total
                - parent._output_tokens
                - self.repair_reserve.output_tokens
                - (self._finalize_output_reserve if self._gathering else 0)
            )
            cap = min(cap, parent_left)
        return cap

    def _local_finalize_output_reserve(self) -> int:
        if (
            self._gathering and self._output_cap is not None
            and self._output_cap >= 2 * CRITIC_FINALIZE_OUTPUT_RESERVE
        ):
            return CRITIC_FINALIZE_OUTPUT_RESERVE
        return 0

    async def _request_model(
        self,
        initial_request: ModelRequest,
        input_size: ContextSize,
        *,
        exploration: ChildRequestScope | None = None,
    ) -> AssistantReply:
        parent = self.parent
        if not self._model_calls_available(reserve_for_finalize=self._gathering):
            raise BudgetExceeded("critic_max_model_calls")
        if self._gathering and self._tools_exhausted():
            raise BudgetExceeded("critic_max_tool_calls")
        if self._input_cap is not None and self._input_tokens + input_size.tokens > self._input_cap:
            raise BudgetExceeded("critic_max_input_tokens_total")
        reserve_input = self.repair_reserve.input_tokens + (
            self._finalize_input_reserve if self._gathering else 0
        )
        if parent.enforce_run_budget and (
            parent._input_tokens + input_size.tokens
            > parent.limits.max_input_tokens_total - reserve_input
        ):
            raise BudgetExceeded("parent_reserve_input_tokens")

        effective_deadline = self._effective_deadline()
        self._remaining()
        out_cap = self._output_limit()
        if out_cap <= 0:
            raise BudgetExceeded("critic_max_output_tokens_total")

        self._scope.deadline = effective_deadline
        self._scope.finalizing = not self._gathering
        self._scope.phase = "audit" if self._gathering else "finalize"
        reserve_calls = int(self._gathering)
        self._scope.reserved_model_calls = self.repair_reserve.model_calls + reserve_calls
        self._scope.reserved_input_tokens = reserve_input
        self._scope.reserved_output_tokens = self.repair_reserve.output_tokens + (
            self._finalize_output_reserve if self._gathering else 0
        )
        self._scope.max_model_calls = (
            None if self._model_cap is None else self._model_cap - reserve_calls
        )
        self._scope.max_input_tokens_total = self._input_cap
        self._scope.max_output_tokens_total = (
            None if self._output_cap is None else self._output_cap - self._local_finalize_output_reserve()
        )
        checked_initial = replace(
            initial_request,
            max_output_tokens=min(initial_request.max_output_tokens, out_cap),
        )
        # Re-check via child-adjusted _checked_request logic.
        window = self.provider.capabilities().context_window_tokens
        if window is None or input_size.tokens + checked_initial.max_output_tokens > window:
            raise BudgetExceeded("context_window_tokens (estimated)")

        prev_calls = self._scope.model_calls
        prev_in = self._scope.input_tokens
        prev_out = self._scope.output_tokens
        try:
            return await parent._request_model(checked_initial, input_size, exploration=self._scope)
        finally:
            self._model_calls += self._scope.model_calls - prev_calls
            self._input_tokens += self._scope.input_tokens - prev_in
            self._output_tokens += self._scope.output_tokens - prev_out

    async def _observe_tool(
        self, call: ToolCall, result: ToolResult, stop: tuple[RunStatus, str] | None
    ) -> tuple[RunStatus, str] | None:
        stop = await super()._observe_tool(call, result, stop)
        if self.submitted_args is not None and stop is None:
            return ("completed", "critique submitted")
        if (
            stop is None
            and isinstance(result.data, dict)
            and result.data.get("code") == "CRITIC_GATHER_DEADLINE"
        ):
            return ("budget_exceeded", "critic_gather_deadline")
        return stop

    async def _tools(
        self, reply: AssistantReply, initial_stop: tuple[RunStatus, str] | None = None
    ) -> tuple[RunStatus, str] | None:
        start = len(self.results)
        stop = await super()._tools(reply, initial_stop)
        if stop is not None:
            return stop
        if self.submitted_args is not None:
            return ("completed", "critique submitted")

        round_results = self.results[start:]
        bash_calls = [c for c in reply.tool_calls if c.name == "bash"]
        bash_results = [r for r in round_results if r.tool_name == "bash"]
        if not bash_calls:
            return None

        signatures = {
            json.dumps(
                self.registry.normalized_arguments(c.name, stable_arguments(c.arguments_json)),
                sort_keys=True,
            )
            for c in bash_calls
        }
        repeated = signatures <= self._seen_bash
        infra_failed = bool(bash_results) and all(_is_infrastructure_bash_error(r) for r in bash_results)
        self._seen_bash.update(signatures)
        self._stalled_rounds = self._stalled_rounds + 1 if repeated or infra_failed else 0
        if self._stalled_rounds >= self.parent.harness_config.fresh_context_critic_stall_rounds:
            return "budget_exceeded", "stalled"
        return None

    async def _drive(self) -> tuple[RunStatus, str, str]:
        self._gathering = True
        draft = ""
        try:
            status, reason, text = await super()._drive()
            if self.submitted_args is not None:
                return status, reason, text
            draft = text.strip()
            if status == "cancelled":
                return status, reason, text
            if reason == "stalled":
                self.stop_reason = "stalled"
            elif status == "budget_exceeded" or self._time_exhausted():
                self.stop_reason = reason or "budget_exceeded"
            else:
                self.stop_reason = "critic_incomplete_without_submit"
        except ContextBudgetExceeded:
            self.stop_reason = "context_window"
        except BudgetExceeded as exc:
            self.stop_reason = str(exc) or "budget_exceeded"
        finally:
            if self.stop_reason and (
                self._time_exhausted() or self.stop_reason.startswith("max_wall_seconds")
            ):
                self.stop_reason = "critic_gather_deadline"
            self._gathering = False

        fallback = await self._finalize(self.stop_reason, draft=draft)
        return self._completion("completed", self.stop_reason, fallback)

    async def _finalize(self, stop_reason: str, *, draft: str = "") -> str:
        """One text-only fallback synthesis exposing bash `[call_id=...]` receipts."""
        bash_obs = [r for r in self.results if _is_usable_bash_receipt(r)]
        if not bash_obs or self.parent._cancel_requested:
            return ""
        if not self._model_calls_available(reserve_for_finalize=False):
            return ""
        if self._time_exhausted():
            return ""
        out_cap = self._output_limit()
        window = self.provider.capabilities().context_window_tokens
        if window is None or out_cap <= 0:
            return ""
        finalize_output = min(out_cap, CRITIC_FINALIZE_OUTPUT_RESERVE)
        input_limit = window - finalize_output
        if self._input_cap is not None:
            input_limit = min(input_limit, self._input_cap - self._input_tokens)
        if self.parent.enforce_run_budget:
            input_limit = min(
                input_limit,
                self.parent.limits.max_input_tokens_total
                - self.parent._input_tokens
                - self.repair_reserve.input_tokens,
            )
        if input_limit <= 0:
            return ""

        formatted: list[str] = []
        for res in bash_obs:
            data = res.data if isinstance(res.data, dict) else {}
            cmd = _truncate(str(data.get("command", "")), 200)
            out = str(data.get("stdout", ""))
            err = str(data.get("stderr", ""))
            formatted.append(
                f"[call_id={res.call_id}] exit_code={data.get('exit_code')} "
                f"timed_out={bool(data.get('timed_out', False))} cmd=`{cmd}`\n"
                f"{out}\n{err}".strip()
            )

        instruction = Message(
            "system",
            "Synthesize your adversarial audit from the provided public requirements and recorded "
            "container observations ONLY. Reply with ONE strict JSON object matching SubmitCritiqueArgs schema: "
            '{"status":"pass"|"fail","summary":str,"findings":[{"id":str,"severity":"blocking"|"warning",'
            '"requirement":str,"expected":str,"observed_excerpt":str,"observed_exit_code":int|null,"location":str,'
            '"minimal_fix_direction":str,"evidence_call_ids":[str]}],"verified_requirements":[str],"unverified_risks":[str]}. '
            "Each blocking finding MUST cite an exact `[call_id=...]` and matching excerpt from that receipt; "
            "if receipts lack a cited design constraint or cannot confirm input applicability, record it in `unverified_risks`.\n\n"
            f"{resolve_critic_verdict_rules(anti_anchoring=self.anti_anchoring)}",
        )
        for count, width in ((24, 3000), (12, 1500), (6, 800), (3, 400)):
            head = max(1, count // 2)
            selected = formatted[:head] + formatted[max(head, len(formatted) - head) :]
            obs_text = "\n\n".join(_truncate(item, width) for item in selected)
            draft_note = f"\nPartial draft:\n{_truncate(draft, 2000)}" if draft else ""
            prompt = Message(
                "user",
                f"Public Task Requirements (verbatim):\n{self.original_task}\n\n"
                f"Audit interrupted ({stop_reason}). Recorded bash receipts:\n{obs_text}{draft_note}",
            )
            request = ModelRequest(
                messages=(instruction, prompt),
                tools=(),
                max_output_tokens=finalize_output,
                disable_thinking=True,
            )
            size = ContextSize(estimate_tokens([m.recorded() for m in request.messages]))
            if size.tokens > input_limit:
                continue
            self._auditor.reset()
            await self.parent._emit(
                "critic.context_reset",
                {
                    "purpose": "fresh_critic", "scope_id": self.identity, "critic_id": self.identity,
                    "critic_round": self.round_index, "critic_phase": "finalize", "reason": stop_reason,
                },
            )
            try:
                reply = await self._request_model(request, size)
                return reply.text.strip() if not reply.tool_calls else ""
            except (BudgetExceeded, ProviderError):
                return ""
        return ""


def _register_critic_tools(
    agent: FreshContextCriticAgent,
    executor: TerminalExecutor,
    *,
    scratch_dir: str,
) -> None:
    critic_env = {
        "TMPDIR": scratch_dir,
        "SW_CRITIC_SCRATCH": scratch_dir,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPYCACHEPREFIX": f"{scratch_dir}/pycache",
    }
    register_terminal_tools(
        agent.registry,
        executor,
        default_env=critic_env,
        description=CRITIC_BASH_DESCRIPTION,
        remaining_seconds=lambda: agent.gather_deadline - monotonic(),
    )

    async def prepare_submit(args: SubmitCritiqueArgs, ctx: ToolContext) -> PreparedTool:
        verify_warnings = (
            agent.parent.harness_config.fresh_context_critic_handoff_policy == "verified_warnings"
        )
        valid, reason, usable = _validate_critique_receipts(
            args, agent.results, verify_warnings=verify_warnings
        )
        if not valid:
            raise ToolError(
                "INVALID_CRITIQUE",
                f"{reason} Valid executed bash call_id(s): {sorted(usable)}.",
            )

        async def execute() -> JSONDict:
            agent.submitted_args = args
            return {
                "status": "ok",
                "content": f"Critique accepted (status={args.status}, findings={len(args.findings)}).",
                "data": {"accepted": True, "critique_status": args.status},
            }

        return PreparedTool({"critique_status": args.status}, execute)

    agent.registry.register(
        "submit_critique",
        "Submit the final verified adversarial audit verdict after running independent bash checks.",
        SubmitCritiqueArgs,
        prepare_submit,
        read_only=False,
    )


async def _parent_repair_reserve(parent: Agent) -> _ParentRepairReserve:
    cfg = parent.harness_config
    if not parent.enforce_run_budget or cfg.fresh_context_critic_mode == "shadow":
        return _ParentRepairReserve()
    input_tokens = PARENT_RESERVE_INPUT_TOKENS
    output_tokens = PARENT_RESERVE_OUTPUT_TOKENS
    if cfg.fresh_context_critic_budget_mode == "shared":
        # Estimate the projected parent context before adding the full handoff allowance.
        # Previewing with a large message could force earlier compaction and undercount.
        request, projection = await parent._prepare_context(
            tuple(parent.registry.schemas()),
            preview_message=Message("user", ""),
        )
        handoff = Message("user", "\0" * CRITIC_SHARED_HANDOFF_MAX_CHARS)
        handoff_tokens = math.ceil(
            estimate_tokens(handoff.recorded()) * max(1.0, projection.size.factor)
        )
        input_tokens = projection.size.tokens + handoff_tokens
        output_tokens = max(output_tokens, request.max_output_tokens)
    return _ParentRepairReserve(
        PARENT_RESERVE_WALL_SECONDS, PARENT_RESERVE_MODEL_CALLS, PARENT_RESERVE_TOOL_CALLS,
        input_tokens, output_tokens,
    )


def _critic_work_deadline(parent: Agent, reserve: _ParentRepairReserve, started: float) -> float:
    cfg = parent.harness_config
    deadline = (
        float("inf") if cfg.fresh_context_critic_budget_mode == "shared"
        else started + cfg.fresh_context_critic_timeout_seconds
    )
    if parent.enforce_run_budget:
        parent_deadline = (
            parent._start + parent.limits.max_wall_seconds - reserve.wall_seconds
            - CRITIC_CLEANUP_GRACE_SECONDS - CRITIC_PROBE_TIMEOUT_SECONDS - CRITIC_PROBE_WAIT_GRACE_SECONDS
        )
        deadline = min(deadline, parent_deadline)
    return deadline


def _check_launch_admission(parent: Agent, reserve: _ParentRepairReserve, deadline: float) -> str | None:
    if parent.harness_config.fresh_context_critic_budget_mode == "shared" and not parent.enforce_run_budget:
        return "shared_budget_requires_enforced_parent"
    if not parent.enforce_run_budget:
        return None
    if deadline - monotonic() < CRITIC_MIN_WALL_SECONDS:
        return "insufficient_wall_seconds"
    if parent.limits.max_model_calls is not None:
        model_left = (
            parent.limits.max_model_calls - parent._model_calls - reserve.model_calls
        )
        if model_left < 2:
            return "insufficient_model_calls"
    tool_left = (
        parent.limits.max_tool_calls
        - parent._tool_calls
        - parent._completion_attempts
        - reserve.tool_calls
    )
    if tool_left < 1:
        return "insufficient_tool_calls"
    if (
        parent.limits.max_input_tokens_total - parent._input_tokens - reserve.input_tokens
        <= 1024
    ):
        return "insufficient_input_tokens"
    if (
        parent.limits.max_output_tokens_total - parent._output_tokens - reserve.output_tokens
        <= 512
    ):
        return "insufficient_output_tokens"
    return None


def _build_verdict_from_fallback(
    *,
    raw_text: str,
    results: list[ToolResult],
    stop_reason: str,
    model_calls: int,
    tool_calls: int,
    bash_calls: int,
    input_tokens: int,
    cached_input_tokens: int,
    output_tokens: int,
    wall_seconds: float,
    mode: Literal["active", "shadow"],
) -> tuple[CriticVerdict, dict[str, ToolResult]]:
    usable = {r.call_id: r for r in results if _is_usable_bash_receipt(r)}
    obj = _extract_json_object(raw_text)
    if obj is not None:
        try:
            parsed = SubmitCritiqueArgs.model_validate(obj)
        except Exception:
            parsed = None
        if parsed is not None:
            valid, _reason, _ = _validate_critique_receipts(parsed, results)
            if valid:
                return _verdict_from_args(
                    parsed,
                    stop_reason=f"fallback_verified:{stop_reason}",
                    model_calls=model_calls,
                    tool_calls=tool_calls,
                    bash_calls=bash_calls,
                    input_tokens=input_tokens,
                    cached_input_tokens=cached_input_tokens,
                    output_tokens=output_tokens,
                    wall_seconds=wall_seconds,
                    mode=mode,
                ), usable
    return (
        CriticVerdict(
            status="inconclusive",
            summary=f"Critic ended without a receipt-verified verdict ({stop_reason}).",
            findings=(),
            verified_requirements=(),
            unverified_risks=(),
            stop_reason=stop_reason,
            model_calls=model_calls,
            tool_calls=tool_calls,
            bash_tool_calls=bash_calls,
            input_tokens=input_tokens,
            cached_input_tokens=cached_input_tokens,
            output_tokens=output_tokens,
            wall_seconds=wall_seconds,
            mode=mode,
        ),
        usable,
    )


def _verdict_from_args(
    args: SubmitCritiqueArgs,
    *,
    stop_reason: str,
    model_calls: int,
    tool_calls: int,
    bash_calls: int,
    input_tokens: int,
    cached_input_tokens: int,
    output_tokens: int,
    wall_seconds: float,
    mode: Literal["active", "shadow"],
) -> CriticVerdict:
    findings = tuple(
        CriticFinding(
            id=item.id,
            severity=item.severity,
            requirement=item.requirement,
            expected=item.expected,
            observed_excerpt=item.observed_excerpt,
            observed_exit_code=item.observed_exit_code,
            location=item.location,
            minimal_fix_direction=item.minimal_fix_direction,
            evidence_call_ids=tuple(item.evidence_call_ids),
        )
        for item in args.findings
    )
    return CriticVerdict(
        status=args.status,
        summary=args.summary,
        findings=findings,
        verified_requirements=tuple(args.verified_requirements),
        unverified_risks=tuple(args.unverified_risks),
        stop_reason=stop_reason,
        model_calls=model_calls,
        tool_calls=tool_calls,
        bash_tool_calls=bash_calls,
        input_tokens=input_tokens,
        cached_input_tokens=cached_input_tokens,
        output_tokens=output_tokens,
        wall_seconds=wall_seconds,
        mode=mode,
    )


def _with_audit_metadata(
    verdict: CriticVerdict,
    *,
    audit_status: WorkspaceAuditStatus,
    mutated: bool | None,
    paths: tuple[str, ...],
    snapshot_sha256: str | None,
    cleanup_ok: bool,
) -> CriticVerdict:
    return CriticVerdict(
        status=verdict.status,
        summary=verdict.summary,
        findings=verdict.findings,
        verified_requirements=verdict.verified_requirements,
        unverified_risks=verdict.unverified_risks,
        stop_reason=verdict.stop_reason,
        model_calls=verdict.model_calls,
        tool_calls=verdict.tool_calls,
        bash_tool_calls=verdict.bash_tool_calls,
        input_tokens=verdict.input_tokens,
        cached_input_tokens=verdict.cached_input_tokens,
        output_tokens=verdict.output_tokens,
        wall_seconds=verdict.wall_seconds,
        workspace_audit_status=audit_status,
        workspace_mutated=mutated,
        mutated_paths=paths,
        candidate_snapshot_sha256=snapshot_sha256,
        cleanup_ok=cleanup_ok,
        mode=verdict.mode,
    )


async def _exec_bounded(
    executor: TerminalExecutor, command: str, *, timeout_sec: int = 10
) -> tuple[int | None, str]:
    try:
        raw = await asyncio.wait_for(
            executor.exec(command, timeout_sec=timeout_sec),
            timeout=timeout_sec + CRITIC_PROBE_WAIT_GRACE_SECONDS,
        )
        stdout = getattr(raw, "stdout", None)
        rc = getattr(raw, "return_code", None)
        if rc is None:
            rc = getattr(raw, "exit_code", 0)
        return (int(rc) if rc is not None else 0), ("" if stdout is None else str(stdout))
    except asyncio.CancelledError:
        raise
    except Exception:
        return None, ""


async def _verify_cleanup_exec(executor: TerminalExecutor, command: str) -> None:
    rc, _ = await _exec_bounded(executor, command, timeout_sec=10)
    if rc != 0:
        raise RuntimeError(f"scratch cleanup failed with return_code={rc}")


async def run_fresh_context_critic(
    parent: Agent,
    executor: TerminalExecutor,
    *,
    logs_dir: Path,
    round_index: int,
    prior_findings: tuple[JSONDict, ...],
) -> CriticHandoff:
    """Execute one zero-history Fresh-Context Adversarial Critic round."""
    cfg = parent.harness_config
    mode = cfg.fresh_context_critic_mode
    budget_mode = cfg.fresh_context_critic_budget_mode
    handoff_policy: FreshContextCriticHandoffPolicy = cfg.fresh_context_critic_handoff_policy
    critic_id = f"critic_r{round_index}_{uuid4().hex[:8]}"
    scratch_dir = f"/tmp/.sw_critic_{uuid4().hex[:12]}"

    original_task = next((m.content for m in parent.messages if m.role == "user"), "")
    started = monotonic()
    repair_reserve = _ParentRepairReserve()
    try:
        if original_task.strip():
            repair_reserve = await _parent_repair_reserve(parent)
        deadline = _critic_work_deadline(parent, repair_reserve, started)
        skip_reason = (
            _check_launch_admission(parent, repair_reserve, deadline)
            if original_task.strip() else "missing_original_task"
        )
    except (BudgetExceeded, ContextBudgetExceeded):
        skip_reason = "insufficient_parent_handoff_context"
        deadline = started
    if skip_reason is not None:
        await parent._emit(
            "critic.skipped",
            {
                "purpose": "fresh_critic",
                "scope_id": critic_id,
                "critic_id": critic_id,
                "critic_round": round_index,
                "mode": mode,
                "budget_mode": budget_mode,
                "reason": skip_reason,
            },
        )
        return CriticHandoff(
            status="skipped",
            summary=f"Skipped critic round {round_index}: {skip_reason}",
            metadata={"critic_id": critic_id, "round": round_index, "mode": mode, "budget_mode": budget_mode},
        )

    await parent._emit(
        "critic.started",
        {
            "purpose": "fresh_critic",
            "scope_id": critic_id,
            "critic_id": critic_id,
            "critic_round": round_index,
            "mode": mode,
            "budget_mode": budget_mode,
        },
    )

    critic_store_dir = logs_dir / f"critic_r{round_index}_{critic_id}"
    critic_store_dir.mkdir(parents=True, exist_ok=True)

    engine = PolicyEngine(
        "benchmark",
        workspace=parent.store.workspace,
        allow_terminal_container=True,
        allow_submit_critique=True,
    )
    command_cap = 300 if budget_mode == "shared" else min(300, cfg.fresh_context_critic_timeout_seconds)
    exec_cfg = ExecutionConfig(
        default_timeout_seconds=min(60, command_cap), max_timeout_seconds=command_cap
    )
    cancelled = False
    cleanup_interrupted = False
    cleanup_ok = False
    cleanup_error: str | None = None
    outcome_text = ""
    critic: FreshContextCriticAgent | None = None
    pre_snap = _ParsedSnapshot("", [], {}, False, "not_run")
    snapshot_sha256: str | None = None

    try:
        pre_rc, pre_stdout = await _exec_bounded(
            executor,
            f"mkdir -p {shlex.quote(scratch_dir)} {shlex.quote(scratch_dir + '/pycache')}\n"
            + _CONTAINER_PRE_PROBE_SCRIPT,
            timeout_sec=max(1, min(CRITIC_PROBE_TIMEOUT_SECONDS, int(deadline - monotonic()) - 8)),
        )
        pre_snap = _parse_pre_probe_output(pre_stdout, return_code=pre_rc)
        if pre_snap.complete:
            snapshot_sha256 = hashlib.sha256(
                json.dumps(pre_snap.files, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()

        task_parts = [
            f"Public Task Requirements (verbatim):\n{original_task}",
            f"Mechanical Container Workspace Inventory (uninterpreted):\n{pre_snap.inventory_text or '(unavailable)'}",
            f"Scratch directory for verification scripts ONLY: {scratch_dir}",
        ]
        if prior_findings:
            task_parts.append(
                "Previously reported blocking findings to re-verify on the current deliverable:\n"
                + json.dumps(list(prior_findings), ensure_ascii=False, indent=2)
            )
        critic_prompt = "\n\n---\n\n".join(task_parts)

        with SessionStore(parent.store.workspace, data_dir=critic_store_dir) as critic_store:
            registry = ToolRegistry(
                parent.store.workspace,
                engine,
                execution=exec_cfg,
                artifacts_dir=critic_store.artifacts_dir,
                builtins=False,
                command_boundary=f"harbor-critic:{type(executor).__name__}",
                harness=terminal_minimal_harness(),
            )
            critic = FreshContextCriticAgent(
                parent,
                registry,
                critic_store,
                identity=critic_id,
                round_index=round_index,
                deadline=deadline,
                original_task=original_task,
                repair_reserve=repair_reserve,
            )
            _register_critic_tools(critic, executor, scratch_dir=scratch_dir)
            await parent._emit(
                "critic.capability_snapshot",
                {
                    "critic_round": round_index,
                    "capability_snapshot": build_capability_snapshot(
                        registry,
                        AppConfig(execution=exec_cfg, harness=cfg),
                        entrypoint="harbor",
                        provenance={"source_kind": "harbor_settings"},
                        execution_backend="harbor",
                        critic=True,
                    ),
                },
            )
            outcome = await critic.run(critic_prompt)
            if outcome.run_status == "cancelled":
                raise asyncio.CancelledError(outcome.reason or "critic cancelled")
            outcome_text = outcome.final_text
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        if critic is not None:
            parent._tool_calls += critic._tool_calls
        cleanup_cmd = f"rm -rf {shlex.quote(scratch_dir)}"
        try:
            cleanup_interrupted = await finish_cleanup(
                _verify_cleanup_exec(executor, cleanup_cmd),
                grace_seconds=CRITIC_CLEANUP_GRACE_SECONDS,
            )
            cleanup_ok = True
        except TimeoutError:
            cleanup_error = "cleanup_grace_timeout"
        except asyncio.CancelledError:
            cleanup_error = "cleanup_cancelled"
            cleanup_interrupted = True
        except Exception as exc:
            cleanup_error = f"{type(exc).__name__}: {exc}"

        if not cleanup_ok:
            parent.store.append_event(
                "critic.cleanup_failed",
                {
                    "purpose": "fresh_critic",
                    "scope_id": critic_id,
                    "critic_id": critic_id,
                    "critic_round": round_index,
                    "error": cleanup_error or "cleanup_failed",
                },
            )
        if cancelled or cleanup_interrupted:
            parent.store.append_event(
                "critic.cancelled",
                {
                    "purpose": "fresh_critic",
                    "scope_id": critic_id,
                    "critic_id": critic_id,
                    "critic_round": round_index,
                    "mode": mode,
                    "budget_mode": budget_mode,
                    "cleanup_ok": cleanup_ok,
                    "cleanup_error": cleanup_error,
                    "comparison_valid": False,
                },
            )

    if cleanup_interrupted:
        raise asyncio.CancelledError("user cancelled during critic cleanup")

    assert critic is not None
    audit_status: WorkspaceAuditStatus = "unverified"
    mutated: bool | None = None
    mutated_paths: tuple[str, ...] = ()
    audit_reason: str | None = pre_snap.reason
    if pre_snap.complete:
        try:
            post_rc, post_stdout = await _exec_bounded(
                executor,
                _build_post_probe_script(pre_snap.roots, pre_snap.summary_roots),
                timeout_sec=CRITIC_PROBE_TIMEOUT_SECONDS,
            )
        except asyncio.CancelledError:
            parent.store.append_event(
                "critic.cancelled",
                {
                    "purpose": "fresh_critic",
                    "scope_id": critic_id,
                    "critic_id": critic_id,
                    "critic_round": round_index,
                    "mode": mode,
                    "budget_mode": budget_mode,
                    "phase": "post_probe",
                    "cleanup_ok": cleanup_ok,
                    "cleanup_error": cleanup_error,
                    "comparison_valid": False,
                },
            )
            raise
        post_snap = _parse_probe_json(post_stdout, return_code=post_rc)
        if post_snap.complete:
            mutated_paths = _diff_snapshots(pre_snap.files, post_snap.files)
            if mutated_paths:
                audit_status = "mutated"
                mutated = True
                audit_reason = "workspace_files_changed"
            else:
                audit_status = "unchanged"
                mutated = False
                audit_reason = None
        else:
            audit_reason = post_snap.reason

    if audit_status == "mutated":
        await parent._emit(
            "critic.workspace_mutated",
            {
                "purpose": "fresh_critic",
                "scope_id": critic_id,
                "critic_id": critic_id,
                "critic_round": round_index,
                "mutated_paths": list(mutated_paths),
            },
        )
    elif audit_status == "unverified":
        await parent._emit(
            "critic.audit_unverified",
            {
                "purpose": "fresh_critic",
                "scope_id": critic_id,
                "critic_id": critic_id,
                "critic_round": round_index,
                "reason": audit_reason or "unknown",
            },
        )

    wall_seconds = round(monotonic() - started, 3)
    scope = critic._scope
    if critic.submitted_args is not None:
        usable_receipts = {r.call_id: r for r in critic.results if _is_usable_bash_receipt(r)}
        verdict = _verdict_from_args(
            critic.submitted_args,
            stop_reason="submit_critique",
            model_calls=scope.model_calls,
            tool_calls=critic._tool_calls,
            bash_calls=critic.bash_tool_calls,
            input_tokens=scope.input_tokens,
            cached_input_tokens=scope.cached_input_tokens,
            output_tokens=scope.output_tokens,
            wall_seconds=wall_seconds,
            mode=mode,
        )
    else:
        verdict, usable_receipts = _build_verdict_from_fallback(
            raw_text=outcome_text,
            results=critic.results,
            stop_reason=critic.stop_reason or "incomplete",
            model_calls=scope.model_calls,
            tool_calls=critic._tool_calls,
            bash_calls=critic.bash_tool_calls,
            input_tokens=scope.input_tokens,
            cached_input_tokens=scope.cached_input_tokens,
            output_tokens=scope.output_tokens,
            wall_seconds=wall_seconds,
            mode=mode,
        )

    verdict = _with_audit_metadata(
        verdict,
        audit_status=audit_status,
        mutated=mutated,
        paths=mutated_paths,
        snapshot_sha256=snapshot_sha256,
        cleanup_ok=cleanup_ok,
    )
    comparison_valid = audit_status == "unchanged" and cleanup_ok
    blocking_items: list[tuple[CriticFinding, tuple[str, ...]]] = []
    verified_warning_items: list[tuple[CriticFinding, tuple[str, ...]]] = []
    warning_count = 0
    dropped_unverified_warnings = 0
    for item in verdict.findings:
        if item.severity == "blocking":
            ok, matched, _ = _verify_finding_receipts(
                item, usable_receipts, reject_unknown_ids=False
            )
            if ok:
                blocking_items.append((item, matched))
        elif item.severity == "warning":
            warning_count += 1
            ok, matched, _ = _verify_finding_receipts(
                item, usable_receipts, reject_unknown_ids=False
            )
            if ok:
                verified_warning_items.append((item, matched))
            else:
                dropped_unverified_warnings += 1

    handoff_reason: Literal["blocking_findings", "verified_warnings"] | None = None
    if mode == "active":
        if verdict.status == "fail":
            handoff_reason = "blocking_findings"
        elif (
            verdict.status == "pass"
            and handoff_policy == "verified_warnings"
            and verified_warning_items
        ):
            handoff_reason = "verified_warnings"

    handoff_blocked_reason: str | None = None
    if handoff_reason is not None and not comparison_valid:
        handoff_blocked_reason = (
            "workspace_mutated"
            if audit_status == "mutated"
            else "cleanup_failed"
            if not cleanup_ok
            else "workspace_audit_unverified"
        )
    handoff_triggered = handoff_reason is not None and handoff_blocked_reason is None

    blocking_count = sum(1 for item in verdict.findings if item.severity == "blocking")
    serialized_findings = [asdict(item) for item in verdict.findings]
    completed_payload: JSONDict = {
        "purpose": "fresh_critic",
        "scope_id": critic_id,
        "critic_id": critic_id,
        "critic_round": round_index,
        "mode": mode,
        "budget_mode": budget_mode,
        "handoff_policy": handoff_policy,
        "handoff_triggered": handoff_triggered,
        "handoff_reason": handoff_reason,
        "status": verdict.status,
        "summary": verdict.summary,
        "blocking_findings": blocking_count,
        "warning_findings": warning_count,
        "verified_warning_findings": len(verified_warning_items),
        "dropped_unverified_warnings": dropped_unverified_warnings,
        "findings": serialized_findings,
        "stop_reason": verdict.stop_reason,
        "model_calls": verdict.model_calls,
        "tool_calls": verdict.tool_calls,
        "bash_tool_calls": verdict.bash_tool_calls,
        "input_tokens": verdict.input_tokens,
        "cached_input_tokens": verdict.cached_input_tokens,
        "output_tokens": verdict.output_tokens,
        "wall_seconds": verdict.wall_seconds,
        "workspace_audit_status": audit_status,
        "workspace_audit_reason": audit_reason,
        "workspace_mutated": mutated,
        "mutated_paths": list(mutated_paths),
        "candidate_snapshot_sha256": snapshot_sha256,
        "cleanup_ok": cleanup_ok,
        "comparison_valid": comparison_valid,
        "handoff_blocked_reason": handoff_blocked_reason,
        "critic_store_relpath": critic_store_dir.name,
    }
    await parent._emit("critic.completed", completed_payload)

    meta: JSONDict = {
        "critic_id": critic_id,
        "mode": mode,
        "budget_mode": budget_mode,
        "handoff_policy": handoff_policy,
        "handoff_triggered": handoff_triggered,
        "handoff_reason": handoff_reason,
        "status": verdict.status,
        "findings": serialized_findings,
        "blocking_findings": blocking_count,
        "warning_findings": warning_count,
        "verified_warning_findings": len(verified_warning_items),
        "dropped_unverified_warnings": dropped_unverified_warnings,
        "candidate_snapshot_sha256": snapshot_sha256,
        "workspace_audit_status": audit_status,
        "cleanup_ok": cleanup_ok,
        "comparison_valid": comparison_valid,
    }
    if mode == "shadow":
        shadow_status: Literal["pass", "inconclusive"] = (
            "pass" if verdict.status == "pass" else "inconclusive"
        )
        return CriticHandoff(
            status=shadow_status,
            handoff_message=None,
            summary=verdict.summary,
            metadata=meta,
        )

    if handoff_reason is not None:
        if handoff_blocked_reason is not None:
            meta["handoff_blocked_reason"] = handoff_blocked_reason
            return CriticHandoff(
                status="inconclusive",
                handoff_message=None,
                summary=f"Blocked active handoff ({handoff_blocked_reason}): {verdict.summary}",
                metadata=meta,
            )
        if handoff_reason == "blocking_findings":
            handoff_text = _format_handoff_message(
                round_index,
                verdict,
                usable_receipts,
                bounded=budget_mode == "shared",
                verified_items=tuple(blocking_items) if blocking_items else None,
                template=CRITIC_HANDOFF_TEMPLATE,
            )
            return CriticHandoff(
                status="fail",
                handoff_message=handoff_text,
                summary=verdict.summary,
                metadata=meta,
            )
        handoff_text = _format_handoff_message(
            round_index,
            verdict,
            usable_receipts,
            bounded=budget_mode == "shared",
            verified_items=tuple(verified_warning_items),
            template=CRITIC_ADVISORY_HANDOFF_TEMPLATE,
        )
        return CriticHandoff(
            status="pass",
            handoff_message=handoff_text,
            summary=verdict.summary,
            metadata=meta,
        )

    return CriticHandoff(
        status=verdict.status,
        handoff_message=None,
        summary=verdict.summary,
        metadata=meta,
    )
