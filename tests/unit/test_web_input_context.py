"""Preserve the exact Web task across a stale checkpoint and later automatic prompts."""

from stellarweaver.config import ContextConfig
from stellarweaver.context.manager import ContextBaseline, ContextManager
from stellarweaver.domain import Message


def test_steering_preserves_original_and_intermediate_requirements_under_pressure():
    original = Message("user", "refactor queries")
    updates = (Message("user", "keep schema"), Message("user", "add tests"))
    prior = (Message("system", "policy"), Message("user", "previous task"))
    history = (*prior, original, Message("assistant", "unrelated" * 5000))
    baseline = ContextBaseline(history, prior)
    conversation = (
        *history,
        *updates,
        Message("assistant", "checking"),
        Message("user", "reminder"),
    )
    projected = ContextManager().build(
        conversation,
        (),
        512,
        12000,
        ContextConfig(recent_complete_rounds=1),
        baseline=baseline,
        pinned_users=(original, *updates),
    )
    assert projected.compacted
    assert [m.content for m in projected.messages if m.role == "user"][-4:] == [
        "refactor queries",
        "keep schema",
        "add tests",
        "reminder",
    ]
