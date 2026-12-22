"""Validate the Web-only profile and secret boundaries offline."""

import base64
import os

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from stellarweaver.web import preferences as prefs  # noqa: E402


@pytest.mark.parametrize(
    "field,value",
    [
        ("scoped_test_grants", True),
        ("budget_guidance", True),
        ("fresh_context_critic", True),
        ("development_tools", True),
        ("task_evidence", "true"),
        ("max_retries", True),
        ("max_retries", 9),
        ("exploration_stall_rounds", 1),
        ("repair_controller", "invalid"),
    ],
)
def test_profile_rejects_untrusted_fields(field, value):
    with pytest.raises(ValueError):
        prefs.Preferences(profile="custom", overrides={field: value})


def test_profile_switches_preserve_deployment_authority(monkeypatch):
    monkeypatch.setenv("SW_WEB_SCOPED_TEST_GRANTS", "0")
    monkeypatch.setenv("SW_WEB_MAX_RETRIES", "1")
    assert prefs.effective(prefs.Preferences()).max_retries == 1
    standard = prefs.effective(prefs.Preferences(profile="standard"))
    enhanced = prefs.effective(prefs.Preferences(profile="enhanced"))
    assert not standard.subagent_exploration and enhanced.subagent_exploration
    assert enhanced.task_evidence and not enhanced.scoped_test_grants
    assert not enhanced.to_harness_config(
        repair=False, development_tools=False, chat=True
    ).task_evidence
    with pytest.raises(ValueError):
        prefs.effective(
            prefs.Preferences(
                profile="custom",
                overrides={
                    "repeated_failure_soft_threshold": 8,
                    "repeated_failure_hard_threshold": 2,
                },
            )
        )
    with pytest.raises(ValueError):
        prefs.Preferences(efforts={"gemini-4-neon": "minimal"})


def test_no_credential_cross_member_or_rotation_fallback(monkeypatch):
    monkeypatch.setenv("SW_WEB_PREFERENCES_KEY", base64.b64encode(os.urandom(32)).decode())
    nonce = os.urandom(12)
    box = nonce + prefs.vault().encrypt(nonce, b"personal-test", b"tenant:member:deepseek:v1")
    keys = {"deepseek": {"version": "v1", "box": base64.b64encode(box).decode()}}
    for member, version in (("other", "v1"), ("member", "v2")):
        with pytest.raises(ValueError):
            prefs.credential(keys, {"deepseek": version}, "tenant", member, "deepseek", "shared")
    assert prefs.credential(keys, {}, "tenant", "member", "deepseek", "shared") == "shared"
    monkeypatch.delenv("SW_WEB_PREFERENCES_KEY")
    with pytest.raises(ValueError):
        prefs.credential(keys, {"deepseek": "v1"}, "tenant", "member", "deepseek", "shared")
