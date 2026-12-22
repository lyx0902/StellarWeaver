"""Unit tests for Web execution environment variable parsing and safety boundaries."""

from __future__ import annotations

import re
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from pydantic import ValidationError

from stellarweaver.config import HarnessConfig
from stellarweaver.domain import AssistantReply, JSONDict, ModelRequest
from stellarweaver.providers.fake import FakeModel
from stellarweaver.session.store import SessionStore
from stellarweaver.web import execution as web_execution
from stellarweaver.web.execution import web_harness_config, web_retry_config
from stellarweaver.web.settings import canonical_web_env_defaults
from stellarweaver.web.skills import SkillLibrary

_ENV_KEYS = tuple(canonical_web_env_defaults().keys())


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_web_execution_defaults_internalize_mature_capabilities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_env(monkeypatch)
    project_repair = web_harness_config(repair=True, development_tools=True, chat=False)
    pure_chat = web_harness_config(repair=False, development_tools=False, chat=True)
    retry = web_retry_config()

    # Project repair gets all non-conflicting mature capabilities built-in by default.
    assert project_repair.profile == "custom"
    assert project_repair.development_tools is True
    assert project_repair.issue_navigation is True
    assert project_repair.navigation_prefilter is True
    assert project_repair.import_aware_repomap is True
    assert project_repair.parallel_read_tools is True
    assert project_repair.task_plan_tool is True
    assert project_repair.subagent_exploration is True
    assert project_repair.multi_edit_tools is True
    assert project_repair.multi_file_apply is True
    assert project_repair.post_edit_syntax_hook is True
    assert project_repair.post_edit_lsp_diagnostics is True
    assert project_repair.include_linter is True
    assert project_repair.scoped_test_grants is True
    assert project_repair.incremental_sandbox_snapshots is True
    assert project_repair.smart_tool_truncation is True
    assert project_repair.calibrated_context_budget is True
    assert project_repair.sticky_context_checkpoint is True
    assert project_repair.protect_fresh_tool_output is True
    assert project_repair.soft_test_failure_reminder is True
    assert project_repair.requirement_completion_gate is True
    assert project_repair.pipeline_metrics is True
    assert project_repair.stream_repetition_detection is True
    assert project_repair.max_length_continuations == 3
    assert project_repair.repeated_failure_soft_threshold == 3
    assert project_repair.repeated_failure_hard_threshold == 6
    assert retry.max_retries == 4

    # Conflicting / superseded / benchmark-only flags remain OFF by default.
    assert project_repair.repair_controller == "off"
    assert project_repair.patch_staging is False
    assert project_repair.task_evidence is False
    assert project_repair.budget_guidance is False
    assert project_repair.benchmark_allow_denied_tool_continue is False

    # Pure chat keeps context/streaming resilience ON, while disabling code-engineering tools.
    assert pure_chat.smart_tool_truncation is True
    assert pure_chat.calibrated_context_budget is True
    assert pure_chat.sticky_context_checkpoint is True
    assert pure_chat.protect_fresh_tool_output is True
    assert pure_chat.stream_repetition_detection is True
    assert pure_chat.issue_navigation is False
    assert pure_chat.task_plan_tool is False
    assert pure_chat.subagent_exploration is False
    assert pure_chat.multi_edit_tools is False
    assert pure_chat.multi_file_apply is False
    assert pure_chat.post_edit_lsp_diagnostics is False
    assert pure_chat.scoped_test_grants is False
    assert pure_chat.requirement_completion_gate is False

    # Shared HarnessConfig class defaults remain strictly unchanged for eval isolation.
    shared = HarnessConfig()
    assert shared.issue_navigation is False
    assert shared.post_edit_lsp_diagnostics is False
    assert shared.requirement_completion_gate is False
    assert shared.max_length_continuations == 0
    assert shared.stream_repetition_detection is False


def test_web_execution_env_overrides_still_allow_hot_disable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("SW_WEB_INCLUDE_LINTER", "0")
    monkeypatch.setenv("SW_WEB_SOFT_TEST_FAILURE_REMINDER", "0")
    monkeypatch.setenv("SW_WEB_POST_EDIT_LSP_DIAGNOSTICS", "0")
    monkeypatch.setenv("SW_WEB_SCOPED_TEST_GRANTS", "0")
    monkeypatch.setenv("SW_WEB_MAX_LENGTH_CONTINUATIONS", "0")
    monkeypatch.setenv("SW_WEB_STREAM_REPETITION_DETECTION", "0")
    monkeypatch.setenv("SW_WEB_REPEATED_FAILURE_SOFT_THRESHOLD", "2")
    monkeypatch.setenv("SW_WEB_REPEATED_FAILURE_HARD_THRESHOLD", "4")
    monkeypatch.setenv("SW_WEB_MAX_RETRIES", "2")

    harness = web_harness_config(repair=True, development_tools=True)
    retry = web_retry_config()

    assert harness.include_linter is False
    assert harness.soft_test_failure_reminder is False
    assert harness.post_edit_lsp_diagnostics is False
    assert harness.scoped_test_grants is False
    assert harness.max_length_continuations == 0
    assert harness.stream_repetition_detection is False
    assert harness.repeated_failure_soft_threshold == 2
    assert harness.repeated_failure_hard_threshold == 4
    assert harness.benchmark_allow_denied_tool_continue is False
    assert retry.max_retries == 2


def test_web_settings_single_source_and_compose_zero_drift() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    web_dir = repo_root / "src" / "stellarweaver" / "web"
    direct_env_re = re.compile(r"""os\.(?:getenv|environ(?:\.get)?)\(\s*["']SW_WEB_|os\.environ\[\s*["']SW_WEB_""")
    offenders: list[str] = []
    for py_file in sorted(web_dir.glob("*.py")):
        if py_file.name == "settings.py":
            continue
        text = py_file.read_text(encoding="utf-8")
        if direct_env_re.search(text):
            offenders.append(py_file.name)
    assert not offenders, f"SW_WEB_* env vars must be read via web/settings.py: {offenders}"

    defaults = canonical_web_env_defaults()
    compose_line_re = re.compile(r"^\s*(SW_WEB_[A-Z0-9_]+):\s*\$\{[A-Z0-9_]+:-([^}]*)\}\s*$")
    mismatches: list[str] = []
    for compose_file in sorted((repo_root / "deploy").glob("compose*.yaml")):
        for lineno, line in enumerate(compose_file.read_text(encoding="utf-8").splitlines(), 1):
            match = compose_line_re.match(line)
            if not match:
                continue
            key, compose_default = match.group(1), match.group(2)
            if key in defaults and compose_default != defaults[key]:
                mismatches.append(
                    f"{compose_file.name}:{lineno} {key}: compose={compose_default!r} != settings={defaults[key]!r}"
                )
    assert not mismatches, "Compose/settings default drift detected:\n" + "\n".join(mismatches)


def test_web_execution_reuses_config_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("SW_WEB_REPEATED_FAILURE_SOFT_THRESHOLD", "5")
    monkeypatch.setenv("SW_WEB_REPEATED_FAILURE_HARD_THRESHOLD", "3")
    with pytest.raises(ValidationError):
        web_harness_config(repair=True, development_tools=False)

    _clear_env(monkeypatch)
    monkeypatch.setenv("SW_WEB_MAX_RETRIES", "9")
    with pytest.raises(ValidationError):
        web_retry_config()

    _clear_env(monkeypatch)
    monkeypatch.setenv("SW_WEB_MAX_RETRIES", "not-an-int")
    with pytest.raises(ValueError, match="SW_WEB_MAX_RETRIES must be an integer"):
        web_retry_config()


class _FakeWebJournal:
    def __init__(self, store: SessionStore, *, chat: bool) -> None:
        self._store = store
        self.chat = chat
        self.delivery = None
        self.claim = None
        self.connection_interrupted = False
        self.metered = False
        self.member_id = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    def read_budget(self) -> dict[str, Any]:
        return {}

    def stage_acceptance(self, summary: dict[str, Any]) -> None:
        self._store.append_event("acceptance.finalized", summary)

    def prior_test_grants(self) -> tuple[Any, ...]:
        return ()

    def latest_interruption(self) -> JSONDict | None:
        return None

    def prior_turns(self) -> tuple[Any, ...]:
        return ()

    def selected_skills(self) -> list[JSONDict]:
        return []


class _NoopInbox:
    def __init__(self, _journal: Any) -> None:
        pass

    def pending(self) -> bool:
        return False

    def before_intent(self) -> None:
        return None

    def drain(self, *, closing: bool = False) -> list[Any]:
        return []


def _write_skill_fixture(root: Path, slug: str, description: str, body: str) -> None:
    path = root / slug / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {slug}\ndescription: {description}\n---\n{body}\n",
        encoding="utf-8",
    )


async def test_chat_only_skips_auto_skill_catalog_but_honors_selected_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    skills_root = tmp_path / "skills"
    _write_skill_fixture(
        skills_root, "alpha-skill", "Alpha guidance for testing", "ALPHA_PINNED_BODY"
    )
    _write_skill_fixture(
        skills_root, "beta-skill", "Beta unrelated engineering skill", "BETA_UNSELECTED_BODY"
    )
    roots = (("Agents", skills_root),)
    listed = SkillLibrary(roots).list()["skills"]
    alpha_choice = next(item for item in listed if item["name"] == "alpha-skill")

    captured: list[ModelRequest] = []

    def make_fake(_replies: Any) -> FakeModel:
        def respond(request: ModelRequest) -> AssistantReply:
            captured.append(request)
            return AssistantReply("ok")

        return FakeModel(respond)

    monkeypatch.setattr(web_execution, "WebInbox", _NoopInbox)
    monkeypatch.setattr(web_execution, "FakeModel", make_fake)
    monkeypatch.setattr(web_execution, "offline_repository_model", lambda: make_fake(None))

    # 1) Chat-only without selected skills: zero skill catalog or load_skill tool injected.
    chat_store = SessionStore(workspace, tmp_path / "chat-empty")
    try:
        chat_journal = _FakeWebJournal(chat_store, chat=True)
        await web_execution.run(
            chat_journal,  # type: ignore[arg-type]
            "你好",
            Event(),
            "fake",
            None,
            30.0,
            None,
            None,
            None,
            skill_roots=roots,
        )
        assert len(captured) == 1
        req = captured[0]
        all_text = "\n".join(m.content for m in req.messages)
        assert "alpha-skill" not in all_text and "beta-skill" not in all_text
        assert "Extension catalog" not in all_text
        assert not any(t["function"]["name"] == "load_skill" for t in req.tools)
        events = chat_store.load_events()
        assert not any(e.type == "skills.discovered" for e in events)
        settings = next(e.payload for e in events if e.type == "run.settings")
        assert settings["capability_snapshot"]["extensions_and_skills"] == []
        assert "load_skill" not in settings["capability_snapshot"]["model_visible_tools"]
    finally:
        chat_store.close()

    # 2) Chat-only with an explicitly selected skill: inject ONLY the pinned skill body, not catalog.
    captured.clear()
    pinned_store = SessionStore(workspace, tmp_path / "chat-pinned")
    try:
        pinned_journal = _FakeWebJournal(pinned_store, chat=True)
        await web_execution.run(
            pinned_journal,  # type: ignore[arg-type]
            "用一下 alpha-skill",
            Event(),
            "fake",
            None,
            30.0,
            None,
            None,
            None,
            skill_roots=roots,
            selected_skills=[{"id": alpha_choice["id"], "sha256": alpha_choice["sha256"]}],
        )
        assert len(captured) == 1
        req = captured[0]
        all_text = "\n".join(m.content for m in req.messages)
        assert "ALPHA_PINNED_BODY" in all_text
        assert "beta-skill" not in all_text and "Extension catalog" not in all_text
        assert not any(t["function"]["name"] == "load_skill" for t in req.tools)
        events = pinned_store.load_events()
        assert not any(e.type == "skills.discovered" for e in events)
        assert any(
            e.type == "skill.selected" and e.payload["name"] == "alpha-skill" for e in events
        )
        settings = next(e.payload for e in events if e.type == "run.settings")
        assert len(settings["capability_snapshot"]["extensions_and_skills"]) == 1
    finally:
        pinned_store.close()

    # 3) Project workspace (chat=False) keeps automatic skill catalog discovery & load_skill.
    captured.clear()
    proj_store = SessionStore(workspace, tmp_path / "project")
    try:
        proj_journal = _FakeWebJournal(proj_store, chat=False)
        await web_execution.run(
            proj_journal,  # type: ignore[arg-type]
            "你好",
            Event(),
            "fake",
            None,
            30.0,
            None,
            None,
            None,
            skill_roots=roots,
        )
        assert len(captured) == 1
        req = captured[0]
        all_text = "\n".join(m.content for m in req.messages)
        assert "alpha-skill" in all_text and "beta-skill" in all_text
        assert any(t["function"]["name"] == "load_skill" for t in req.tools)
        events = proj_store.load_events()
        assert any(e.type == "skills.discovered" for e in events)
    finally:
        proj_store.close()
