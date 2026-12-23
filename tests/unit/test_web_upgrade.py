"""Web-only settings, monitoring and direct edit regressions."""

import hashlib
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")
from stellarweaver.web import direct_diagnostics as diagnostics
from stellarweaver.web import preferences as prefs
from stellarweaver.web.write_conflicts import changed, evidence


def test_history_preserves_inheritance_and_never_reauthorizes():
    defaults = prefs.Preferences(model="deepseek-flash", mode="read-only")
    entry = {"before": {"delivery": "direct", "model": "retired", "mode": "auto"}}
    legacy = prefs.restore_options(entry, defaults, "id")["previews"]
    assert "inherit" not in legacy and legacy["values"]["preferences"]["delivery"] == "isolated"
    assert legacy["values"]["preferences"]["model"] is None
    before = prefs.project_fields({"theme": "dark", "mode": "auto", "_direct_revision": 9})
    assert before == {"mode": "auto"}
    options = prefs.restore_options(
        {**entry, "schema_version": 2, "before_overrides": before}, defaults, "id"
    )["previews"]
    assert options["inherit"]["preferences"]["model"] == "deepseek-flash"
    assert options["inherit"]["pins"] == ["mode"]


def test_evidence_does_not_guess_write_success(tmp_path):
    (tmp_path / "file").write_bytes(b"final")
    after = hashlib.sha256(b"final").hexdigest()
    detail = evidence("applying", "WRITE_UNCONFIRMED", {"file": ("old", after)}, tmp_path, tmp_path)
    assert detail["files"][0]["actual"] == after
    assert detail["write_state"] == "unknown" and not detail["manifest"]
    assert changed("old", None) == "FILE_MISSING" and changed(None, "new") == "FILE_ALREADY_EXISTS"


@pytest.mark.parametrize(
    "case", ["success", "stale", "timeout", "disabled", "unavailable", "budget"]
)
@pytest.mark.asyncio
async def test_direct_diagnostics_preserve_success(tmp_path, case):
    src = b"v = 0\n"
    dst = b"v = 1\n"
    paths = [tmp_path / f"m{i}.py" for i in range(6 if case == "budget" else 1)]
    changes = {
        p.name: (hashlib.sha256(src).hexdigest(), hashlib.sha256(dst).hexdigest()) for p in paths
    }
    for p in paths:
        p.write_bytes(src)

    async def diagnose(path, relative, **kwargs):
        assert kwargs["before_bytes"] == src and kwargs["after_bytes"] == dst
        if case == "timeout":
            raise TimeoutError
        if case == "stale":
            path.write_bytes(b"IDE")
        return {
            "lsp_meta": {"baseline_status": "available", "status": "completed"},
            "lsp_diagnostics": [dict(path=relative, message="example", severity="error")],
        }

    manager = SimpleNamespace(
        supports_path=lambda path: case != "unavailable", diagnose_edit=diagnose
    )
    ctx = SimpleNamespace(
        workspace=SimpleNamespace(root=tmp_path),
        lsp_diagnostics=None if case == "disabled" else manager,
    )
    originals = diagnostics.capture(ctx, changes)
    for p in paths:
        p.write_bytes(dst)
    result = await diagnostics.report(
        ctx, changes, originals, {"content": "written", "data": {"direct_edit": True}}
    )
    stats = result["data"]["direct_lsp"]
    assert result["data"]["direct_edit"]
    if case in ("success", "budget"):
        assert stats["new_errors"] == min(len(paths), 5)
        assert stats["skipped_budget"] == len(paths) - stats["completed"]
        assert "example" in result["content"]
    else:
        assert stats[case] == 1 and "example" not in result["content"]


def test_recovery_volume_has_only_aggregate_counts(tmp_path):
    from stellarweaver.web.administration import recovery_usage

    for rel in ["direct/run/operation", "run"]:
        folder = tmp_path / rel
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_bytes(b"{}")
    usage = recovery_usage(tmp_path)
    assert usage["direct"] == usage["writeback"] == 1 and usage["bytes"] == 4
    assert "operation" not in str(usage)
