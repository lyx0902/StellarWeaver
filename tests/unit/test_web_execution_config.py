"""Unit tests for Web execution environment variable parsing and safety boundaries."""

from __future__ import annotations

from pathlib import Path
from threading import Event
from typing import Any

import pytest
from pydantic import ValidationError

from stellarweaver.domain import AssistantReply, JSONDict, ModelRequest
from stellarweaver.providers.fake import FakeModel
from stellarweaver.session.store import SessionStore
from stellarweaver.web import execution as web_execution
from stellarweaver.web.execution import web_harness_config, web_retry_config
from stellarweaver.web.skills import SkillLibrary

_ENV_KEYS = (
    "SW_WEB_INCLUDE_LINTER",
    "SW_WEB_SOFT_TEST_FAILURE_REMINDER",
    "SW_WEB_MAX_LENGTH_CONTINUATIONS",
    "SW_WEB_STREAM_REPETITION_DETECTION",
    "SW_WEB_REPEATED_FAILURE_SOFT_THRESHOLD",
    "SW_WEB_REPEATED_FAILURE_HARD_THRESHOLD",
    "SW_WEB_MAX_RETRIES",
)


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_web_execution_defaults_stay_conservative(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    harness = web_harness_config(repair=True, development_tools=True)
    retry = web_retry_config()

    assert harness.profile == "custom"
    assert harness.include_linter is True
    assert harness.soft_test_failure_reminder is False
    assert harness.max_length_continuations == 0
    assert harness.stream_repetition_detection is False
    assert harness.repeated_failure_soft_threshold == 3
    assert harness.repeated_failure_hard_threshold == 3
    assert harness.benchmark_allow_denied_tool_continue is False
    assert retry.max_retries == 2


def test_web_execution_parses_phase12_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("SW_WEB_INCLUDE_LINTER", "0")
    monkeypatch.setenv("SW_WEB_SOFT_TEST_FAILURE_REMINDER", "1")
    monkeypatch.setenv("SW_WEB_MAX_LENGTH_CONTINUATIONS", "3")
    monkeypatch.setenv("SW_WEB_STREAM_REPETITION_DETECTION", "1")
    monkeypatch.setenv("SW_WEB_REPEATED_FAILURE_SOFT_THRESHOLD", "3")
    monkeypatch.setenv("SW_WEB_REPEATED_FAILURE_HARD_THRESHOLD", "6")
    monkeypatch.setenv("SW_WEB_MAX_RETRIES", "4")

    harness = web_harness_config(repair=True, development_tools=True)
    retry = web_retry_config()

    assert harness.include_linter is False
    assert harness.soft_test_failure_reminder is True
    assert harness.max_length_continuations == 3
    assert harness.stream_repetition_detection is True
    assert harness.repeated_failure_soft_threshold == 3
    assert harness.repeated_failure_hard_threshold == 6
    assert harness.benchmark_allow_denied_tool_continue is False
    assert retry.max_retries == 4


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
