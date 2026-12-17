"""Group 2 regression tests: P1.0-2 scoped exemptions/path boundaries & P1.1-2 instruction ordering/composition."""

from __future__ import annotations

from pathlib import Path

from stellarweaver.domain import ToolResult
from stellarweaver.runtime.requirement_gate import (
    evaluate_completion_gate,
    extract_public_requirements,
)
from stellarweaver.tools.workspace import Workspace


def _edit(op_id: str, path: str) -> ToolResult:
    return ToolResult(
        op_id,
        op_id,
        "edit_file",
        "ok",
        f"edited {path}",
        {"path": path, "before_sha256": "a" * 64, "after_sha256": "b" * 64},
    )


def _patch(op_id: str, paths: list[str]) -> ToolResult:
    return ToolResult(
        op_id,
        op_id,
        "apply_patch",
        "ok",
        "applied",
        {
            "files": [
                {"path": p, "before_sha256": "a" * 64, "after_sha256": "b" * 64} for p in paths
            ]
        },
    )


def test_p102_bare_root_filename_exemption_does_not_expand_to_global_or_subdirectories() -> None:
    # 1) Global ban + bare root README.md exemption -> editing src/a.py MUST violate.
    reqs = extract_public_requirements(
        "不要修改任何文件。",
        steering_updates=[(0, "现在允许修改 README.md")],
    )
    rep_src = evaluate_completion_gate(reqs, [_edit("e1", "src/a.py")], final_text="done")
    assert rep_src.passed is False
    assert "NEGATIVE_CONSTRAINT_VIOLATION" in {g.code for g in rep_src.gaps}
    assert any("src/a.py" in g.summary for g in rep_src.gaps)

    # 2) Editing root README.md is allowed.
    rep_readme = evaluate_completion_gate(reqs, [_edit("e1", "README.md")], final_text="done")
    assert rep_readme.passed is True

    # 3) Exact relative path match: root README.md MUST NOT exempt docs/README.md.
    rep_sub = evaluate_completion_gate(reqs, [_edit("e1", "docs/README.md")], final_text="done")
    assert rep_sub.passed is False
    assert "NEGATIVE_CONSTRAINT_VIOLATION" in {g.code for g in rep_sub.gaps}
    assert any("docs/README.md" in g.summary for g in rep_sub.gaps)


def test_p102_ambiguous_or_unsafe_exemption_does_not_lift_ban_and_marks_unknown() -> None:
    for vague in (
        "现在允许修改那个配置",
        "allow modifying /etc/passwd",
        "allow modifying ../outside.py",
        "allow modifying src/*.py",
    ):
        reqs = extract_public_requirements("不要修改任何文件。", steering_updates=[(0, vague)])
        rep = evaluate_completion_gate(reqs, [_edit("e1", "src/a.py")], final_text="done")
        assert rep.passed is False, f"vague exemption {vague!r} must not lift global ban"
        assert "NEGATIVE_CONSTRAINT_VIOLATION" in {g.code for g in rep.gaps}
        assert any(s.status == "unknown" for s in rep.requirements)

    # Explicit global lift DOES lift the global ban for subsequent edits.
    reqs_global_lift = extract_public_requirements(
        "不要修改任何文件。",
        steering_updates=[(0, "现在允许修改所有文件。")],
    )
    assert evaluate_completion_gate(reqs_global_lift, [_edit("e1", "src/a.py")], final_text="done").passed is True


def test_p102_hidden_files_quoted_spaces_chinese_paths_and_multipatch_partial_exemption() -> None:
    reqs = extract_public_requirements(
        "不要修改任何文件。",
        steering_updates=[(0, '允许修改 .env.example 和 "docs/设计 说明.md" 以及 src/a.py')],
    )
    ok_res = [
        _edit("e1", ".env.example"),
        _edit("e2", "docs/设计 说明.md"),
        _edit("e3", "src/a.py"),
    ]
    assert evaluate_completion_gate(reqs, ok_res, final_text="done").passed is True

    # Multi-file patch touching exempted src/a.py and non-exempted src/b.py -> only src/b.py violates.
    rep_patch = evaluate_completion_gate(
        reqs, [_patch("p1", ["src/a.py", "src/b.py"])], final_text="done"
    )
    assert rep_patch.passed is False
    viol_gaps = [g for g in rep_patch.gaps if g.code == "NEGATIVE_CONSTRAINT_VIOLATION"]
    assert viol_gaps
    assert "src/b.py" in viol_gaps[0].summary
    assert "src/a.py" not in viol_gaps[0].summary


def test_p102_repeated_ban_across_turns_takes_effect_immediately_and_prior_violation_kept() -> None:
    # Turn 0: global ban; Turn 1 (idx 0): allow src/a.py; Turn 2 (idx 1): ban all again!
    reqs = extract_public_requirements(
        "不要修改任何文件。",
        steering_updates=[
            (0, "现在允许修改 src/a.py"),
            (1, "不要修改任何文件。"),
        ],
    )
    # Edit at idx 0 is allowed, edit at idx 1 violates the reinstated ban.
    rep = evaluate_completion_gate(
        reqs, [_edit("e0", "src/a.py"), _edit("e1", "src/a.py")], final_text="done"
    )
    assert rep.passed is False
    assert "NEGATIVE_CONSTRAINT_VIOLATION" in {g.code for g in rep.gaps}
    assert any("#1" in g.summary for g in rep.gaps)

    # Prior violation before exemption is preserved.
    reqs_late = extract_public_requirements(
        "不要修改 src/a.py。",
        steering_updates=[(1, "现在允许修改 src/a.py")],
    )
    rep_late = evaluate_completion_gate(reqs_late, [_edit("e0", "src/a.py")], final_text="done")
    assert rep_late.passed is False
    assert "NEGATIVE_CONSTRAINT_VIOLATION" in {g.code for g in rep_late.gaps}


def test_p112_same_sentence_multiple_constraints_and_category_scoped_exemption() -> None:
    # 1) Same sentence contains BOTH global edit ban AND no-testing exemption.
    reqs_combo = extract_public_requirements("不要修改任何文件，不用做测试。")
    rep_combo = evaluate_completion_gate(reqs_combo, [_edit("e1", "src/a.py")], final_text="done")
    assert rep_combo.passed is False
    assert "NEGATIVE_CONSTRAINT_VIOLATION" in {g.code for g in rep_combo.gaps}
    assert "MISSING_VERIFICATION_EVIDENCE" not in {g.code for g in rep_combo.gaps}

    # 2) Ask for pytest + build, then exempt tests -> build is STILL required.
    reqs_cat = extract_public_requirements(
        "请运行 pytest 并构建前端。",
        steering_updates=[(0, "不用做测试了")],
    )
    rep_missing_build = evaluate_completion_gate(reqs_cat, [], final_text="done")
    assert rep_missing_build.passed is False
    assert "MISSING_VERIFICATION_EVIDENCE" in {g.code for g in rep_missing_build.gaps}
    assert any("build" in g.summary for g in rep_missing_build.gaps)
    build_ok = ToolResult(
        "b1", "b1", "run_command", "ok", "ok", {"argv": ["npm", "run", "build"], "exit_code": 0}
    )
    assert evaluate_completion_gate(reqs_cat, [build_ok], final_text="done").passed is True


def test_p112_forbid_verification_ordering_category_scope_and_non_executed_tools() -> None:
    test_ok = ToolResult(
        "t0",
        "t0",
        "run_tests",
        "ok",
        "1 passed",
        {"exit_code": 0, "diagnostic": {"action": "run_tests", "framework": "pytest", "target": "tests"}},
    )
    syntax_ok = ToolResult(
        "s1",
        "s1",
        "check_syntax",
        "ok",
        "Syntax check passed",
        {"exit_code": 0, "diagnostic": {"action": "check_syntax", "target": "app.py"}},
    )
    superseded_test = ToolResult(
        "t2",
        "t2",
        "run_tests",
        "blocked",
        "Not executed.",
        {"code": "SUPERSEDED_BY_USER_INPUT"},
    )

    # 1) Test ran at idx 0 BEFORE user forbade tests at idx 1 -> not retroactive!
    #    Syntax check at idx 1 and superseded test at idx 2 -> still not a violation!
    reqs_after = extract_public_requirements(
        "分析代码。",
        steering_updates=[(1, "不要运行测试。")],
    )
    rep_ok = evaluate_completion_gate(
        reqs_after, [test_ok, syntax_ok, superseded_test], final_text="done"
    )
    assert rep_ok.passed is True

    # 2) Executed test at idx 3 (after idx 1 ban) -> MUST violate!
    test_after = ToolResult(
        "t3",
        "t3",
        "run_tests",
        "ok",
        "1 passed",
        {"exit_code": 0, "diagnostic": {"action": "run_tests", "framework": "pytest", "target": "tests"}},
    )
    rep_viol = evaluate_completion_gate(
        reqs_after, [test_ok, syntax_ok, superseded_test, test_after], final_text="done"
    )
    assert rep_viol.passed is False
    assert "FORBIDDEN_VERIFICATION_EXECUTED" in {g.code for g in rep_viol.gaps}

    # 3) First require tests, then forbid tests -> old test requirement is superseded (no conflict!).
    reqs_flip = extract_public_requirements(
        "请运行 pytest 验证。",
        steering_updates=[(0, "不要运行测试。")],
    )
    rep_flip = evaluate_completion_gate(reqs_flip, [], final_text="done")
    assert rep_flip.passed is True

    # 4) Explicit "rerun tests" at idx 1 requires a fresh passing test at idx >= 1.
    reqs_rerun = extract_public_requirements(
        "运行 pytest。",
        steering_updates=[(1, "请重新运行 pytest 验证。")],
    )
    rep_need_new = evaluate_completion_gate(reqs_rerun, [test_ok], final_text="done")
    assert rep_need_new.passed is False
    assert "MISSING_VERIFICATION_EVIDENCE" in {g.code for g in rep_need_new.gaps}
    assert evaluate_completion_gate(reqs_rerun, [test_ok, test_after], final_text="done").passed is True


def test_p112_over_64_items_still_retains_latest_steering_constraint_and_bounds_reminder(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    for i in range(1, 71):
        (tmp_path / "src" / f"f{i}.py").write_text("x = 1\n", encoding="utf-8")
    bullets = "\n".join(f"{i}. Check `src/f{i}.py`." for i in range(1, 71))
    reqs = extract_public_requirements(
        bullets,
        steering_updates=[(0, "不要修改 src/late_guard.py")],
    )
    rep = evaluate_completion_gate(
        reqs,
        [_edit("e1", "src/late_guard.py")],
        final_text="done",
        workspace=Workspace(tmp_path),
    )
    assert rep.passed is False
    assert "NEGATIVE_CONSTRAINT_VIOLATION" in {g.code for g in rep.gaps}
    assert any("src/late_guard.py" in g.summary for g in rep.gaps)
    reminder = rep.reminder_message()
    assert len(reminder) <= 1800
    assert "src/late_guard.py" in reminder
    assert "omitted" in reminder.lower()
