"""Offline acceptance suite (C01-C12) for TB 4.1 Critic `always_report` mode.

Drives real `StellarWeaverHarborAgent.run()` against real `OpenAICompatibleChatProvider` +
`httpx.MockTransport` SSE streams and a strict scripted container simulator providing explicit
T0, C1, A1, C2, A2, and final candidate states (failing immediately on unexpected commands or
extra HTTP requests).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from _eval_regression import support as reg
from openai import AsyncOpenAI

from stellarweaver.config import HarnessConfig
from stellarweaver.domain import JSONDict, ToolResult
from stellarweaver.providers.openai_compatible import OpenAICompatibleChatProvider
from stellarweaver.runtime.critic import _build_always_report_verdict
from stellarweaver.runtime.critic_always_report import (
    ALWAYS_REPORT_HANDOFF_MAX_CHARS,
    CANDIDATE_PROBE_SEPARATOR,
    AlwaysReportCriticOptions,
    AlwaysReportSubmitCritiqueArgs,
    format_always_report_handoff,
    validate_always_report_submission,
)
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.terminal import TerminalExecResult

pytestmark = pytest.mark.eval_regression

ALWAYS_REPORT_YAML = reg.REPO_ROOT / "deploy" / "harbor-tb41-fast19-always-report.yaml"


def make_candidate_probe_stdout(
    entries: Mapping[str, list[Any]],
    *,
    roots: Sequence[str] = ("/app",),
    complete: bool = True,
    truncated: bool = False,
    read_errors: int = 0,
    coverage_gaps: Sequence[str] = (),
    external_symlinks: Sequence[str] = (),
) -> str:
    payload = {
        "roots": list(roots),
        "entries": dict(entries),
        "complete": complete,
        "truncated": truncated,
        "read_errors": read_errors,
        "coverage_gaps": list(coverage_gaps),
        "external_symlinks": list(external_symlinks),
    }
    return f"{CANDIDATE_PROBE_SEPARATOR}\n{json.dumps(payload, sort_keys=True, ensure_ascii=False)}\n"


def file_entry(content: str, *, executable: bool = False) -> list[Any]:
    raw = content.encode("utf-8")
    return ["file", len(raw), hashlib.sha256(raw).hexdigest(), executable]


class ScriptedAlwaysReportEnv:
    """Strict offline Harbor container simulator serving T0/C1/A1/C2/A2/Final probes.

    Fails immediately on unexpected bash commands or unexpected extra candidate probes.
    """

    def __init__(
        self,
        *,
        candidate_probes: Sequence[TerminalExecResult],
        commands: Mapping[str, TerminalExecResult | Sequence[TerminalExecResult]] | None = None,
        mutate_after_pre_probe: bool = False,
        mutated_path: str = "/app/solution.py",
        fail_cleanup: bool = False,
        fail_post_probe: bool = False,
        cancel_on_command: str | None = None,
        candidate_probe_delays: Mapping[int, float] | None = None,
    ) -> None:
        self._candidate_queue = list(candidate_probes)
        self._commands: dict[str, list[TerminalExecResult]] = {}
        for cmd, resp in (commands or {}).items():
            if isinstance(resp, TerminalExecResult):
                self._commands[cmd] = [resp]
            else:
                self._commands[cmd] = list(resp)
        self.mutate_after_pre_probe = mutate_after_pre_probe
        self.mutated_path = mutated_path
        self.fail_cleanup = fail_cleanup
        self.fail_post_probe = fail_post_probe
        self.cancel_on_command = cancel_on_command
        self.candidate_probe_delays = dict(candidate_probe_delays or {})
        self.executed_commands: list[str] = []
        self.cleanup_commands: list[str] = []
        self.candidate_probe_calls = 0
        self.pre_probe_calls = 0
        self.post_probe_calls = 0

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
    ) -> TerminalExecResult:
        del cwd, env, timeout_sec
        if CANDIDATE_PROBE_SEPARATOR in command:
            self.candidate_probe_calls += 1
            delay = self.candidate_probe_delays.get(self.candidate_probe_calls)
            if delay is not None and delay > 0:
                import asyncio

                await asyncio.sleep(delay)
            assert self._candidate_queue, (
                f"Unexpected extra candidate probe #{self.candidate_probe_calls}"
            )
            return self._candidate_queue.pop(0)
        if "__SW_CRITIC_SNAPSHOT_JSON__" in command:
            self.pre_probe_calls += 1
            payload = json.dumps(
                {
                    "roots": ["/app"],
                    "files": {self.mutated_path: [10, 100, "a" * 64]},
                    "truncated": False,
                    "read_errors": 0,
                    "missing_roots": [],
                }
            )
            return TerminalExecResult(
                stdout=f"[git status --short]\n M solution.py\n__SW_CRITIC_SNAPSHOT_JSON__\n{payload}\n",
                return_code=0,
            )
        if "__SW_POST__" in command:
            self.post_probe_calls += 1
            if self.fail_post_probe:
                return TerminalExecResult(stdout="bad json", return_code=1)
            digest_char = "b" if self.mutate_after_pre_probe else "a"
            size = 20 if self.mutate_after_pre_probe else 10
            payload = json.dumps(
                {
                    "roots": ["/app"],
                    "files": {self.mutated_path: [size, 100, digest_char * 64]},
                    "truncated": False,
                    "read_errors": 0,
                    "missing_roots": [],
                }
            )
            return TerminalExecResult(stdout=f"{payload}\n", return_code=0)
        if command.startswith("rm -rf /tmp/.sw_critic_"):
            self.cleanup_commands.append(command)
            return TerminalExecResult(
                stdout="",
                stderr=("permission denied" if self.fail_cleanup else ""),
                return_code=(1 if self.fail_cleanup else 0),
            )
        if self.cancel_on_command is not None and command == self.cancel_on_command:
            import asyncio

            raise asyncio.CancelledError("simulated trial cancellation")
        self.executed_commands.append(command)
        assert command in self._commands, f"Unexpected container bash command: {command!r}"
        queue = self._commands[command]
        assert queue, f"Command {command!r} called more times than scripted"
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def assert_all_probes_consumed(self) -> None:
        assert not self._candidate_queue, (
            f"Unconsumed candidate probe(s) remaining: {len(self._candidate_queue)}"
        )


async def run_always_report_trial_offline(
    tmp_path: Path,
    *,
    instruction: str,
    sse_queue: Sequence[httpx.Response],
    env: ScriptedAlwaysReportEnv,
    extra_kwargs: Mapping[str, Any] | None = None,
    config_updater: Any = None,
    logs_subdir: str = "ar_trial",
) -> tuple[JSONDict, JSONDict, list[JSONDict], list[Any], Path, reg.DummyHarborContext]:
    """Run real `StellarWeaverHarborAgent.run()` from `harbor-tb41-fast19-always-report.yaml`."""
    logs_dir = tmp_path / logs_subdir
    probe = reg.build_harbor_agent_from_yaml(
        ALWAYS_REPORT_YAML, logs_dir, extra_kwargs=extra_kwargs
    )
    cfg = probe.config
    if config_updater is not None:
        cfg = config_updater(cfg)

    captured_requests: list[JSONDict] = []
    queue = list(sse_queue)

    def handle(request: httpx.Request) -> httpx.Response:
        captured_requests.append(json.loads(request.content))
        assert queue, f"Unexpected extra HTTP request #{len(captured_requests)}"
        return queue.pop(0)

    ctx = reg.DummyHarborContext()
    async with AsyncOpenAI(
        api_key="deepseek-offline-fixture",
        base_url=cfg.model.base_url,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    ) as client:
        provider = OpenAICompatibleChatProvider(
            cfg.model, "deepseek-offline-fixture", client=client
        )
        harbor_agent = reg.build_harbor_agent_from_yaml(
            ALWAYS_REPORT_YAML,
            logs_dir,
            provider=provider,
            extra_kwargs=extra_kwargs,
        )
        if config_updater is not None:
            harbor_agent.config = config_updater(harbor_agent.config)
        with reg.offline_litellm_env():
            report = await harbor_agent.run(instruction, env, ctx)

    assert not queue, f"Unused mock SSE response(s) remaining: {len(queue)}"
    env.assert_all_probes_consumed()
    manifest = json.loads((logs_dir / "manifest.json").read_text(encoding="utf-8"))
    persisted = json.loads((logs_dir / "trial-report.json").read_text(encoding="utf-8"))
    assert persisted == json.loads(json.dumps(report))
    with SessionStore.open(report["session_id"], data_dir=logs_dir / "sw") as store:
        events = store.load_events()
    return report, manifest, captured_requests, events, logs_dir, ctx


def _usage(inp: int = 1200, cached: int = 800, out: int = 120) -> JSONDict:
    return {
        "prompt_tokens": inp,
        "completion_tokens": out,
        "prompt_tokens_details": {"cached_tokens": cached},
    }


def _sse_tool(call_id: str, name: str, args: Mapping[str, Any], *, usage: JSONDict | None = None) -> httpx.Response:
    return reg.make_deepseek_sse_response(
        reasoning_chunks=("checking step",),
        tool_calls=((call_id, name, (json.dumps(args, ensure_ascii=False),)),),
        finish_reason="tool_calls",
        usage=usage or _usage(),
    )


def _sse_text(text: str, *, usage: JSONDict | None = None) -> httpx.Response:
    return reg.make_deepseek_sse_response(
        reasoning_chunks=("finalizing",),
        content_chunks=(text,),
        finish_reason="stop",
        usage=usage or _usage(),
    )


def _is_critic_request(req: JSONDict) -> bool:
    sys_content = str(req["messages"][0].get("content", ""))
    return sys_content.startswith(
        "You are an independent adversarial completion critic"
    ) or sys_content.startswith("Synthesize your independent audit")


# ---------------------------------------------------------------------------
# C01: Legacy Policies & Critic-OFF Real Entrypoints Stay Untouched
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c01_legacy_shadow_and_fast19_baselines_add_zero_parent_requests(
    tmp_path: Path,
) -> None:
    # Verify all 5 frozen config baselines match 1-by-1 without refreshing baselines.
    for scenario_id in reg.SCENARIO_IDS:
        expected = reg.load_baseline(scenario_id)
        actual = reg.build_scenario_snapshot(scenario_id, tmp_path / f"snap_{scenario_id}")
        reg.assert_matches_baseline(f"config:{scenario_id}", expected, actual)

    # Legacy shadow mode must still inject ZERO handoff messages and trigger ZERO extra parent calls.
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_shared_shadow",
        instruction="Compute 2+2.",
        sse_queue=[
            _sse_text("The answer is 4."),
            _sse_tool("cb1", "bash", {"command": "python3 -c 'print(4)'"}),
            _sse_tool(
                "cs1",
                "submit_critique",
                {
                    "status": "pass",
                    "summary": "Verified 4.",
                    "findings": [],
                    "verified_requirements": ["2+2 == 4"],
                    "unverified_risks": [],
                },
            ),
        ],
        env_outputs={"python3 -c 'print(4)'": TerminalExecResult(stdout="4\n", return_code=0)},
    )
    parent_reqs = [r for r in res.captured_requests if not _is_critic_request(r)]
    assert len(parent_reqs) == 1
    assert res.report["critic_handoff_triggered"] is False
    assert "critic_report_files" not in res.report


# ---------------------------------------------------------------------------
# C02: Valid & Invalid `always_report` Configurations
# ---------------------------------------------------------------------------


def test_c02_config_validation_valid_invalid_and_passthrough(tmp_path: Path) -> None:
    tb = reg.import_terminal_bench()
    # Legacy default remains unchanged.
    assert HarnessConfig().fresh_context_critic_handoff_policy == "blocking_only"

    # Valid always_report with default experimental options & Harbor pass-through kwargs.
    ok_agent = tb.StellarWeaverHarborAgent(
        logs_dir=tmp_path / "ok_defaults",
        fresh_context_critic=True,
        fresh_context_critic_mode="active",
        fresh_context_critic_budget_mode="shared",
        fresh_context_critic_handoff_policy="always_report",
        fresh_context_critic_max_rounds=2,
        extra_env={"CUSTOM_HARBOR_FLAG": "1"},
    )
    assert ok_agent._always_report_options == AlwaysReportCriticOptions(
        require_candidate_change=True,
        source_isolation="provenance",
        independent_verification=True,
    )

    # Valid 1-round ablation with source_isolation=off and require_candidate_change=False.
    ablation_agent = tb.StellarWeaverHarborAgent(
        logs_dir=tmp_path / "ok_ablation",
        fresh_context_critic=True,
        fresh_context_critic_mode="active",
        fresh_context_critic_budget_mode="shared",
        fresh_context_critic_handoff_policy="always_report",
        fresh_context_critic_max_rounds=1,
        fresh_context_critic_require_candidate_change=False,
        fresh_context_critic_source_isolation="off",
        fresh_context_critic_independent_verification=False,
    )
    assert ablation_agent._always_report_options == AlwaysReportCriticOptions(
        require_candidate_change=False,
        source_isolation="off",
        independent_verification=False,
    )

    invalid_cases: list[dict[str, Any]] = [
        # Misspelled critic kwarg
        {
            "fresh_context_critic": True,
            "fresh_context_critic_handof_policy": "always_report",
        },
        # Unknown policy value
        {
            "fresh_context_critic": True,
            "fresh_context_critic_handoff_policy": "verified_findings",
        },
        # always_report without critic enabled
        {
            "fresh_context_critic": False,
            "fresh_context_critic_handoff_policy": "always_report",
        },
        # always_report + shadow mode
        {
            "fresh_context_critic": True,
            "fresh_context_critic_mode": "shadow",
            "fresh_context_critic_budget_mode": "shared",
            "fresh_context_critic_handoff_policy": "always_report",
        },
        # always_report + limited budget mode
        {
            "fresh_context_critic": True,
            "fresh_context_critic_mode": "active",
            "fresh_context_critic_budget_mode": "limited",
            "fresh_context_critic_handoff_policy": "always_report",
        },
        # always_report + completion_evidence_reminder
        {
            "completion_evidence_reminder": True,
            "fresh_context_critic": True,
            "fresh_context_critic_mode": "active",
            "fresh_context_critic_budget_mode": "shared",
            "fresh_context_critic_handoff_policy": "always_report",
        },
        # max_rounds=2 with require_candidate_change=False
        {
            "fresh_context_critic": True,
            "fresh_context_critic_mode": "active",
            "fresh_context_critic_budget_mode": "shared",
            "fresh_context_critic_handoff_policy": "always_report",
            "fresh_context_critic_max_rounds": 2,
            "fresh_context_critic_require_candidate_change": False,
        },
        # Out-of-range max_rounds=3
        {
            "fresh_context_critic": True,
            "fresh_context_critic_mode": "active",
            "fresh_context_critic_budget_mode": "shared",
            "fresh_context_critic_handoff_policy": "always_report",
            "fresh_context_critic_max_rounds": 3,
        },
        # Unknown source_isolation
        {
            "fresh_context_critic": True,
            "fresh_context_critic_mode": "active",
            "fresh_context_critic_budget_mode": "shared",
            "fresh_context_critic_handoff_policy": "always_report",
            "fresh_context_critic_source_isolation": "overlayfs",
        },
        # Legacy policy must NOT silently accept always_report-only options
        {
            "fresh_context_critic": True,
            "fresh_context_critic_mode": "active",
            "fresh_context_critic_budget_mode": "shared",
            "fresh_context_critic_handoff_policy": "blocking_only",
            "fresh_context_critic_source_isolation": "provenance",
        },
        {
            "fresh_context_critic": True,
            "fresh_context_critic_mode": "active",
            "fresh_context_critic_budget_mode": "shared",
            "fresh_context_critic_handoff_policy": "verified_warnings",
            "fresh_context_critic_require_candidate_change": True,
        },
    ]
    for idx, bad_kwargs in enumerate(invalid_cases):
        with pytest.raises(ValueError):
            tb.StellarWeaverHarborAgent(logs_dir=tmp_path / f"bad_{idx}", **bad_kwargs)


# ---------------------------------------------------------------------------
# C03: Pure PASS -> Delivered Once, Parent Confirms Directly, Zero R2
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c03_pure_pass_delivers_once_and_skips_r2(tmp_path: Path) -> None:
    snap = make_candidate_probe_stdout({"solution.py": file_entry("def f(x): return x + 1\n")})
    # T0, C1, R2-admission check (same candidate -> no R2!)
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
        ],
        commands={
            "python3 -c 'import solution; print(solution.f(1))'": TerminalExecResult(
                stdout="2\n", return_code=0
            ),
        },
    )
    report, manifest, reqs, events, logs_dir, _ctx = await run_always_report_trial_offline(
        tmp_path,
        instruction="Ensure solution.f(x) returns x + 1.",
        env=env,
        sse_queue=[
            # Parent initial attempt
            _sse_text("Implemented solution.f(x)."),
            # Critic R1 bash + pure PASS submit
            _sse_tool("c1_b1", "bash", {"command": "python3 -c 'import solution; print(solution.f(1))'"}),
            _sse_tool(
                "c1_s1",
                "submit_critique",
                {
                    "status": "pass",
                    "summary": "Verified normal input independently.",
                    "findings": [],
                    "verified_requirements": [
                        {
                            "requirement": "f(1) == 2",
                            "verification_method": "direct python probe",
                            "evidence_call_ids": ["c1_b1"],
                            "coverage_limit": "small integers only",
                        }
                    ],
                    "unverified_risks": [],
                },
            ),
            # Parent post-handoff final confirmation (0 tool calls)
            _sse_text("Confirmed pure pass report; finalizing without edits."),
        ],
    )
    parent_reqs = [r for r in reqs if not _is_critic_request(r)]
    assert len(parent_reqs) == 2
    second_parent_last = parent_reqs[1]["messages"][-1]
    assert second_parent_last["role"] == "user"
    assert "Status: PASS" in second_parent_last["content"]
    assert "Verified normal input independently." in second_parent_last["content"]
    assert "without running extra tools or editing files" in second_parent_last["content"]

    assert report["critic_rounds_completed"] == 1
    assert report["critic_rounds_injected"] == 1
    assert report["critic_rounds_parent_responded"] == 1
    assert report["post_critic_parent_tool_calls"] == 0
    assert report["critic_r2_started"] is False
    assert report["critic_r2_not_started_reason"] == "no_candidate_change"
    assert report["critic_final_candidate_reviewed"] is True
    assert report["critic_report_persistence_ok"] is True
    assert (logs_dir / "critic" / "r1.json").is_file()
    assert (logs_dir / "critic" / "index.json").is_file()
    assert not (logs_dir / "critic" / "r2.json").exists()
    assert manifest["fresh_context_critic_protocol_version"] == "always_report_v1"
    assert not any(e.type == "cache.prefix_diverged" for e in events)


# ---------------------------------------------------------------------------
# C04: PASS with Unverified Risks Only
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c04_pass_with_unverified_risks_only(tmp_path: Path) -> None:
    snap = make_candidate_probe_stdout({"solution.py": file_entry("def f(x): return x\n")})
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
        ],
        commands={
            "python3 -c 'import solution; assert True; print(\"ok_basic\")'": TerminalExecResult(stdout="ok_basic\n", return_code=0)
        },
    )
    report, _m, reqs, _events, _logs, _ctx = await run_always_report_trial_offline(
        tmp_path,
        instruction="Implement f(x) cleanly.",
        env=env,
        sse_queue=[
            _sse_text("Done."),
            _sse_tool("c1_b1", "bash", {"command": "python3 -c 'import solution; assert True; print(\"ok_basic\")'"}),
            _sse_tool(
                "c1_s1",
                "submit_critique",
                {
                    "status": "pass",
                    "summary": "Core output matches.",
                    "findings": [],
                    "verified_requirements": ["basic smoke check"],
                    "unverified_risks": ["Large 10M-row memory footprint was not benchmarked."],
                },
            ),
            _sse_text("Noted unverified performance risk; requirements met, finishing."),
        ],
    )
    parent_reqs = [r for r in reqs if not _is_critic_request(r)]
    assert len(parent_reqs) == 2
    handoff_body = parent_reqs[1]["messages"][-1]["content"]
    assert "Status: PASS" in handoff_body
    assert "Large 10M-row memory footprint was not benchmarked." in handoff_body
    assert "blocking 0/0 (omitted 0), warning 0/0 (omitted 0)" in handoff_body
    assert report["critic_blocking_findings"] == 0
    assert report["critic_warning_findings"] == 0
    assert report["critic_r2_started"] is False


# ---------------------------------------------------------------------------
# C05: PASS+W1, FAIL+B1, and Mixed FAIL+B1+W1 Verified in Outbound Parent HTTP
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("case_kind", ["pass_w1", "fail_b1", "fail_mixed_b1_w1"])
async def test_c05_pass_warning_fail_and_mixed_handoff_http_bodies(
    tmp_path: Path, case_kind: str
) -> None:
    snap = make_candidate_probe_stdout({"calc.py": file_entry("def calc(): return 0\n")})
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
        ],
        commands={
            "python3 /tmp/probe_b1.py": TerminalExecResult(
                stdout="", stderr="ValueError: empty input crashed\n", return_code=1
            ),
            "python3 /tmp/probe_w1.py": TerminalExecResult(
                stdout="precision_delta: expected 10001 got 10000\n", return_code=0
            ),
        },
    )
    b1 = {
        "id": "B1",
        "severity": "blocking",
        "requirement": "Empty collection must return [] without raising.",
        "expected": "Returns [] with exit code 0",
        "observed_excerpt": "ValueError: empty input crashed",
        "observed_exit_code": 1,
        "location": "calc.py:1",
        "minimal_fix_direction": "Guard empty input before indexing.",
        "evidence_call_ids": ["c1_b1"],
    }
    w1 = {
        "id": "W1",
        "severity": "warning",
        "requirement": "Large input rounding tolerance check.",
        "expected": "10001 within tolerance",
        "observed_excerpt": "precision_delta: expected 10001 got 10000",
        "observed_exit_code": 0,
        "location": "calc.py:1",
        "minimal_fix_direction": "Check decimal rounding rule against spec.",
        "evidence_call_ids": ["c1_b2"],
    }
    if case_kind == "pass_w1":
        submit_args: JSONDict = {
            "status": "pass",
            "summary": "Core passes; one verified warning.",
            "findings": [w1],
            "verified_requirements": [],
            "unverified_risks": [],
        }
        critic_seq = [
            _sse_tool("c1_b2", "bash", {"command": "python3 /tmp/probe_w1.py"}),
            _sse_tool("c1_s1", "submit_critique", submit_args),
        ]
    elif case_kind == "fail_b1":
        submit_args = {
            "status": "fail",
            "summary": "Blocking empty-input crash.",
            "findings": [b1],
            "verified_requirements": [],
            "unverified_risks": [],
        }
        critic_seq = [
            _sse_tool("c1_b1", "bash", {"command": "python3 /tmp/probe_b1.py"}),
            _sse_tool("c1_s1", "submit_critique", submit_args),
        ]
    else:
        submit_args = {
            "status": "fail",
            "summary": "Blocking crash plus verified rounding warning.",
            "findings": [b1, w1],
            "verified_requirements": [],
            "unverified_risks": [],
        }
        critic_seq = [
            _sse_tool("c1_b1", "bash", {"command": "python3 /tmp/probe_b1.py"}),
            _sse_tool("c1_b2", "bash", {"command": "python3 /tmp/probe_w1.py"}),
            _sse_tool("c1_s1", "submit_critique", submit_args),
        ]

    report, _m, reqs, _events, _logs, _ctx = await run_always_report_trial_offline(
        tmp_path,
        instruction="Implement calc.py cleanly.",
        env=env,
        logs_subdir=f"c05_{case_kind}",
        sse_queue=[
            _sse_text("Initial implementation ready."),
            *critic_seq,
            _sse_text("Reviewed report and finalized."),
        ],
    )
    parent_reqs = [r for r in reqs if not _is_critic_request(r)]
    assert len(parent_reqs) == 2
    body = parent_reqs[1]["messages"][-1]["content"]

    if case_kind == "pass_w1":
        assert "Status: PASS_WITH_WARNINGS" in body
        assert "[W1] (warning)" in body
        assert "precision_delta: expected 10001 got 10000" in body
        assert "receipt [c1_b2]" in body
    elif case_kind == "fail_b1":
        assert "Status: FAIL" in body
        assert "[B1] (blocking)" in body
        assert "ValueError: empty input crashed" in body
        assert "receipt [c1_b1]" in body
    else:
        assert "Status: FAIL" in body
        assert "[B1] (blocking)" in body
        assert "[W1] (warning)" in body
        assert body.index("[B1] (blocking)") < body.index("[W1] (warning)")
        assert "receipt [c1_b1]" in body
        assert "receipt [c1_b2]" in body
        assert "ValueError: empty input crashed" in body
        assert "precision_delta: expected 10001 got 10000" in body
        assert report["critic_blocking_findings"] == 1
        assert report["critic_warning_findings"] == 1
        assert report["critic_verified_warning_findings"] == 1


# ---------------------------------------------------------------------------
# C06: Valid INCONCLUSIVE vs Runtime Fallback Inconclusive
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c06_submitted_inconclusive_vs_runtime_fallback_inconclusive(
    tmp_path: Path,
) -> None:
    snap = make_candidate_probe_stdout({"app.py": file_entry("x = 1\n")})

    # Case A: Critic explicitly submits valid status="inconclusive" with concrete reason.
    env_a = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
        ],
        commands={
            "python3 -c 'from pathlib import Path; assert Path(\"solution.py\").exists(); print(\"env_missing_fixture\")'": TerminalExecResult(
                stdout="env_missing_fixture\n", return_code=0
            )
        },
    )
    rep_a, _ma, reqs_a, _ea, logs_a, _ca = await run_always_report_trial_offline(
        tmp_path,
        instruction="Check GPU kernel output.",
        env=env_a,
        extra_kwargs={"fresh_context_critic_max_rounds": 1},
        logs_subdir="c06_submitted",
        sse_queue=[
            _sse_text("Implemented kernel."),
            _sse_tool("c1_b1", "bash", {"command": "python3 -c 'from pathlib import Path; assert Path(\"solution.py\").exists(); print(\"env_missing_fixture\")'"}),
            _sse_tool(
                "c1_s1",
                "submit_critique",
                {
                    "status": "inconclusive",
                    "summary": "Could not run reference dataset.",
                    "inconclusive_reason": "Required reference dataset unavailable in scratch environment.",
                    "findings": [],
                    "verified_requirements": [],
                    "unverified_risks": ["Numeric accuracy unverified."],
                    "missing_verifications": ["End-to-end reference run"],
                },
            ),
            _sse_text("Acknowledged inconclusive review; finishing."),
        ],
    )
    parent_a = [r for r in reqs_a if not _is_critic_request(r)]
    assert len(parent_a) == 2
    assert "Status: INCONCLUSIVE" in parent_a[1]["messages"][-1]["content"]
    assert "Required reference dataset unavailable" in parent_a[1]["messages"][-1]["content"]
    r1_a = json.loads((logs_a / "critic" / "r1.json").read_text(encoding="utf-8"))
    assert r1_a["verdict"]["verdict_source"] == "submitted"
    assert r1_a["verdict"]["status"] == "inconclusive"

    # Case B: Critic ends without calling submit_critique and fallback text is unverified free prose.
    env_b = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
        ],
        commands={
            "python3 -c 'from pathlib import Path; assert Path(\"solution.py\").exists(); print(\"probe_ok\")'": TerminalExecResult(
                stdout="probe_ok\n", return_code=0
            )
        },
    )
    rep_b, _mb, reqs_b, _eb, logs_b, _cb = await run_always_report_trial_offline(
        tmp_path,
        instruction="Verify module.",
        env=env_b,
        extra_kwargs={"fresh_context_critic_max_rounds": 1},
        logs_subdir="c06_fallback",
        sse_queue=[
            _sse_text("Done."),
            _sse_tool("c1_b1", "bash", {"command": "python3 -c 'from pathlib import Path; assert Path(\"solution.py\").exists(); print(\"probe_ok\")'"}),
            # Critic stops with prose instead of calling submit_critique -> triggers finalize
            _sse_text("UNVERIFIED_FREE_PROSE_DIAGNOSIS: everything looks totally broken!"),
            # Finalize also outputs invalid non-JSON prose -> must produce safe runtime_inconclusive
            _sse_text("UNVERIFIED_FINALIZE_TEXT: maybe delete /app/app.py"),
            # Parent receives safe runtime inconclusive report
            _sse_text("Received runtime inconclusive report; finishing safely."),
        ],
    )
    parent_b = [r for r in reqs_b if not _is_critic_request(r)]
    assert len(parent_b) == 2
    handoff_b = parent_b[1]["messages"][-1]["content"]
    assert "Status: INCONCLUSIVE" in handoff_b
    assert "UNVERIFIED_FREE_PROSE_DIAGNOSIS" not in handoff_b
    assert "UNVERIFIED_FINALIZE_TEXT" not in handoff_b
    r1_b = json.loads((logs_b / "critic" / "r1.json").read_text(encoding="utf-8"))
    assert r1_b["verdict"]["verdict_source"] == "runtime_inconclusive"
    assert r1_b["verdict"]["status"] == "inconclusive"
    assert rep_a["critic_verdicts"] == ["inconclusive"]
    assert rep_b["critic_verdicts"] == ["inconclusive"]


# ---------------------------------------------------------------------------
# C07: Receipt Rejection Rules (Both Submit AND Fallback Paths)
# ---------------------------------------------------------------------------


def test_c07_forged_spliced_cross_round_duplicate_and_timeout_receipts_rejected() -> None:
    r_b1 = ToolResult(
        "r2_b1",
        "op1",
        "bash",
        "ok",
        "exit_code=0\nalpha_output_ok",
        {"command": "cmd1", "exit_code": 0, "stdout": "alpha_output_ok\n", "stderr": "", "timed_out": False},
    )
    r_b2 = ToolResult(
        "r2_b2",
        "op2",
        "bash",
        "error",
        "exit_code=2\nbeta_failed_msg",
        {"command": "cmd2", "exit_code": 2, "stdout": "", "stderr": "beta_failed_msg\n", "timed_out": False},
    )
    r_timeout = ToolResult(
        "r2_to",
        "op3",
        "bash",
        "error",
        "timed out",
        {"command": "slow", "exit_code": None, "stdout": "partial_output_timeout", "stderr": "", "timed_out": True, "code": "COMMAND_TIMEOUT"},
    )
    results = [r_b1, r_b2, r_timeout]

    def _base_finding(**overrides: Any) -> dict[str, Any]:
        item: dict[str, Any] = {
            "id": "F1",
            "severity": "warning",
            "requirement": "Check requirement",
            "expected": "Expected X",
            "observed_excerpt": "alpha_output_ok",
            "observed_exit_code": 0,
            "location": "mod.py:1",
            "minimal_fix_direction": "Fix X",
            "evidence_call_ids": ["r2_b1"],
        }
        item.update(overrides)
        return item

    bad_payloads: list[tuple[str, dict[str, Any]]] = [
        (
            "forged_excerpt",
            {
                "status": "pass",
                "summary": "Bad warning excerpt",
                "findings": [_base_finding(observed_excerpt="never_appeared_in_stdout")],
            },
        ),
        (
            "cross_command_splicing",
            {
                "status": "fail",
                "summary": "Spliced excerpt from b1 with exit_code from b2",
                "findings": [
                    _base_finding(
                        severity="blocking",
                        observed_excerpt="alpha_output_ok",
                        observed_exit_code=2,
                        evidence_call_ids=["r2_b1", "r2_b2"],
                    )
                ],
            },
        ),
        (
            "cross_round_borrowed_id",
            {
                "status": "pass",
                "summary": "Borrowed round-1 call_id",
                "findings": [_base_finding(evidence_call_ids=["r1_old_call"])],
            },
        ),
        (
            "duplicate_finding_id",
            {
                "status": "fail",
                "summary": "Duplicate IDs",
                "findings": [
                    _base_finding(id="DUP", severity="blocking"),
                    _base_finding(id="DUP", severity="warning"),
                ],
            },
        ),
        (
            "timed_out_receipt",
            {
                "status": "pass",
                "summary": "Timed out receipt",
                "findings": [
                    _base_finding(
                        observed_excerpt="partial_output_timeout",
                        observed_exit_code=None,
                        evidence_call_ids=["r2_to"],
                    )
                ],
            },
        ),
    ]

    for label, payload in bad_payloads:
        args = AlwaysReportSubmitCritiqueArgs.model_validate(payload)
        ok, _reason, _usable, _matched = validate_always_report_submission(args, results)
        assert not ok, f"Submit validation failed to reject {label}"

        # Fallback path MUST ALSO reject the exact same payload and never leak summary into output!
        verdict, _u, _m, _ek, _vr, _mc, source, inc_reason, _diag = _build_always_report_verdict(
            submitted=None,
            raw_text=json.dumps({**payload, "summary": f"LEAK_CHECK_{label}"}),
            results=results,
            stop_reason="critic_incomplete_without_submit",
            round_index=2,
            model_calls=1,
            tool_calls=3,
            bash_calls=3,
            input_tokens=100,
            cached_input_tokens=0,
            output_tokens=50,
            wall_seconds=1.0,
            mode="active",
        )
        assert source == "runtime_inconclusive", f"Fallback failed to reject {label}"
        assert verdict.status == "inconclusive"
        assert verdict.findings == ()
        assert f"LEAK_CHECK_{label}" not in verdict.summary
        assert inc_reason == "unverified_submission_evidence"

    # P0.3: Empty output vs short output vs explicit exit_code_only evidence binding!
    r_empty = ToolResult(
        "r2_empty",
        "op4",
        "bash",
        "error",
        "exit_code=1",
        {"command": "test -f output.txt", "exit_code": 1, "stdout": "", "stderr": "", "timed_out": False},
    )
    r_short = ToolResult(
        "r2_short",
        "op5",
        "bash",
        "error",
        "exit_code=1\n42",
        {"command": "python3 -c 'print(42); raise SystemExit(1)'", "exit_code": 1, "stdout": "42\n", "stderr": "", "timed_out": False},
    )
    r_longer = ToolResult(
        "r2_longer",
        "op6",
        "bash",
        "error",
        "exit_code=1\n42000",
        {"command": "python3 -c 'print(42000); raise SystemExit(1)'", "exit_code": 1, "stdout": "42000\n", "stderr": "", "timed_out": False},
    )
    p03_results = [r_empty, r_short, r_longer]

    # 1) Empty stdout/stderr MUST reject free-text observed_excerpt (both submit and fallback)!
    forged_empty_payload = {
        "status": "fail",
        "summary": "Claimed fake output on empty receipt",
        "findings": [
            _base_finding(
                id="FAKE_EMPTY",
                severity="blocking",
                observed_excerpt="MADE_UP_OUTPUT",
                observed_exit_code=1,
                evidence_call_ids=["r2_empty"],
            )
        ],
    }
    ok_fe, _r, _u, _m = validate_always_report_submission(
        AlwaysReportSubmitCritiqueArgs.model_validate(forged_empty_payload), p03_results
    )
    assert not ok_fe, "Empty output receipt MUST NOT accept free-text observed_excerpt"
    v_fe, *_rest_fe, src_fe, inc_fe, _diag_fe = _build_always_report_verdict(
        submitted=None,
        raw_text=json.dumps(forged_empty_payload),
        results=p03_results,
        stop_reason="critic_incomplete_without_submit",
        round_index=1,
        model_calls=1,
        tool_calls=1,
        bash_calls=1,
        input_tokens=100,
        cached_input_tokens=0,
        output_tokens=40,
        wall_seconds=1.0,
        mode="active",
    )
    assert src_fe == "runtime_inconclusive"
    assert "FAKE_EMPTY" not in (inc_fe or "")  # P0.2: never leak illegal finding ID in public reason!
    assert "MADE_UP_OUTPUT" not in v_fe.summary

    # 2) Explicit exit_code_only carrying free-text excerpt MUST be rejected!
    bad_eco = AlwaysReportSubmitCritiqueArgs.model_validate(
        {
            "status": "fail",
            "summary": "Smuggled text in exit_code_only",
            "findings": [
                _base_finding(
                    id="BAD_ECO",
                    severity="blocking",
                    evidence_kind="exit_code_only",
                    observed_excerpt="MADE_UP_OUTPUT",
                    observed_exit_code=1,
                    evidence_call_ids=["r2_empty"],
                )
            ],
        }
    )
    ok_bad_eco, *_ = validate_always_report_submission(bad_eco, p03_results)
    assert not ok_bad_eco

    # 3) Legitimate exit_code_only on empty receipt succeeds and uses fixed runtime observation!
    good_eco_payload = {
        "status": "fail",
        "summary": "Missing required output.txt",
        "findings": [
            _base_finding(
                id="ECO1",
                severity="blocking",
                evidence_kind="exit_code_only",
                observed_excerpt="",
                observed_exit_code=1,
                evidence_call_ids=["r2_empty"],
            )
        ],
    }
    good_eco = AlwaysReportSubmitCritiqueArgs.model_validate(good_eco_payload)
    ok_eco, _r_eco, usable_eco, matched_eco = validate_always_report_submission(good_eco, p03_results)
    assert ok_eco
    assert matched_eco["ECO1"] == ("r2_empty",)
    v_eco, _u_e, _m_e, ek_e, *_ = _build_always_report_verdict(
        submitted=good_eco,
        raw_text="",
        results=p03_results,
        stop_reason="submitted",
        round_index=1,
        model_calls=1,
        tool_calls=1,
        bash_calls=1,
        input_tokens=100,
        cached_input_tokens=0,
        output_tokens=40,
        wall_seconds=1.0,
        mode="active",
    )
    assert getattr(v_eco.findings[0], "internal_id", "") == "r1_f001"
    assert ek_e[getattr(v_eco.findings[0], "internal_id", "")] == "exit_code_only"
    assert v_eco.findings[0].observed_excerpt == "(exit_code_only: exit_code=1; no stdout or stderr)"

    # 4) Short output ("42") accepted on exact match ("42"), rejected on substring ("42000")!
    short_exact = AlwaysReportSubmitCritiqueArgs.model_validate(
        {
            "status": "fail",
            "summary": "Short output exact match",
            "findings": [
                _base_finding(
                    id="S1",
                    severity="blocking",
                    observed_excerpt="42",
                    observed_exit_code=1,
                    evidence_call_ids=["r2_short"],
                )
            ],
        }
    )
    ok_se, *_ = validate_always_report_submission(short_exact, p03_results)
    assert ok_se, "Exact short output '42' with exit_code=1 must be accepted"

    short_sub = AlwaysReportSubmitCritiqueArgs.model_validate(
        {
            "status": "fail",
            "summary": "Short output false substring match",
            "findings": [
                _base_finding(
                    id="S2",
                    severity="blocking",
                    observed_excerpt="42",
                    observed_exit_code=1,
                    evidence_call_ids=["r2_longer"],
                )
            ],
        }
    )
    ok_ss, *_ = validate_always_report_submission(short_sub, p03_results)
    assert not ok_ss, "Short output '42' must NOT substring-match '42000'"


@pytest.mark.asyncio
async def test_c06_all_bash_timed_out_forces_runtime_inconclusive_no_prose_leak(
    tmp_path: Path,
) -> None:
    """P0.2: When ALL critic bash commands time out (zero usable receipts), model-submitted
    `inconclusive` prose/risks MUST be rejected and forced to safe runtime-synthesized inconclusive."""
    snap = make_candidate_probe_stdout({"solution.py": file_entry("def f(): return 1\n")})
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
        ],
        commands={
            "python3 -c 'import time; time.sleep(999)'": TerminalExecResult(
                stdout="", stderr="timed out", return_code=None, timed_out=True
            ),
        },
    )
    report, _m, reqs, _events, logs_dir, _ctx = await run_always_report_trial_offline(
        tmp_path,
        instruction="Verify solution.py.",
        env=env,
        extra_kwargs={"fresh_context_critic_max_rounds": 1},
        logs_subdir="c06_all_timeout",
        sse_queue=[
            _sse_text("Done."),
            # Critic's only bash call times out -> zero usable receipts!
            _sse_tool("c1_to", "bash", {"command": "python3 -c 'import time; time.sleep(999)'"}),
            # Critic tries to submit unproven inconclusive diagnosis -> rejected by INVALID_CRITIQUE!
            _sse_tool(
                "c1_sub_bad",
                "submit_critique",
                {
                    "status": "inconclusive",
                    "summary": "UNSUPPORTED_DIAGNOSIS_SHOULD_NOT_LEAK",
                    "inconclusive_reason": "UNPROVEN_REASON_SHOULD_NOT_LEAK",
                    "unverified_risks": ["UNSUPPORTED_RISK_SHOULD_NOT_LEAK"],
                },
            ),
            # Critic gives up with fallback text containing unproven JSON -> still forced to runtime_inconclusive!
            _sse_text(
                json.dumps(
                    {
                        "status": "inconclusive",
                        "summary": "UNSUPPORTED_FALLBACK_DIAGNOSIS",
                        "inconclusive_reason": "UNPROVEN_FALLBACK_REASON",
                        "unverified_risks": ["UNSUPPORTED_FALLBACK_RISK"],
                    }
                )
            ),
            # Parent receives safe runtime-only inconclusive report and finalizes.
            _sse_text("Acknowledged timeout; finalizing."),
        ],
    )
    parent_reqs = [r for r in reqs if not _is_critic_request(r)]
    assert len(parent_reqs) == 2
    handoff = parent_reqs[1]["messages"][-1]["content"]
    assert "Status: INCONCLUSIVE" in handoff
    assert "Inconclusive reason: no_usable_bash_receipt" in handoff
    assert "1 timed out" in handoff
    for forbidden in (
        "UNSUPPORTED_DIAGNOSIS_SHOULD_NOT_LEAK",
        "UNPROVEN_REASON_SHOULD_NOT_LEAK",
        "UNSUPPORTED_RISK_SHOULD_NOT_LEAK",
        "UNSUPPORTED_FALLBACK_DIAGNOSIS",
        "UNPROVEN_FALLBACK_REASON",
        "UNSUPPORTED_FALLBACK_RISK",
    ):
        assert forbidden not in handoff

    r1_doc = json.loads((logs_dir / "critic" / "r1.json").read_text(encoding="utf-8"))
    assert r1_doc["verdict"]["verdict_source"] == "runtime_inconclusive"
    assert r1_doc["verdict"]["inconclusive_reason"] == "no_usable_bash_receipt"
    assert report["critic_rounds_injected"] == 1


# ---------------------------------------------------------------------------
# C08: 16 Mixed Findings + Long Chinese/Multibyte Output <= 3600 Chars
# ---------------------------------------------------------------------------


def test_c08_16_mixed_findings_multibyte_bounded_3600_chars_atomic_blocks() -> None:
    usable: dict[str, ToolResult] = {}
    blocking_items: list[tuple[Any, tuple[str, ...]]] = []
    warning_items: list[tuple[Any, tuple[str, ...]]] = []

    for i in range(1, 9):
        bcid = f"bcall_{i:02d}_long_identifier_check"
        wcid = f"wcall_{i:02d}_long_identifier_check"
        b_out = f"阻断错误样本_{i:02d}_关键边界计算溢出测试输出_" + ("中文多字节内容" * 12)
        w_out = f"告警提示样本_{i:02d}_边缘容差精度偏差观察输出_" + ("精确核验记录" * 12)
        usable[bcid] = ToolResult(
            bcid,
            f"opb{i}",
            "bash",
            "error",
            b_out,
            {"command": f"python3 /tmp/verify_blocking_{i:02d}.py --case 中文测试", "exit_code": 1, "stdout": b_out, "stderr": "", "timed_out": False},
        )
        usable[wcid] = ToolResult(
            wcid,
            f"opw{i}",
            "bash",
            "ok",
            w_out,
            {"command": f"python3 /tmp/verify_warning_{i:02d}.py --case 中文告警", "exit_code": 0, "stdout": w_out, "stderr": "", "timed_out": False},
        )
        blocking_items.append(
            (
                AlwaysReportSubmitCritiqueArgs.model_validate(
                    {
                        "status": "fail",
                        "summary": "x",
                        "findings": [
                            {
                                "id": f"B{i:02d}",
                                "severity": "blocking",
                                "requirement": f"阻断要求 {i:02d}：严格校验空输入与边界数值计算",
                                "expected": f"期望输出规范值_{i:02d}",
                                "observed_excerpt": f"阻断错误样本_{i:02d}_关键边界计算溢出测试输出",
                                "observed_exit_code": 1,
                                "location": f"src/module_{i:02d}.py:{i * 10}",
                                "minimal_fix_direction": f"修复边界分支_{i:02d} 并补测",
                                "evidence_call_ids": [bcid],
                            }
                        ],
                    }
                ).findings[0],
                (bcid,),
            )
        )
        warning_items.append(
            (
                AlwaysReportSubmitCritiqueArgs.model_validate(
                    {
                        "status": "pass",
                        "summary": "x",
                        "findings": [
                            {
                                "id": f"W{i:02d}",
                                "severity": "warning",
                                "requirement": f"告警检查 {i:02d}：验证大输入舍入容差",
                                "expected": f"误差小于 1e-6 ({i:02d})",
                                "observed_excerpt": f"告警提示样本_{i:02d}_边缘容差精度偏差观察输出",
                                "observed_exit_code": 0,
                                "location": f"src/module_{i:02d}.py:{i * 10 + 5}",
                                "minimal_fix_direction": f"确认容差约定_{i:02d}",
                                "evidence_call_ids": [wcid],
                            }
                        ],
                    }
                ).findings[0],
                (wcid,),
            )
        )

    formatted = format_always_report_handoff(
        round_index=1,
        report_id="critic_r1_c08",
        status="fail",
        summary="检测到 8 条阻断缺陷与 8 条有据告警，请优先处理阻断项。" + ("附加说明" * 40),
        inconclusive_reason=None,
        candidate_sha256="a" * 64,
        provenance_status="complete",
        blocking_items=blocking_items,
        warning_items=warning_items,
        usable_receipts=usable,
        verified_requirements=(),
        unverified_risks=("未测并发场景",),
        missing_verifications=(),
    )
    assert formatted.char_count == len(formatted.text)
    assert formatted.char_count <= ALWAYS_REPORT_HANDOFF_MAX_CHARS
    assert len(formatted.shown_blocking_ids) + formatted.omitted_blocking == 8
    assert len(formatted.shown_warning_ids) + formatted.omitted_warning == 8
    assert len(formatted.shown_blocking_ids) >= 1
    assert (
        f"blocking {len(formatted.shown_blocking_ids)}/8 (omitted {formatted.omitted_blocking}), "
        f"warning {len(formatted.shown_warning_ids)}/8 (omitted {formatted.omitted_warning})"
    ) in formatted.text

    # Per-block check: every shown finding has matching ID, severity, receipt, exit_code & excerpt; zero orphan receipts.
    finding_headers = re.findall(r"^\d+\. \[([BW]\d{2})\] \((blocking|warning)\)", formatted.text, re.M)
    receipt_lines = re.findall(r"receipt \[([^\]]+)\] exit_code=(\d+) cmd=`([^`]+)` \| excerpt: (.+)$", formatted.text, re.M)
    assert [fid for fid, _ in finding_headers] == list(formatted.shown_finding_ids)
    assert len(receipt_lines) == len(finding_headers), "Orphan or missing receipt detected"
    for (fid, sev), (cid, rc_str, cmd_text, excerpt_text) in zip(finding_headers, receipt_lines, strict=True):
        expected_rc = "1" if sev == "blocking" else "0"
        assert rc_str == expected_rc
        assert ("verify_blocking_" if sev == "blocking" else "verify_warning_") in cmd_text
        assert fid[1:] in cid
        assert fid[1:] in excerpt_text


# ---------------------------------------------------------------------------
# C09: Unchanged Candidate Variations NEVER Trigger R2
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "no_change_case",
    ["no_tools", "readonly_check", "touch_only", "aux_file_only", "edit_and_revert"],
)
async def test_c09_unchanged_candidate_never_triggers_r2(
    tmp_path: Path, no_change_case: str
) -> None:
    base_snap = make_candidate_probe_stdout({"solution.py": file_entry("def solve(): return 42\n")})
    cmd_map: dict[str, TerminalExecResult] = {
        "python3 -c 'import solution; assert True; print(\"warn_obs_check\")'": TerminalExecResult(
            stdout="warn_obs_check\n", return_code=0
        ),
    }
    parent_after_r1: list[httpx.Response]
    if no_change_case == "no_tools":
        parent_after_r1 = [_sse_text("Checked warning against spec; no change needed.")]
    else:
        cmd_by_case = {
            "readonly_check": "cat solution.py",
            "touch_only": "touch solution.py",
            "aux_file_only": "echo debug > debug.log",
            "edit_and_revert": "echo tmp >> solution.py && git checkout -- solution.py",
        }
        chosen_cmd = cmd_by_case[no_change_case]
        cmd_map[chosen_cmd] = TerminalExecResult(stdout="ok\n", return_code=0)
        parent_after_r1 = [
            _sse_tool("p_after_1", "bash", {"command": chosen_cmd}),
            _sse_text("Verified no deliverable change needed; finishing."),
        ]

    # T0, C1, R2-admission C_check (all identical content hash -> no R2!).
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=base_snap, return_code=0),
            TerminalExecResult(stdout=base_snap, return_code=0),
            TerminalExecResult(stdout=base_snap, return_code=0),
        ],
        commands=cmd_map,
    )
    report, _m, reqs, events, _logs, _ctx = await run_always_report_trial_offline(
        tmp_path,
        instruction="Return 42 from solve().",
        env=env,
        logs_subdir=f"c09_{no_change_case}",
        sse_queue=[
            _sse_text("Done."),
            _sse_tool("c1_b1", "bash", {"command": "python3 -c 'import solution; assert True; print(\"warn_obs_check\")'"}),
            _sse_tool(
                "c1_s1",
                "submit_critique",
                {
                    "status": "pass",
                    "summary": "Warning observation only.",
                    "findings": [
                        {
                            "id": "W1",
                            "severity": "warning",
                            "requirement": "Confirm edge note",
                            "expected": "Confirmed",
                            "observed_excerpt": "warn_obs_check",
                            "observed_exit_code": 0,
                            "location": "solution.py:1",
                            "minimal_fix_direction": "Double check spec note.",
                            "evidence_call_ids": ["c1_b1"],
                        }
                    ],
                },
            ),
            *parent_after_r1,
        ],
    )
    assert report["critic_rounds_completed"] == 1
    assert report["critic_rounds_injected"] == 1
    assert report["critic_r2_attempted"] is True
    assert report["critic_r2_started"] is False
    assert report["critic_r2_not_started_reason"] == "no_candidate_change"
    assert report["critic_r2_candidate_changed"] is False
    assert report["critic_final_candidate_reviewed"] is True
    assert report["critic_comparison_valid"] is True
    assert sum(1 for e in events if e.type == "critic.round_not_started") == 1
    assert sum(1 for e in events if e.type == "critic.handoff_injected") == 1
    critic_reqs = [r for r in reqs if _is_critic_request(r)]
    assert len(critic_reqs) == 2  # Only R1 bash + R1 submit; ZERO R2 critic model calls!


# ---------------------------------------------------------------------------
# C10: Real Deliverable Changes Trigger R2 Exactly Once, Never R3
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change_kind,c2_entries",
    [
        ("modified", {"solution.py": file_entry("def solve(): return 43\n")}),
        (
            "added",
            {
                "solution.py": file_entry("def solve(): return 42\n"),
                "helper.py": file_entry("VAL = 1\n"),
            },
        ),
        ("deleted", {}),
        ("renamed", {"solution_v2.py": file_entry("def solve(): return 42\n")}),
        ("chmod_exec", {"solution.py": file_entry("def solve(): return 42\n", executable=True)}),
    ],
)
async def test_c10_real_candidate_change_triggers_r2_once_never_r3(
    tmp_path: Path, change_kind: str, c2_entries: dict[str, list[Any]]
) -> None:
    t0_snap = make_candidate_probe_stdout({"solution.py": file_entry("def solve(): return 0\n")})
    c1_snap = make_candidate_probe_stdout({"solution.py": file_entry("def solve(): return 42\n")})
    c2_snap = make_candidate_probe_stdout(c2_entries)

    # T0, C1, C2 (captured at R2 admission and reused for R2 — zero duplicate probe!).
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=t0_snap, return_code=0),
            TerminalExecResult(stdout=c1_snap, return_code=0),
            TerminalExecResult(stdout=c2_snap, return_code=0),
        ],
        commands={
            "python3 -c 'import solution; assert False; print(\"r1_defect_observed\")'": TerminalExecResult(
                stdout="r1_defect_observed\n", return_code=1
            ),
            "echo apply_fix": TerminalExecResult(stdout="fixed\n", return_code=0),
            "python3 -c 'import solution; assert True; print(\"r2_clean_verified\")'": TerminalExecResult(
                stdout="r2_clean_verified\n", return_code=0
            ),
        },
    )
    report, _m, reqs, _events, logs_dir, _ctx = await run_always_report_trial_offline(
        tmp_path,
        instruction="Fix solution.py.",
        env=env,
        logs_subdir=f"c10_{change_kind}",
        sse_queue=[
            # Parent R0
            _sse_text("Initial version."),
            # Critic R1 -> FAIL B1
            _sse_tool("r1_b1", "bash", {"command": "python3 -c 'import solution; assert False; print(\"r1_defect_observed\")'"}),
            _sse_tool(
                "r1_s1",
                "submit_critique",
                {
                    "status": "fail",
                    "summary": "Defect observed in R1.",
                    "findings": [
                        {
                            "id": "B1",
                            "severity": "blocking",
                            "requirement": "Must pass check",
                            "expected": "Exit 0",
                            "observed_excerpt": "r1_defect_observed",
                            "observed_exit_code": 1,
                            "location": "solution.py:1",
                            "minimal_fix_direction": "Apply fix",
                            "evidence_call_ids": ["r1_b1"],
                        }
                    ],
                },
            ),
            # Parent edits deliverable after R1
            _sse_tool("p_fix", "bash", {"command": "echo apply_fix"}),
            _sse_text("Applied fix for B1."),
            # Critic R2 -> PASS
            _sse_tool("r2_b1", "bash", {"command": "python3 -c 'import solution; assert True; print(\"r2_clean_verified\")'"}),
            _sse_tool(
                "r2_s1",
                "submit_critique",
                {
                    "status": "pass",
                    "summary": "R2 verified fix cleanly.",
                    "findings": [],
                    "verified_requirements": [
                        {
                            "requirement": "Fix verified",
                            "verification_method": "r2 probe",
                            "evidence_call_ids": ["r2_b1"],
                        }
                    ],
                },
            ),
            # Parent final confirmation after R2 -> MUST end with NO R3!
            _sse_text("Confirmed R2 pass; done."),
        ],
    )
    assert report["critic_rounds_started"] == 2
    assert report["critic_rounds_completed"] == 2
    assert report["critic_rounds_injected"] == 2
    assert report["critic_rounds_parent_responded"] == 2
    assert report["critic_r2_started"] is True
    assert report["critic_r2_candidate_changed"] is True
    assert report["critic_final_candidate_reviewed"] is True
    assert report["critic_round_ledgers"]["reconciliation_ok"] is True
    r1 = json.loads((logs_dir / "critic" / "r1.json").read_text(encoding="utf-8"))
    r2 = json.loads((logs_dir / "critic" / "r2.json").read_text(encoding="utf-8"))
    assert r1["identity"]["candidate_sha256"] != r2["identity"]["candidate_sha256"]
    assert env.candidate_probe_calls == 3  # T0 + C1 + C2 (reused!)


# ---------------------------------------------------------------------------
# C11: R1 Warning -> R2 Starts Independently, Delayed Clues Preserve Warning
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c11_r2_delayed_prior_clues_preserve_warning_severity(tmp_path: Path) -> None:
    t0_snap = make_candidate_probe_stdout({"calc.py": file_entry("x = 1\n")})
    c1_snap = make_candidate_probe_stdout({"calc.py": file_entry("x = 2\n")})
    c2_snap = make_candidate_probe_stdout({"calc.py": file_entry("x = 3\n")})
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=t0_snap, return_code=0),
            TerminalExecResult(stdout=c1_snap, return_code=0),
            TerminalExecResult(stdout=c2_snap, return_code=0),
        ],
        commands={
            "python3 -c 'import solution; assert True; print(\"r1_warn_detail\")'": TerminalExecResult(
                stdout="r1_warn_detail\n", return_code=0
            ),
            "echo refine_calc": TerminalExecResult(stdout="refined\n", return_code=0),
            "python3 -c 'import solution; assert True; print(\"r2_indep_obs\")'": TerminalExecResult(
                stdout="r2_indep_obs\n", return_code=0
            ),
        },
    )
    report, _m, reqs, _events, logs_dir, _ctx = await run_always_report_trial_offline(
        tmp_path,
        instruction="Compute x accurately.",
        env=env,
        sse_queue=[
            _sse_text("Initial calc."),
            # Critic R1 emits PASS + W1 (warning, NOT blocking)
            _sse_tool("r1_b1", "bash", {"command": "python3 -c 'import solution; assert True; print(\"r1_warn_detail\")'"}),
            _sse_tool(
                "r1_s1",
                "submit_critique",
                {
                    "status": "pass",
                    "summary": "Warning on rounding.",
                    "findings": [
                        {
                            "id": "W1",
                            "severity": "warning",
                            "requirement": "Verify rounding mode",
                            "expected": "Bankers rounding",
                            "observed_excerpt": "r1_warn_detail",
                            "observed_exit_code": 0,
                            "location": "calc.py:1",
                            "minimal_fix_direction": "Check rounding mode",
                            "evidence_call_ids": ["r1_b1"],
                        }
                    ],
                },
            ),
            # Parent updates calc.py
            _sse_tool("p_edit", "bash", {"command": "echo refine_calc"}),
            _sse_text("Refined calc.py."),
            # Critic R2: first request must have ZERO prior clues! Runs independent bash check.
            _sse_tool("r2_b1", "bash", {"command": "python3 -c 'import solution; assert True; print(\"r2_indep_obs\")'"}),
            # Second request in R2 MUST now see delayed prior checklist preserving `(warning)`!
            _sse_tool(
                "r2_s1",
                "submit_critique",
                {
                    "status": "pass",
                    "summary": "R2 verified rounding cleanly.",
                    "findings": [],
                    "verified_requirements": [
                        {
                            "requirement": "Rounding verified",
                            "verification_method": "independent check",
                            "evidence_call_ids": ["r2_b1"],
                        }
                    ],
                },
            ),
            _sse_text("Finalized after R2."),
        ],
    )
    critic_reqs = [r for r in reqs if _is_critic_request(r)]
    assert len(critic_reqs) == 4  # R1(2) + R2(2)
    r2_first_req, r2_second_req = critic_reqs[2], critic_reqs[3]

    # R2 first request MUST NOT contain prior clues or R1 reasoning!
    r2_first_joined = json.dumps(r2_first_req["messages"], ensure_ascii=False)
    assert "Verify rounding mode" not in r2_first_joined
    assert "Previously reported blocking findings" not in r2_first_joined
    assert "r1_warn_detail" not in r2_first_joined

    # R2 second request (after first usable bash receipt) receives delayed checklist preserving warning!
    r2_second_last = r2_second_req["messages"][-1]
    assert r2_second_last["role"] == "user"
    assert "[Prior-Round Verification Checklist" in r2_second_last["content"]
    assert "[W1] (warning) Verify rounding mode" in r2_second_last["content"]
    assert "Previously reported blocking findings" not in r2_second_last["content"]
    assert "r1_warn_detail" not in r2_second_last["content"]
    assert "checking step" not in r2_second_last["content"]  # No R1 reasoning leaked!

    r2_doc = json.loads((logs_dir / "critic" / "r2.json").read_text(encoding="utf-8"))
    assert r2_doc["prior_clues"]["injected"] is True
    assert r2_doc["prior_clues"]["reason"] == "injected_after_first_substantive_bash"
    assert report["critic_rounds_completed"] == 2


@pytest.mark.asyncio
async def test_c11_shallow_env_exploration_blocks_pass_and_delays_r2_clues(
    tmp_path: Path,
) -> None:
    """P1.1: Running only `pwd`/`ls` MUST NOT substantiate PASS and MUST NOT unlock R2 clues."""
    # 1) Unit check: `pwd` alone cannot submit PASS -> rejected in submit AND downgraded in fallback!
    r_pwd = ToolResult(
        "c_pwd",
        "op_pwd",
        "bash",
        "ok",
        "exit_code=0\n/app",
        {"command": "pwd", "exit_code": 0, "stdout": "/app\n", "stderr": "", "timed_out": False},
    )
    pass_args = AlwaysReportSubmitCritiqueArgs.model_validate(
        {"status": "pass", "summary": "Looks fine after pwd."}
    )
    ok_pwd, reason_pwd, _, _ = validate_always_report_submission(pass_args, [r_pwd])
    assert not ok_pwd
    assert "insufficient_verification_depth" in reason_pwd

    # 2) End-to-end R2: running `pwd` first must NOT inject prior clues; running `cat calc.py` unlocks them!
    t0_snap = make_candidate_probe_stdout({"calc.py": file_entry("x = 1\n")})
    c1_snap = make_candidate_probe_stdout({"calc.py": file_entry("x = 2\n")})
    c2_snap = make_candidate_probe_stdout({"calc.py": file_entry("x = 3\n")})
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=t0_snap, return_code=0),
            TerminalExecResult(stdout=c1_snap, return_code=0),
            TerminalExecResult(stdout=c2_snap, return_code=0),
        ],
        commands={
            "python3 -c 'import solution; assert True; print(\"r1_warn_detail\")'": TerminalExecResult(
                stdout="r1_warn_detail\n", return_code=0
            ),
            "echo refine_calc": TerminalExecResult(stdout="refined\n", return_code=0),
            "pwd": TerminalExecResult(stdout="/app\n", return_code=0),
            "cat calc.py": TerminalExecResult(stdout="x = 3\n", return_code=0),
        },
    )
    _report, _m, reqs, _events, logs_dir, _ctx = await run_always_report_trial_offline(
        tmp_path,
        instruction="Compute x in calc.py.",
        env=env,
        logs_subdir="c11_shallow_pwd",
        sse_queue=[
            _sse_text("Initial."),
            _sse_tool("r1_b1", "bash", {"command": "python3 -c 'import solution; assert True; print(\"r1_warn_detail\")'"}),
            _sse_tool(
                "r1_s1",
                "submit_critique",
                {
                    "status": "pass",
                    "summary": "Warning on calc.",
                    "findings": [
                        {
                            "id": "W1",
                            "severity": "warning",
                            "requirement": "Check calc rounding",
                            "expected": "Exact",
                            "observed_excerpt": "r1_warn_detail",
                            "observed_exit_code": 0,
                            "location": "calc.py:1",
                            "minimal_fix_direction": "Refine rounding",
                            "evidence_call_ids": ["r1_b1"],
                        }
                    ],
                },
            ),
            _sse_tool("p_edit", "bash", {"command": "echo refine_calc"}),
            _sse_text("Updated."),
            # R2 req 1: runs shallow `pwd` ONLY -> MUST NOT unlock prior clues on req 2!
            _sse_tool("r2_pwd", "bash", {"command": "pwd"}),
            # R2 req 2: runs substantive `cat calc.py` -> unlocks prior clues on req 3!
            _sse_tool("r2_cat", "bash", {"command": "cat calc.py"}),
            _sse_tool("r2_s1", "submit_critique", {"status": "pass", "summary": "Verified calc.py."}),
            _sse_text("Done."),
        ],
    )
    critic_reqs = [r for r in reqs if _is_critic_request(r)]
    # R1 had 2 critic reqs; R2 had 3 critic reqs (indices 2, 3, 4).
    r2_after_pwd = json.dumps(critic_reqs[3]["messages"], ensure_ascii=False)
    r2_after_cat = critic_reqs[4]["messages"][-1]["content"]
    assert "[Prior-Round Verification Checklist" not in r2_after_pwd
    assert "[Prior-Round Verification Checklist" in r2_after_cat
    assert "[W1] (warning) Check calc rounding" in r2_after_cat
    r2_doc = json.loads((logs_dir / "critic" / "r2.json").read_text(encoding="utf-8"))
    assert r2_doc["verdict"]["verification_strength_summary"]["substantive"] is True


@pytest.mark.asyncio
async def test_c09_c10_c12_real_probe_deliverable_vs_auxiliary_and_explicit_log_scope(
    tmp_path: Path,
) -> None:
    """P0.1: Real candidate probe distinguishes auxiliary scripts, explicit `.log` deliverables,
    external output paths, and ambiguous closed-scope additions."""
    import subprocess
    import sys

    from stellarweaver.runtime.critic_always_report import (
        build_candidate_manifest_probe_script,
        extract_task_candidate_scope,
    )

    def _run_probe(work_dir: Path, instruction: str) -> TerminalExecResult:
        scope = extract_task_candidate_scope(instruction)
        script = build_candidate_manifest_probe_script(
            explicit_paths=scope.explicit_paths,
            explicit_basenames=scope.explicit_basenames,
            extra_target_paths=scope.explicit_external_paths,
        )
        py_code = script.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
        proc = subprocess.run(
            [sys.executable, "-c", py_code],
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return TerminalExecResult(stdout=proc.stdout, stderr=proc.stderr, return_code=proc.returncode)

    # Case A: Auxiliary self-test script `check.py` + `methodology.md` MUST NOT trigger R2!
    work_a = tmp_path / "work_a"
    work_a.mkdir()
    instr_a = "Only deliver `solution.py`. `check.py` is an auxiliary self-test script."
    t0_a = _run_probe(work_a, instr_a)
    (work_a / "solution.py").write_text("def solve(): return 1\n", encoding="utf-8")
    c1_a = _run_probe(work_a, instr_a)
    (work_a / "check.py").write_text("assert True\n", encoding="utf-8")
    (work_a / "methodology.md").write_text("# my notes\n", encoding="utf-8")
    c2_a = _run_probe(work_a, instr_a)

    env_a = ScriptedAlwaysReportEnv(
        candidate_probes=[t0_a, c1_a, c2_a],
        commands={
            "python3 -c 'import solution; assert True; print(\"warn_a\")'": TerminalExecResult(stdout="warn_a\n", return_code=0),
            "echo write_check": TerminalExecResult(stdout="ok\n", return_code=0),
        },
    )
    rep_a, *_ = await run_always_report_trial_offline(
        tmp_path,
        instruction=instr_a,
        env=env_a,
        logs_subdir="p01_aux_skip",
        sse_queue=[
            _sse_text("Done."),
            _sse_tool("c1_b1", "bash", {"command": "python3 -c 'import solution; assert True; print(\"warn_a\")'"}),
            _sse_tool(
                "c1_s1",
                "submit_critique",
                {
                    "status": "pass",
                    "summary": "Minor note.",
                    "findings": [
                        {
                            "id": "W1",
                            "severity": "warning",
                            "requirement": "Edge case",
                            "expected": "Handled",
                            "observed_excerpt": "warn_a",
                            "observed_exit_code": 0,
                            "location": "solution.py:1",
                            "minimal_fix_direction": "Check edge case",
                            "evidence_call_ids": ["c1_b1"],
                        }
                    ],
                },
            ),
            _sse_tool("p_aux", "bash", {"command": "echo write_check"}),
            _sse_text("Wrote auxiliary check.py only; solution.py unchanged."),
        ],
    )
    assert rep_a["critic_r2_started"] is False
    assert rep_a["critic_r2_not_started_reason"] == "no_candidate_change"
    assert rep_a["candidate_scope_status"] == "determined"
    assert "check.py" in rep_a["auxiliary_paths"]
    assert "methodology.md" in rep_a["auxiliary_paths"]
    assert rep_a["deliverable_paths"] == ["solution.py"]
    assert rep_a["critic_final_candidate_reviewed"] is True

    # Case B: Explicitly required `result.log` MUST override `.log` exclusion, trigger R2,
    # AND mark final_candidate_reviewed=False if edited again after R2 (C10 + C12)!
    work_b = tmp_path / "work_b"
    work_b.mkdir()
    instr_b = "Compute metrics and deliver `result.log`."
    t0_b = _run_probe(work_b, instr_b)
    (work_b / "result.log").write_text("score=0.5\n", encoding="utf-8")
    c1_b = _run_probe(work_b, instr_b)
    (work_b / "result.log").write_text("score=0.9\n", encoding="utf-8")
    c2_b = _run_probe(work_b, instr_b)
    (work_b / "result.log").write_text("score=1.0\n", encoding="utf-8")
    cf_b = _run_probe(work_b, instr_b)

    env_b = ScriptedAlwaysReportEnv(
        candidate_probes=[t0_b, c1_b, c2_b, cf_b],
        commands={
            "python3 -c 'from pathlib import Path; assert Path(\"result.log\").exists(); print(\"bad_log_val\")'": TerminalExecResult(stdout="bad_log_val\n", return_code=1),
            "echo update_log_1": TerminalExecResult(stdout="ok\n", return_code=0),
            "python3 -c 'from pathlib import Path; assert Path(\"result.log\").exists(); print(\"r2_log_ok\")'": TerminalExecResult(stdout="r2_log_ok\n", return_code=0),
            "echo update_log_2": TerminalExecResult(stdout="ok\n", return_code=0),
        },
    )
    rep_b, *_ = await run_always_report_trial_offline(
        tmp_path,
        instruction=instr_b,
        env=env_b,
        logs_subdir="p01_explicit_log",
        sse_queue=[
            _sse_text("Done."),
            _sse_tool("r1_b1", "bash", {"command": "python3 -c 'from pathlib import Path; assert Path(\"result.log\").exists(); print(\"bad_log_val\")'"}),
            _sse_tool(
                "r1_s1",
                "submit_critique",
                {
                    "status": "fail",
                    "summary": "Score too low in result.log.",
                    "findings": [
                        {
                            "id": "B1",
                            "severity": "blocking",
                            "requirement": "Deliver valid result.log",
                            "expected": "score>=0.9",
                            "observed_excerpt": "bad_log_val",
                            "observed_exit_code": 1,
                            "location": "result.log:1",
                            "minimal_fix_direction": "Recompute score",
                            "evidence_call_ids": ["r1_b1"],
                        }
                    ],
                },
            ),
            _sse_tool("p_fix1", "bash", {"command": "echo update_log_1"}),
            _sse_text("Updated result.log."),
            _sse_tool("r2_b1", "bash", {"command": "python3 -c 'from pathlib import Path; assert Path(\"result.log\").exists(); print(\"r2_log_ok\")'"}),
            _sse_tool("r2_s1", "submit_critique", {"status": "pass", "summary": "result.log passes."}),
            _sse_tool("p_fix2", "bash", {"command": "echo update_log_2"}),
            _sse_text("Tweaked result.log post-R2."),
        ],
    )
    assert rep_b["critic_r2_started"] is True
    assert rep_b["critic_r2_candidate_changed"] is True
    assert "result.log" in rep_b["deliverable_paths"]
    assert rep_b["critic_rounds_completed"] == 2
    assert rep_b["critic_final_candidate_reviewed"] is False

    # Case C: Closed scope (`only deliver solution.py`) + unrecognized new file -> ambiguous, skips R2!
    work_c = tmp_path / "work_c"
    work_c.mkdir()
    instr_c = "Only deliver `solution.py`."
    t0_c = _run_probe(work_c, instr_c)
    (work_c / "solution.py").write_text("v=1\n", encoding="utf-8")
    c1_c = _run_probe(work_c, instr_c)
    (work_c / "mystery_artifact.dat").write_text("opaque\n", encoding="utf-8")
    c2_c = _run_probe(work_c, instr_c)

    env_c = ScriptedAlwaysReportEnv(
        candidate_probes=[t0_c, c1_c, c2_c],
        commands={
            "python3 -c 'import solution; assert True; print(\"r1_ok_c\")'": TerminalExecResult(stdout="r1_ok_c\n", return_code=0),
            "echo create_mystery": TerminalExecResult(stdout="ok\n", return_code=0),
        },
    )
    rep_c, *_ = await run_always_report_trial_offline(
        tmp_path,
        instruction=instr_c,
        env=env_c,
        logs_subdir="p01_ambiguous",
        sse_queue=[
            _sse_text("Done."),
            _sse_tool("c1_b1", "bash", {"command": "python3 -c 'import solution; assert True; print(\"r1_ok_c\")'"}),
            _sse_tool("c1_s1", "submit_critique", {"status": "pass", "summary": "OK."}),
            _sse_tool("p_m", "bash", {"command": "echo create_mystery"}),
            _sse_text("Created mystery_artifact.dat."),
        ],
    )
    assert rep_c["critic_r2_started"] is False
    assert rep_c["critic_r2_not_started_reason"] == "candidate_scope_ambiguous"
    assert rep_c["candidate_scope_status"] == "ambiguous"
    assert "mystery_artifact.dat" in rep_c["unknown_paths"]
    assert rep_c["critic_final_candidate_reviewed"] == "unknown"

    # Case D: Explicitly specified deliverable path OUTSIDE `pwd` (`/output/result.log`) is
    # extracted into `explicit_external_paths`, included in probe script, and triggers R2!
    instr_d = "Write the final summary to `/output/result.log`."
    scope_d = extract_task_candidate_scope(instr_d)
    assert "/output/result.log" in scope_d.explicit_external_paths
    assert "/output/result.log" in scope_d.explicit_paths
    probe_script_d = build_candidate_manifest_probe_script(
        explicit_paths=scope_d.explicit_paths,
        explicit_basenames=scope_d.explicit_basenames,
        extra_target_paths=scope_d.explicit_external_paths,
    )
    assert "/output/result.log" in probe_script_d
    t0_d = make_candidate_probe_stdout({"src.py": file_entry("v0\n")}, roots=("/app",))
    c1_d = make_candidate_probe_stdout(
        {"src.py": file_entry("v0\n"), "/output/result.log": file_entry("v1\n")},
        roots=("/app", "/output/result.log"),
    )
    c2_d = make_candidate_probe_stdout(
        {"src.py": file_entry("v0\n"), "/output/result.log": file_entry("v2\n")},
        roots=("/app", "/output/result.log"),
    )
    env_d = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=t0_d, return_code=0),
            TerminalExecResult(stdout=c1_d, return_code=0),
            TerminalExecResult(stdout=c2_d, return_code=0),
        ],
        commands={
            "python3 -c 'from pathlib import Path; assert Path(\"/output/report.txt\").exists(); print(\"ext_bad\")'": TerminalExecResult(stdout="ext_bad\n", return_code=1),
            "echo fix_ext": TerminalExecResult(stdout="ok\n", return_code=0),
            "python3 -c 'from pathlib import Path; assert Path(\"/output/report.txt\").exists(); print(\"ext_ok\")'": TerminalExecResult(stdout="ext_ok\n", return_code=0),
        },
    )
    rep_d, *_ = await run_always_report_trial_offline(
        tmp_path,
        instruction=instr_d,
        env=env_d,
        logs_subdir="p01_external_log",
        sse_queue=[
            _sse_text("Wrote /output/result.log."),
            _sse_tool("r1_b1", "bash", {"command": "python3 -c 'from pathlib import Path; assert Path(\"/output/report.txt\").exists(); print(\"ext_bad\")'"}),
            _sse_tool(
                "r1_s1",
                "submit_critique",
                {
                    "status": "fail",
                    "summary": "External output wrong.",
                    "findings": [
                        {
                            "id": "B1",
                            "severity": "blocking",
                            "requirement": "Write valid /output/result.log",
                            "expected": "v2",
                            "observed_excerpt": "ext_bad",
                            "observed_exit_code": 1,
                            "location": "/output/result.log:1",
                            "minimal_fix_direction": "Rewrite /output/result.log",
                            "evidence_call_ids": ["r1_b1"],
                        }
                    ],
                },
            ),
            _sse_tool("p_ext", "bash", {"command": "echo fix_ext"}),
            _sse_text("Fixed /output/result.log."),
            _sse_tool("r2_b1", "bash", {"command": "python3 -c 'from pathlib import Path; assert Path(\"/output/report.txt\").exists(); print(\"ext_ok\")'"}),
            _sse_tool("r2_s1", "submit_critique", {"status": "pass", "summary": "External output verified."}),
            _sse_text("Finalized."),
        ],
    )
    assert rep_d["critic_r2_started"] is True
    assert rep_d["critic_r2_candidate_changed"] is True
    assert "/output/result.log" in rep_d["deliverable_paths"]


# ---------------------------------------------------------------------------
# C12: Parent Modifies Deliverable AGAIN After R2 -> final_candidate_reviewed=False, No R3
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c12_post_r2_parent_edit_marks_final_candidate_unreviewed_without_r3(
    tmp_path: Path,
) -> None:
    t0 = make_candidate_probe_stdout({"solution.py": file_entry("v0\n")})
    c1 = make_candidate_probe_stdout({"solution.py": file_entry("v1\n")})
    c2 = make_candidate_probe_stdout({"solution.py": file_entry("v2\n")})
    c_final = make_candidate_probe_stdout({"solution.py": file_entry("v3_after_r2\n")})

    # T0, C1, C2 (R2 admission), C_final (post-R2 edit check!)
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=t0, return_code=0),
            TerminalExecResult(stdout=c1, return_code=0),
            TerminalExecResult(stdout=c2, return_code=0),
            TerminalExecResult(stdout=c_final, return_code=0),
        ],
        commands={
            "python3 -c 'import solution; assert False; print(\"r1_bug\")'": TerminalExecResult(stdout="r1_bug\n", return_code=1),
            "echo fix_1": TerminalExecResult(stdout="ok\n", return_code=0),
            "python3 -c 'import solution; assert True; print(\"r2_warn_note\")'": TerminalExecResult(
                stdout="r2_warn_note\n", return_code=0
            ),
            "echo fix_2_after_r2": TerminalExecResult(stdout="ok\n", return_code=0),
        },
    )
    report, _m, _reqs, _events, logs_dir, _ctx = await run_always_report_trial_offline(
        tmp_path,
        instruction="Fix solution.py.",
        env=env,
        sse_queue=[
            _sse_text("v1 done."),
            _sse_tool("r1_b1", "bash", {"command": "python3 -c 'import solution; assert False; print(\"r1_bug\")'"}),
            _sse_tool(
                "r1_s1",
                "submit_critique",
                {
                    "status": "fail",
                    "summary": "Bug in v1.",
                    "findings": [
                        {
                            "id": "B1",
                            "severity": "blocking",
                            "requirement": "Fix bug",
                            "expected": "No bug",
                            "observed_excerpt": "r1_bug",
                            "observed_exit_code": 1,
                            "location": "solution.py:1",
                            "minimal_fix_direction": "Patch v1",
                            "evidence_call_ids": ["r1_b1"],
                        }
                    ],
                },
            ),
            _sse_tool("p1", "bash", {"command": "echo fix_1"}),
            _sse_text("v2 ready."),
            _sse_tool("r2_b1", "bash", {"command": "python3 -c 'import solution; assert True; print(\"r2_warn_note\")'"}),
            _sse_tool(
                "r2_s1",
                "submit_critique",
                {
                    "status": "pass",
                    "summary": "v2 passes with minor warning.",
                    "findings": [
                        {
                            "id": "W2",
                            "severity": "warning",
                            "requirement": "Polish edge",
                            "expected": "Polished",
                            "observed_excerpt": "r2_warn_note",
                            "observed_exit_code": 0,
                            "location": "solution.py:1",
                            "minimal_fix_direction": "Optional polish",
                            "evidence_call_ids": ["r2_b1"],
                        }
                    ],
                },
            ),
            # Parent edits AGAIN after R2 -> trial ends cleanly with NO R3 and unreviewed flag!
            _sse_tool("p2", "bash", {"command": "echo fix_2_after_r2"}),
            _sse_text("Applied final polish after R2."),
        ],
    )
    assert report["outcome"]["run_status"] == "completed"
    assert report["critic_rounds_started"] == 2
    assert report["critic_rounds_completed"] == 2
    assert report["critic_final_candidate_reviewed"] is False
    assert report["critic_last_reviewed_candidate_sha256"] != report["critic_final_candidate_sha256"]
    idx = json.loads((logs_dir / "critic" / "index.json").read_text(encoding="utf-8"))
    assert idx["candidate_lifecycle"]["final_candidate_reviewed"] is False


# ---------------------------------------------------------------------------
# Round-2 Review Regressions: P0.1, P0.2, P0.3, P1.1
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r2_p01_finding_id_sanitization_collision_and_internal_id_binding(
    tmp_path: Path,
) -> None:
    from stellarweaver.runtime.critic import AlwaysReportCriticFinding

    # 1) Submission validator rejects two IDs that collide after whitespace sanitization ("W  1" vs "W 1").
    r_b1 = ToolResult(
        "b1",
        "op1",
        "bash",
        "ok",
        "exit_code=0\noutputOne",
        {
            "command": "python3 -c 'import solution; assert True; print(\"outputOne\")'",
            "exit_code": 0,
            "stdout": "outputOne\n",
            "stderr": "",
            "timed_out": False,
        },
    )
    r_b2 = ToolResult(
        "b2",
        "op2",
        "bash",
        "ok",
        "exit_code=0\noutputTwo",
        {
            "command": "python3 -c 'import solution; assert True; print(\"outputTwo\")'",
            "exit_code": 0,
            "stdout": "outputTwo\n",
            "stderr": "",
            "timed_out": False,
        },
    )
    colliding = AlwaysReportSubmitCritiqueArgs.model_validate(
        {
            "status": "pass",
            "summary": "Two warnings whose IDs collapse after sanitization",
            "findings": [
                {
                    "id": "W  1",
                    "severity": "warning",
                    "requirement": "Check output one",
                    "expected": "clean",
                    "observed_excerpt": "outputOne",
                    "observed_exit_code": 0,
                    "location": "solution.py:1",
                    "minimal_fix_direction": "Inspect one",
                    "evidence_call_ids": ["b1"],
                },
                {
                    "id": "W 1",
                    "severity": "warning",
                    "requirement": "Check output two",
                    "expected": "clean",
                    "observed_excerpt": "outputTwo",
                    "observed_exit_code": 0,
                    "location": "solution.py:2",
                    "minimal_fix_direction": "Inspect two",
                    "evidence_call_ids": ["b2"],
                },
            ],
        }
    )
    ok_col, reason_col, _u, _m = validate_always_report_submission(colliding, [r_b1, r_b2])
    assert not ok_col
    assert "duplicate" in reason_col.lower() and "w 1" in reason_col.lower()

    # 2) Even if two findings somehow carry identical display IDs, handoff rendering binds receipts
    # strictly from each finding's directly attached `evidence_call_ids` and immutable `internal_id`.
    f1 = AlwaysReportCriticFinding(
        id="W 1",
        severity="warning",
        requirement="Check one",
        expected="ok",
        observed_excerpt="outputOne",
        observed_exit_code=0,
        location="solution.py:1",
        minimal_fix_direction="Fix one",
        evidence_call_ids=("b1",),
        internal_id="r1_f001",
        reviewer_id="W  1",
    )
    f2 = AlwaysReportCriticFinding(
        id="W 1",
        severity="warning",
        requirement="Check two",
        expected="ok",
        observed_excerpt="outputTwo",
        observed_exit_code=0,
        location="solution.py:2",
        minimal_fix_direction="Fix two",
        evidence_call_ids=("b2",),
        internal_id="r1_f002",
        reviewer_id="W 1",
    )
    formatted = format_always_report_handoff(
        round_index=1,
        report_id="r1-p01-test",
        status="pass",
        summary="Distinct internal IDs with colliding display IDs",
        inconclusive_reason=None,
        candidate_sha256="a" * 64,
        provenance_status="verified",
        blocking_items=(),
        warning_items=[(f1, f1.evidence_call_ids), (f2, f2.evidence_call_ids)],
        usable_receipts={"b1": r_b1, "b2": r_b2},
        verified_requirements=(),
        unverified_risks=(),
        missing_verifications=(),
        finding_evidence_kinds={"r1_f001": "output_excerpt", "r1_f002": "output_excerpt"},
    )
    handoff_msg = formatted.text
    pos_b1 = handoff_msg.index("1. [W 1]")
    pos_b2 = handoff_msg.index("2. [W 1]")
    block_one = handoff_msg[pos_b1:pos_b2]
    block_two = handoff_msg[pos_b2:]
    assert "receipt [b1]" in block_one and "outputOne" in block_one
    assert "receipt [b2]" not in block_one
    assert "receipt [b2]" in block_two and "outputTwo" in block_two
    assert "receipt [b1]" not in block_two

    # 3) Real offline Harbor run: colliding "W  1" + "W 1" is rejected by submit_critique and
    # NEVER produces cross-bound r1.json or handoff message!
    snap = make_candidate_probe_stdout({"solution.py": file_entry("def f(): return 1\n")})
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
        ],
        commands={
            "python3 -c 'import solution; assert True; print(\"outputOne\")'": TerminalExecResult(
                stdout="outputOne\n", return_code=0
            ),
            "python3 -c 'import solution; assert True; print(\"outputTwo\")'": TerminalExecResult(
                stdout="outputTwo\n", return_code=0
            ),
        },
    )
    report, _m2, reqs, _ev, logs_dir, _ctx = await run_always_report_trial_offline(
        tmp_path,
        instruction="Verify solution.py.",
        env=env,
        logs_subdir="r2_p01",
        sse_queue=[
            _sse_text("Done."),
            _sse_tool(
                "b1",
                "bash",
                {"command": "python3 -c 'import solution; assert True; print(\"outputOne\")'"},
            ),
            _sse_tool(
                "b2",
                "bash",
                {"command": "python3 -c 'import solution; assert True; print(\"outputTwo\")'"},
            ),
            _sse_tool("s1", "submit_critique", colliding.model_dump()),
            _sse_tool(
                "s2",
                "submit_critique",
                {
                    "status": "pass",
                    "summary": "Fixed unique IDs after validator rejection.",
                    "findings": [
                        {
                            "id": "W  1",
                            "severity": "warning",
                            "requirement": "Check output one",
                            "expected": "clean",
                            "observed_excerpt": "outputOne",
                            "observed_exit_code": 0,
                            "location": "solution.py:1",
                            "minimal_fix_direction": "Inspect one",
                            "evidence_call_ids": ["b1"],
                        },
                        {
                            "id": "W 2",
                            "severity": "warning",
                            "requirement": "Check output two",
                            "expected": "clean",
                            "observed_excerpt": "outputTwo",
                            "observed_exit_code": 0,
                            "location": "solution.py:2",
                            "minimal_fix_direction": "Inspect two",
                            "evidence_call_ids": ["b2"],
                        },
                    ],
                },
            ),
            _sse_text("Reviewed unique findings."),
        ],
    )
    assert report["critic_rounds_completed"] == 1
    r1_doc = json.loads((logs_dir / "critic" / "r1.json").read_text(encoding="utf-8"))
    by_excerpt = {f["observed_excerpt"]: f for f in r1_doc["findings"]}
    assert by_excerpt["outputOne"]["evidence_call_ids"] == ["b1"]
    assert by_excerpt["outputOne"]["internal_finding_id"] == "r1_f001"
    assert by_excerpt["outputOne"]["reviewer_finding_id"] == "W 1"
    assert by_excerpt["outputTwo"]["evidence_call_ids"] == ["b2"]
    assert by_excerpt["outputTwo"]["internal_finding_id"] == "r1_f002"
    parent_reqs = [r for r in reqs if not _is_critic_request(r)]
    body = parent_reqs[-1]["messages"][-1]["content"]
    pos_h1 = body.index("1. [W 1]")
    pos_h2 = body.index("2. [W 2]")
    assert "receipt [b1]" in body[pos_h1:pos_h2] and "outputOne" in body[pos_h1:pos_h2]
    assert "receipt [b2]" in body[pos_h2:] and "outputTwo" in body[pos_h2:]


@pytest.mark.asyncio
async def test_r2_p02_task_scope_local_role_binding_and_exact_path_priority(
    tmp_path: Path,
) -> None:
    from stellarweaver.runtime.critic_always_report import (
        classify_candidate_scope,
        extract_task_candidate_scope,
        parse_candidate_manifest_output,
    )

    # 1) Single sentence containing BOTH deliverable and auxiliary script.
    scope_mix = extract_task_candidate_scope(
        "Only deliver solution.py and use helper script check.py."
    )
    assert "solution.py" in scope_mix.explicit_paths
    assert "check.py" in scope_mix.explicit_auxiliary_paths
    assert "solution.py" not in scope_mix.explicit_auxiliary_paths
    assert scope_mix.closed_deliverable_scope is True
    assert scope_mix.scope_parse_conflict is False

    # 2) Same basename in different subdirectories: exact full path wins cleanly!
    scope_same_base = extract_task_candidate_scope(
        "Use tools/check.py as an auxiliary script. Only deliver src/check.py."
    )
    assert "src/check.py" in scope_same_base.explicit_paths
    assert "tools/check.py" in scope_same_base.explicit_auxiliary_paths
    assert scope_same_base.scope_parse_conflict is False

    t0_sb = parse_candidate_manifest_output(
        make_candidate_probe_stdout(
            {"src/check.py": file_entry("v0\n"), "tools/check.py": file_entry("h0\n")}
        ),
        return_code=0,
    )
    c1_sb = parse_candidate_manifest_output(
        make_candidate_probe_stdout(
            {"src/check.py": file_entry("v1\n"), "tools/check.py": file_entry("h1\n")}
        ),
        return_code=0,
    )
    cls_sb = classify_candidate_scope(t0_sb, c1_sb, scope_same_base)
    assert cls_sb.candidate_scope_status == "determined"
    assert cls_sb.deliverable_paths == ("src/check.py",)
    assert cls_sb.auxiliary_paths == ("tools/check.py",)

    # 3) Conflicting declarations on same path -> ambiguous!
    scope_conflict = extract_task_candidate_scope(
        "Deliver solution.py. Do not deliver solution.py."
    )
    assert scope_conflict.scope_parse_conflict is True
    c_conf = parse_candidate_manifest_output(
        make_candidate_probe_stdout({"solution.py": file_entry("v1\n")}),
        return_code=0,
    )
    cls_conf = classify_candidate_scope(c_conf, c_conf, scope_conflict)
    assert cls_conf.candidate_scope_status == "ambiguous"

    # 4) Closed deliverable scope with 0 deliverables -> ambiguous (NEVER determined)!
    scope_empty = extract_task_candidate_scope("Only deliver nonexistent.py.")
    c_only_aux = parse_candidate_manifest_output(
        make_candidate_probe_stdout({"check.py": file_entry("aux\n")}),
        return_code=0,
    )
    cls_empty = classify_candidate_scope(None, c_only_aux, scope_empty)
    assert cls_empty.candidate_scope_status == "ambiguous"
    assert cls_empty.candidate_scope_reason == "closed_scope_empty_deliverables"

    # 5) Real offline Harbor run for case (1): editing solution.py MUST trigger R2!
    t0 = make_candidate_probe_stdout({"solution.py": file_entry("v0\n")})
    c1 = make_candidate_probe_stdout(
        {"solution.py": file_entry("v1_bug\n"), "check.py": file_entry("helper1\n")}
    )
    c2 = make_candidate_probe_stdout(
        {"solution.py": file_entry("v2_fixed\n"), "check.py": file_entry("helper1\n")}
    )
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=t0, return_code=0),
            TerminalExecResult(stdout=c1, return_code=0),
            TerminalExecResult(stdout=c2, return_code=0),
        ],
        commands={
            "python3 -c 'import solution; assert False; print(\"bug_v1\")'": TerminalExecResult(
                stdout="bug_v1\n", return_code=1
            ),
            "echo fix_solution": TerminalExecResult(stdout="ok\n", return_code=0),
            "python3 -c 'import solution; assert True; print(\"ok_v2\")'": TerminalExecResult(
                stdout="ok_v2\n", return_code=0
            ),
        },
    )
    report, _m, _reqs, _ev, logs_dir, _ctx = await run_always_report_trial_offline(
        tmp_path,
        instruction="Only deliver solution.py and use helper script check.py.",
        env=env,
        logs_subdir="r2_p02",
        sse_queue=[
            _sse_text("v1 done."),
            _sse_tool(
                "r1_b1",
                "bash",
                {"command": "python3 -c 'import solution; assert False; print(\"bug_v1\")'"},
            ),
            _sse_tool(
                "r1_s1",
                "submit_critique",
                {
                    "status": "fail",
                    "summary": "Bug in solution.py",
                    "findings": [
                        {
                            "id": "B1",
                            "severity": "blocking",
                            "requirement": "Fix solution.py",
                            "expected": "ok",
                            "observed_excerpt": "bug_v1",
                            "observed_exit_code": 1,
                            "location": "solution.py:1",
                            "minimal_fix_direction": "Patch solution.py",
                            "evidence_call_ids": ["r1_b1"],
                        }
                    ],
                },
            ),
            _sse_tool("p1", "bash", {"command": "echo fix_solution"}),
            _sse_text("Fixed solution.py."),
            _sse_tool(
                "r2_b1",
                "bash",
                {"command": "python3 -c 'import solution; assert True; print(\"ok_v2\")'"},
            ),
            _sse_tool("r2_s1", "submit_critique", {"status": "pass", "summary": "v2 verified."}),
            _sse_text("Done."),
        ],
    )
    assert report["critic_rounds_started"] == 2
    assert report["critic_rounds_completed"] == 2
    assert report["critic_final_candidate_reviewed"] is True
    r1_doc = json.loads((logs_dir / "critic" / "r1.json").read_text(encoding="utf-8"))
    assert r1_doc["identity"]["candidate_scope"]["deliverable_paths"] == ["solution.py"]
    assert r1_doc["identity"]["candidate_scope"]["auxiliary_paths"] == ["check.py"]


@pytest.mark.asyncio
async def test_r2_p03_ambiguous_scope_symmetry_on_unknown_deletion_and_mixed_change(
    tmp_path: Path,
) -> None:
    from stellarweaver.runtime.critic_always_report import (
        classify_candidate_scope,
        compare_candidate_scope,
        extract_task_candidate_scope,
        parse_candidate_manifest_output,
    )

    scope = extract_task_candidate_scope("Only deliver solution.py.")
    t0_m = parse_candidate_manifest_output(
        make_candidate_probe_stdout({"solution.py": file_entry("v0\n")}), return_code=0
    )
    c_det_1 = classify_candidate_scope(
        t0_m,
        parse_candidate_manifest_output(
            make_candidate_probe_stdout({"solution.py": file_entry("v1\n")}), return_code=0
        ),
        scope,
    )
    c_det_2 = classify_candidate_scope(
        t0_m,
        parse_candidate_manifest_output(
            make_candidate_probe_stdout({"solution.py": file_entry("v2\n")}), return_code=0
        ),
        scope,
    )
    c_det_aux = classify_candidate_scope(
        t0_m,
        parse_candidate_manifest_output(
            make_candidate_probe_stdout(
                {"solution.py": file_entry("v1\n"), "debug_tmp.log": file_entry("log\n")}
            ),
            return_code=0,
        ),
        scope,
    )
    c_amb_1 = classify_candidate_scope(
        t0_m,
        parse_candidate_manifest_output(
            make_candidate_probe_stdout(
                {"solution.py": file_entry("v1\n"), "mystery.bin": file_entry("u1\n")}
            ),
            return_code=0,
        ),
        scope,
    )
    c_amb_2 = classify_candidate_scope(
        t0_m,
        parse_candidate_manifest_output(
            make_candidate_probe_stdout(
                {"solution.py": file_entry("v2\n"), "mystery.bin": file_entry("u2\n")}
            ),
            return_code=0,
        ),
        scope,
    )
    c_inc = classify_candidate_scope(t0_m, None, scope)

    # Unit matrix for unified compare_candidate_scope (all 5 outcomes).
    assert compare_candidate_scope(c_det_1, c_det_1).outcome == "UNCHANGED"
    assert compare_candidate_scope(c_det_1, c_det_aux).outcome == "AUXILIARY_ONLY"
    assert compare_candidate_scope(c_det_1, c_det_2).outcome == "DELIVERABLE_CHANGED"
    assert compare_candidate_scope(c_amb_1, c_det_1).outcome == "AMBIGUOUS"
    assert compare_candidate_scope(c_det_1, c_amb_2).outcome == "AMBIGUOUS"
    assert compare_candidate_scope(c_det_1, c_inc).outcome == "INCOMPLETE"

    # Case A: Unknown file `mystery.bin` deleted between C1 (ambiguous) and C2 (determined).
    # MUST NOT trigger R2 AND MUST NOT mark final_candidate_reviewed=True!
    t0_s = make_candidate_probe_stdout({"solution.py": file_entry("v0\n")})
    c1_s = make_candidate_probe_stdout(
        {"solution.py": file_entry("v1\n"), "mystery.bin": file_entry("u1\n")}
    )
    c2_s = make_candidate_probe_stdout({"solution.py": file_entry("v1\n")})
    env_del = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=t0_s, return_code=0),
            TerminalExecResult(stdout=c1_s, return_code=0),
            TerminalExecResult(stdout=c2_s, return_code=0),
        ],
        commands={
            "python3 -c 'import solution; assert True; print(\"warn_u1\")'": TerminalExecResult(
                stdout="warn_u1\n", return_code=0
            ),
            "rm -f mystery.bin": TerminalExecResult(stdout="", return_code=0),
        },
    )
    rep_del, _m1, _r1, _e1, _l1, _c1 = await run_always_report_trial_offline(
        tmp_path,
        instruction="Only deliver solution.py.",
        env=env_del,
        logs_subdir="r2_p03_del",
        sse_queue=[
            _sse_text("v1 done."),
            _sse_tool(
                "r1_b1",
                "bash",
                {"command": "python3 -c 'import solution; assert True; print(\"warn_u1\")'"},
            ),
            _sse_tool(
                "r1_s1",
                "submit_critique",
                {
                    "status": "pass",
                    "summary": "Warning on mystery file",
                    "findings": [
                        {
                            "id": "W1",
                            "severity": "warning",
                            "requirement": "Check mystery.bin",
                            "expected": "Clean",
                            "observed_excerpt": "warn_u1",
                            "observed_exit_code": 0,
                            "location": "solution.py:1",
                            "minimal_fix_direction": "Verify cleanup",
                            "evidence_call_ids": ["r1_b1"],
                        }
                    ],
                },
            ),
            _sse_tool("p1", "bash", {"command": "rm -f mystery.bin"}),
            _sse_text("Removed mystery.bin."),
        ],
    )
    assert rep_del["critic_rounds_started"] == 1
    assert rep_del["critic_r2_started"] is False
    assert rep_del["critic_r2_not_started_reason"] == "candidate_scope_ambiguous"
    assert rep_del["critic_final_candidate_reviewed"] == "unknown"

    # Case B: Both `solution.py` AND new `mystery.bin` changed in C2 (determined -> ambiguous).
    # MUST NOT bypass ambiguity into R2, AND final_candidate_reviewed == "unknown"!
    c1_b = make_candidate_probe_stdout({"solution.py": file_entry("v1\n")})
    c2_b = make_candidate_probe_stdout(
        {"solution.py": file_entry("v2\n"), "mystery.bin": file_entry("u2\n")}
    )
    env_mix = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=t0_s, return_code=0),
            TerminalExecResult(stdout=c1_b, return_code=0),
            TerminalExecResult(stdout=c2_b, return_code=0),
        ],
        commands={
            "python3 -c 'import solution; assert False; print(\"bug_v1\")'": TerminalExecResult(
                stdout="bug_v1\n", return_code=1
            ),
            "echo edit_both": TerminalExecResult(stdout="ok\n", return_code=0),
        },
    )
    rep_mix, _m2, _r2, _e2, _l2, _c2 = await run_always_report_trial_offline(
        tmp_path,
        instruction="Only deliver solution.py.",
        env=env_mix,
        logs_subdir="r2_p03_mix",
        sse_queue=[
            _sse_text("v1 done."),
            _sse_tool(
                "r1_b1",
                "bash",
                {"command": "python3 -c 'import solution; assert False; print(\"bug_v1\")'"},
            ),
            _sse_tool(
                "r1_s1",
                "submit_critique",
                {
                    "status": "fail",
                    "summary": "Bug in v1",
                    "findings": [
                        {
                            "id": "B1",
                            "severity": "blocking",
                            "requirement": "Fix bug",
                            "expected": "ok",
                            "observed_excerpt": "bug_v1",
                            "observed_exit_code": 1,
                            "location": "solution.py:1",
                            "minimal_fix_direction": "Patch",
                            "evidence_call_ids": ["r1_b1"],
                        }
                    ],
                },
            ),
            _sse_tool("p1", "bash", {"command": "echo edit_both"}),
            _sse_text("Updated solution.py and created mystery.bin."),
        ],
    )
    assert rep_mix["critic_rounds_started"] == 1
    assert rep_mix["critic_r2_started"] is False
    assert rep_mix["critic_r2_not_started_reason"] == "candidate_scope_ambiguous"
    assert rep_mix["critic_final_candidate_reviewed"] == "unknown"


@pytest.mark.asyncio
async def test_r2_p11_verification_strength_pipeline_flags_shell_wrap_and_trivial_python(
    tmp_path: Path,
) -> None:
    from stellarweaver.runtime.critic_always_report import (
        classify_bash_command_details,
        classify_bash_verification_strength,
    )

    # 1) Exact Codex P1.1 command matrix: none of the shallow/trivial commands may upgrade evidence!
    shallow_cmds = [
        "pwd",
        "git status --short",
        "ls -la | head",
        "find . | wc -l",
        "python3 --version",
        'bash -lc "pwd"',
        'bash -lc "pwd; ls -la | head"',
        'python -c "print(42)"',
        "python3 -c 'print(1); print(2)'",
        "python3 - <<'EOF'\nprint(42)\nEOF",
    ]
    for cmd in shallow_cmds:
        assert classify_bash_verification_strength(cmd) == "env_exploration", (
            f"Shallow command unexpectedly upgraded: {cmd!r}"
        )

    exec_t, ev_s = classify_bash_command_details('python -c "print(42)"')
    assert exec_t == "behavioral_verification"
    assert ev_s == "env_exploration"

    assert classify_bash_verification_strength("cat solution.py") == "artifact_inspection"
    assert classify_bash_verification_strength("cat solution.py | head") == "artifact_inspection"
    assert (
        classify_bash_verification_strength(
            "python3 -c 'import solution; assert solution.f(1) == 2'"
        )
        == "independent_verification"
    )
    assert (
        classify_bash_verification_strength(
            "python3 - <<'EOF'\nimport solution\nassert solution.f(1) == 2\nEOF"
        )
        == "independent_verification"
    )

    # 2) Real offline Harbor run: `ls -la | head` + `python3 --version` + `python -c "print(42)"`
    # MUST NOT allow status="pass" (forces runtime_inconclusive)!
    snap = make_candidate_probe_stdout({"solution.py": file_entry("def f(): return 1\n")})
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
            TerminalExecResult(stdout=snap, return_code=0),
        ],
        commands={
            "ls -la | head": TerminalExecResult(stdout="solution.py\n", return_code=0),
            "python3 --version": TerminalExecResult(stdout="Python 3.12.0\n", return_code=0),
            'python -c "print(42)"': TerminalExecResult(stdout="42\n", return_code=0),
        },
    )
    report, _m, _reqs, _ev, logs_dir, _ctx = await run_always_report_trial_offline(
        tmp_path,
        instruction="Verify solution.py.",
        env=env,
        logs_subdir="r2_p11",
        sse_queue=[
            _sse_text("Done."),
            _sse_tool("c1_b1", "bash", {"command": "ls -la | head"}),
            _sse_tool("c1_b2", "bash", {"command": "python3 --version"}),
            _sse_tool("c1_b3", "bash", {"command": 'python -c "print(42)"'}),
            _sse_tool("c1_s1", "submit_critique", {"status": "pass", "summary": "Looks fine!"}),
            _sse_text("Still looks fine without real tests."),
            _sse_text('{"status":"pass","summary":"Still looks fine."}'),
            _sse_text("Acknowledged inconclusive."),
        ],
    )
    r1_doc = json.loads((logs_dir / "critic" / "r1.json").read_text(encoding="utf-8"))
    assert r1_doc["verdict"]["status"] == "inconclusive"
    assert r1_doc["verdict"]["verdict_source"] == "runtime_inconclusive"
    assert r1_doc["verdict"]["verification_strength_summary"]["substantive"] is False
    assert r1_doc["verdict"]["verification_strength_summary"]["max_strength"] == "env_exploration"
    assert report["critic_rounds_completed"] == 1
