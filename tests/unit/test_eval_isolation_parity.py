"""Offline evaluation isolation & parity verification across SWE-bench, TB4.1, and Critic."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from stellarweaver.config import AppConfig, HarnessConfig, PolicyConfig
from stellarweaver.domain import AssistantReply, ToolCall
from stellarweaver.evals.provenance import canonical_json, digest
from stellarweaver.evals.swebench import run_config_sha256
from stellarweaver.evals.terminal_bench import build_terminal_agent
from stellarweaver.providers.fake import FakeModel
from stellarweaver.runtime.critic import run_fresh_context_critic
from stellarweaver.runtime.service import build_agent
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.terminal import TerminalExecResult


class _DeterministicTerminalEnv:
    def __init__(self) -> None:
        self.commands: list[str] = []

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
    ) -> TerminalExecResult:
        del cwd, env, timeout_sec
        self.commands.append(command)
        if "__SW_CRITIC_PRE_PROBE__" in command or "python3 -c" in command:
            payload = {"snapshot": {"/app/main.py": [10, "a" * 64]}, "inventory": " M main.py"}
            return TerminalExecResult(return_code=0, stdout=json.dumps(payload), stderr="")
        return TerminalExecResult(return_code=0, stdout="ok\n", stderr="")


async def test_eval_adapters_preserve_isolation_fingerprints_tool_sequences_and_critic_handoff(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "sample.py").write_text("x = 1\n", encoding="utf-8")

    with SessionStore(repo, data_dir=tmp_path / "state") as store:
        # 1) SWE-bench baseline (profile='custom') and full (profile='swe-python') profiles
        for profile in ("custom", "swe-python"):
            cfg = AppConfig(
                policy=PolicyConfig(preset="benchmark"),
                harness=HarnessConfig(profile=profile),  # type: ignore[arg-type]
            )
            model1 = FakeModel(
                [
                    AssistantReply(
                        tool_calls=(ToolCall("r1", "read_file", '{"path":"sample.py"}'),),
                        stop_reason="tool_calls",
                    ),
                    AssistantReply("done"),
                ]
            )
            model2 = FakeModel(
                [
                    AssistantReply(
                        tool_calls=(ToolCall("r1", "read_file", '{"path":"sample.py"}'),),
                        stop_reason="tool_calls",
                    ),
                    AssistantReply("done"),
                ]
            )
            agent1 = build_agent(cfg, model1, store, interactive=False)
            agent2 = build_agent(cfg, model2, store, interactive=False)

            schemas1 = agent1.registry.schemas()
            schemas2 = agent2.registry.schemas()
            names = [s["function"]["name"] for s in schemas1]
            assert "update_plan" not in names
            assert "update_plan" not in agent1.system_prompt
            assert agent1.steering is None
            assert agent1.registry.lsp_diagnostics is None
            assert agent1.harness_config.task_plan_tool is False
            assert agent1.harness_config.post_edit_lsp_diagnostics is False
            assert agent1.harness_config.requirement_completion_gate is False
            # Deterministic fingerprints across identical builds
            assert digest(canonical_json(schemas1)) == digest(canonical_json(schemas2))
            assert digest(agent1.system_prompt.encode()) == digest(agent2.system_prompt.encode())
            settings = {"profile": profile, **cfg.harness.model_dump(), "app_config": cfg.model_dump(mode="json")}
            assert run_config_sha256(settings) == run_config_sha256(dict(settings))

            out1 = await agent1.run("inspect sample.py")
            assert out1.run_status == "completed"
            assert [r.tool_name for r in agent1.results] == ["read_file"]
            # No requirement-completion-gate reminder injected
            assert all("Requirement Completion Check" not in m.content for m in agent1.messages)

        # 2) Terminal-Bench terminal-minimal adapter: bash-only, zero interactive hooks, deterministic exec
        tb_cfg = AppConfig(
            policy=PolicyConfig(preset="benchmark"),
            harness=HarnessConfig(profile="terminal-minimal"),
        )
        tb_env = _DeterministicTerminalEnv()
        tb_model = FakeModel(
            [
                AssistantReply(
                    tool_calls=(ToolCall("b1", "bash", '{"command":"echo hi"}'),),
                    stop_reason="tool_calls",
                ),
                AssistantReply("tb done"),
            ]
        )
        tb_agent = build_terminal_agent(
            tb_cfg, tb_model, store, tb_env, stream=False  # type: ignore[arg-type]
        )
        tb_names = [s["function"]["name"] for s in tb_agent.registry.schemas()]
        assert tb_names == ["bash"]
        assert "update_plan" not in tb_agent.system_prompt
        assert tb_agent.steering is None
        assert tb_agent.registry.lsp_diagnostics is None
        assert tb_agent.harness_config.task_plan_tool is False
        assert tb_agent.harness_config.post_edit_lsp_diagnostics is False
        assert tb_agent.harness_config.requirement_completion_gate is False
        tb_out = await tb_agent.run("run echo hi")
        assert tb_out.run_status == "completed"
        assert [r.tool_name for r in tb_agent.results] == ["bash"]
        assert tb_env.commands == ["echo hi"]
        assert all("Requirement Completion Check" not in m.content for m in tb_agent.messages)

        # 3) Critic shadow & active modes: default blocking_only, deterministic non-handoff on warning-only pass
        for mode in ("shadow", "active"):
            c_cfg = AppConfig(
                policy=PolicyConfig(preset="benchmark"),
                harness=HarnessConfig(
                    profile="terminal-minimal",
                    fresh_context_critic=True,
                    fresh_context_critic_mode=mode,  # type: ignore[arg-type]
                ),
            )
            assert c_cfg.harness.fresh_context_critic_handoff_policy == "blocking_only"
            critique_args: dict[str, Any] = {
                "status": "pass",
                "summary": "No blocking defects found",
                "findings": [
                    {
                        "id": "w1",
                        "severity": "warning",
                        "requirement": "clean code",
                        "expected": "formatted",
                        "observed_excerpt": "ok",
                        "observed_exit_code": 0,
                        "location": "main.py",
                        "minimal_fix_direction": "none",
                        "evidence_call_ids": ["cb1"],
                    }
                ],
                "verified_requirements": ["ran echo check"],
                "unverified_risks": [],
            }
            c_model = FakeModel(
                [
                    AssistantReply("parent done"),
                    AssistantReply(
                        tool_calls=(ToolCall("cb1", "bash", '{"command":"echo check"}'),),
                        stop_reason="tool_calls",
                    ),
                    AssistantReply(
                        tool_calls=(ToolCall("sc1", "submit_critique", json.dumps(critique_args)),),
                        stop_reason="tool_calls",
                    ),
                ]
            )
            c_env = _DeterministicTerminalEnv()
            c_parent = build_terminal_agent(
                c_cfg, c_model, store, c_env, stream=False  # type: ignore[arg-type]
            )
            assert c_parent.steering is None
            assert c_parent.registry.lsp_diagnostics is None
            assert c_parent.harness_config.task_plan_tool is False
            assert c_parent.harness_config.requirement_completion_gate is False
            await c_parent.run("run echo hi")
            handoff = await run_fresh_context_critic(
                c_parent,
                c_env,  # type: ignore[arg-type]
                logs_dir=tmp_path / f"critic_{mode}",
                round_index=1,
                prior_findings=(),
            )
            assert handoff.status == "pass"
            assert handoff.handoff_message is None
