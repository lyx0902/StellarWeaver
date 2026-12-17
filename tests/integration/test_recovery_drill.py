"""The full drill provisions its own database and synthetic state volume."""

import json
import os
from pathlib import Path

import pytest

pytest.importorskip("sqlalchemy")

from stellarweaver.web.backup_drill import _pack_state, _restore_state, run_drill  # noqa: E402

pytestmark = pytest.mark.postgres


def test_restore_refuses_state_with_wrong_checksum(tmp_path: Path) -> None:
    root = tmp_path / "source"
    root.mkdir()
    (root / "artifact.txt").write_text("fixture", encoding="utf-8")
    archive = tmp_path / "state.tar.gz"
    files = _pack_state(root.resolve(), archive)
    files["artifact.txt"] = "0" * 64
    with pytest.raises(ValueError, match="checksum mismatch"):
        _restore_state(archive, (tmp_path / "restore").resolve(), files)


def test_joint_backup_and_recovery_drill(tmp_path: Path) -> None:
    if os.getenv("STELLARWEAVER_TEST_BACKUP_DRILL") != "1":
        pytest.skip("requires an explicit disposable Docker drill and a cached postgres:17 image")
    output = tmp_path / "drill"
    report = run_drill(output)
    assert report["passed"], report
    assert report["sanitized_config_leak_check"] == "clean"
    assert report["scenarios"]["A_matching"]["rls"]["tables"] == 17
    assert report["scenarios"]["A_matching"]["checks"]["inputs_preserved"]
    assert report["scenarios"]["B_missing_artifacts"]["checks"]["output_preview_only"]
    assert report["scenarios"]["C_batch_mismatch"]["restore_accepted"] is False
    assert json.loads((output / "report.json").read_text(encoding="utf-8")) == report
