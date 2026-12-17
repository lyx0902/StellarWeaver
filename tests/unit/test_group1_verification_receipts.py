"""Group 1 regression tests: P1.0-1 unresolved failure retention & P1.1-1 verification receipts."""

from __future__ import annotations

import subprocess
from pathlib import Path

from stellarweaver.domain import ToolResult
from stellarweaver.runtime.requirement_gate import (
    evaluate_completion_gate,
    extract_public_requirements,
)
from stellarweaver.web.delivery import Delivery


def _git(repo: Path, *args: str) -> None:
    git_bin = r"D:\Git\cmd\git.exe" if Path(r"D:\Git\cmd\git.exe").exists() else "git"
    subprocess.run([git_bin, *args], cwd=repo, check=True, capture_output=True)


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")


def _run_tests_result(
    op_id: str,
    *,
    framework: str | None = "pytest",
    target: str = "tests",
    selector: str | None = None,
    keyword: str | None = None,
    exit_code: int | None = 0,
    status: str = "ok",
    stdout: str = "",
    stderr: str = "",
    code: str | None = None,
    skipped: bool = False,
    cleanup_confirmed: bool | None = True,
) -> ToolResult:
    diag: dict[str, object] = {"action": "run_tests", "target": target, "exit_code": exit_code}
    if framework is not None:
        diag["framework"] = framework
    if selector is not None:
        diag["selector"] = selector
    if keyword is not None:
        diag["keyword"] = keyword
    if skipped:
        diag["skipped"] = True
    data: dict[str, object] = {
        "diagnostic": diag,
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "argv": ["python", "-I", "-B", "-c", "<worker>", "run_tests", target, framework or ""],
    }
    if code is not None:
        data["code"] = code
    if cleanup_confirmed is not None:
        data["process_management"] = {"cleanup_confirmed": cleanup_confirmed}
    return ToolResult(op_id, op_id, "run_tests", status, stdout or stderr, data)  # type: ignore[arg-type]


def test_p101_edit_after_pytest_failure_keeps_unresolved_failure_and_pauses(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    delivery = Delivery(repo, tmp_path / "state", isolated=True, required_commands=(("pytest",),))
    delivery.begin()

    delivery.started({"operation_id": "t1", "tool": "run_tests", "argv": ["pytest"]})
    delivery.result(
        _run_tests_result("t1", framework="pytest", exit_code=1, status="error", stdout="1 failed")
    )
    # Edit file without rerunning tests: old check becomes stale, failure MUST remain unresolved.
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8", newline="\n")
    delivery.result(
        ToolResult("e1", "e1", "edit_file", "ok", "edited", {"path": "app.py", "diff": "+x = 2\n"})
    )

    rep = delivery.report("r1", {"run_status": "completed"})
    assert rep["checks"][0]["state"] == "stale"
    assert rep["checks"][0]["observed"] == "failed"
    assert rep["verification_summary"]["has_unresolved_failure"] is True
    assert rep["verification_summary"]["safe_to_continue"] is False


def test_p101_different_framework_selector_or_keyword_cannot_clear_failure(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)

    # 1) pytest fails, unittest passes on same target -> MUST still block.
    d1 = Delivery(repo, tmp_path / "s1", isolated=True)
    d1.begin()
    d1.started({"operation_id": "t1", "tool": "run_tests"})
    d1.result(_run_tests_result("t1", framework="pytest", target="tests", exit_code=1, status="error"))
    d1.started({"operation_id": "t2", "tool": "run_tests"})
    d1.result(
        _run_tests_result(
            "t2", framework="unittest", target="tests", exit_code=0, stderr="Ran 2 tests in 0.01s\n"
        )
    )
    rep1 = d1.report("r1", {"run_status": "completed"})
    assert rep1["verification_summary"]["has_unresolved_failure"] is True
    assert rep1["verification_summary"]["safe_to_continue"] is False

    # 2) pytest fails on tests, rerun with narrower selector or keyword passes -> MUST still block.
    d2 = Delivery(repo, tmp_path / "s2", isolated=True)
    d2.begin()
    d2.started({"operation_id": "t3", "tool": "run_tests"})
    d2.result(_run_tests_result("t3", framework="pytest", target="tests/test_a.py", exit_code=1, status="error"))
    d2.started({"operation_id": "t4", "tool": "run_tests"})
    d2.result(
        _run_tests_result(
            "t4",
            framework="pytest",
            target="tests/test_a.py",
            selector="test_one",
            exit_code=0,
            stdout="1 passed in 0.01s\n",
        )
    )
    d2.started({"operation_id": "t5", "tool": "run_tests"})
    d2.result(
        _run_tests_result(
            "t5",
            framework="pytest",
            target="tests/test_a.py",
            keyword="smoke",
            exit_code=0,
            stdout="1 passed in 0.01s\n",
        )
    )
    rep2 = d2.report("r2", {"run_status": "completed"})
    assert rep2["verification_summary"]["has_unresolved_failure"] is True
    assert rep2["verification_summary"]["safe_to_continue"] is False


def test_p101_zero_tests_skipped_or_missing_exit_cannot_clear_failure(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    delivery = Delivery(repo, tmp_path / "state", isolated=True)
    delivery.begin()

    delivery.started({"operation_id": "t1", "tool": "run_tests"})
    delivery.result(_run_tests_result("t1", framework="unittest", exit_code=1, status="error"))
    # Rerun reports Ran 0 tests -> unconfirmed, MUST NOT clear prior failure.
    delivery.started({"operation_id": "t2", "tool": "run_tests"})
    delivery.result(
        _run_tests_result(
            "t2", framework="unittest", exit_code=0, stderr="Ran 0 tests in 0.00s\n"
        )
    )
    rep = delivery.report("r1", {"run_status": "completed"})
    assert rep["verification_summary"]["has_unresolved_failure"] is True
    assert rep["verification_summary"]["safe_to_continue"] is False


def test_p101_nonzero_exit_with_zero_tests_is_still_observed_as_failed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    delivery = Delivery(repo, tmp_path / "state", isolated=True)
    delivery.begin()

    delivery.started({"operation_id": "t1", "tool": "run_tests"})
    delivery.result(
        _run_tests_result(
            "t1",
            framework="unittest",
            exit_code=1,
            status="error",
            stderr="ImportError: boom\nRan 0 tests in 0.00s\n",
        )
    )
    rep = delivery.report("r1", {"run_status": "completed"})
    assert rep["checks"][0]["observed"] == "failed"
    assert rep["verification_summary"]["has_unresolved_failure"] is True
    assert rep["verification_summary"]["safe_to_continue"] is False


def test_p101_edit_then_same_target_valid_rerun_clears_failure_while_other_failure_blocks(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    delivery = Delivery(repo, tmp_path / "state", isolated=True)
    delivery.begin()

    # A and B both fail.
    delivery.started({"operation_id": "a1", "tool": "run_tests"})
    delivery.result(_run_tests_result("a1", framework="pytest", target="tests/a.py", exit_code=1, status="error"))
    delivery.started({"operation_id": "b1", "tool": "run_tests"})
    delivery.result(_run_tests_result("b1", framework="pytest", target="tests/b.py", exit_code=1, status="error"))

    # Edit and rerun only A -> A clears, B still blocks.
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8", newline="\n")
    delivery.result(ToolResult("e1", "e1", "edit_file", "ok", "edited", {"path": "app.py", "diff": "+x = 2"}))
    delivery.started({"operation_id": "a2", "tool": "run_tests"})
    delivery.result(
        _run_tests_result("a2", framework="pytest", target="tests/a.py", exit_code=0, stdout="2 passed in 0.02s\n")
    )
    rep_partial = delivery.report("r1", {"run_status": "completed"})
    assert rep_partial["verification_summary"]["has_unresolved_failure"] is True
    assert rep_partial["verification_summary"]["safe_to_continue"] is False

    # Rerun B validly -> both cleared, safe_to_continue becomes True.
    delivery.started({"operation_id": "b2", "tool": "run_tests"})
    delivery.result(
        _run_tests_result("b2", framework="pytest", target="tests/b.py", exit_code=0, stdout="1 passed in 0.01s\n")
    )
    rep_clear = delivery.report("r1", {"run_status": "completed"})
    assert rep_clear["verification_summary"]["has_unresolved_failure"] is False
    assert rep_clear["verification_summary"]["safe_to_continue"] is True

    # Subsequent edit makes passing check stale, but MUST NOT resurrect already-resolved failures.
    (repo / "app.py").write_text("x = 3\n", encoding="utf-8", newline="\n")
    delivery.result(ToolResult("e2", "e2", "edit_file", "ok", "edited", {"path": "app.py", "diff": "+x = 3"}))
    rep_after = delivery.report("r1", {"run_status": "completed"})
    assert rep_after["verification_summary"]["has_unresolved_failure"] is False


def test_p101_formal_required_pass_with_supplemental_failure_still_pauses(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    delivery = Delivery(repo, tmp_path / "state", isolated=True, required_commands=(("pytest",),))
    delivery.begin()

    delivery.started({"operation_id": "sup1", "tool": "run_tests"})
    delivery.result(_run_tests_result("sup1", framework="pytest", target="tests/extra.py", exit_code=1, status="error"))

    delivery.started({"operation_id": "req1", "tool": "run_command", "argv": ["pytest"]})
    delivery.result(
        ToolResult(
            "req1",
            "req1",
            "run_command",
            "ok",
            "ok",
            {
                "argv": ["pytest"],
                "exit_code": 0,
                "stdout": "3 passed in 0.02s\n",
                "process_management": {"cleanup_confirmed": True},
            },
        )
    )
    rep = delivery.report("r1", {"run_status": "completed"})
    assert rep["verification"] == "passed"
    assert rep["proof"]["covered_checks"] == 1
    assert rep["verification_summary"]["live_state"] == "failed"
    assert rep["verification_summary"]["has_unresolved_failure"] is True
    assert rep["verification_summary"]["safe_to_continue"] is False


def test_p111_requirement_gate_rejects_skipped_linter_echo_pytest_and_syntax_only_pass_claims() -> None:
    # 1) Linter skipped=True must NOT count as passing lint verification.
    reqs_lint = extract_public_requirements("Run linter to verify code style.")
    lint_skipped = ToolResult(
        "l1",
        "l1",
        "run_linter",
        "ok",
        '{"skipped": true, "reason": "ruff_not_installed"}',
        {"exit_code": 0, "diagnostic": {"action": "run_linter", "target": ".", "skipped": True}},
    )
    rep_lint = evaluate_completion_gate(reqs_lint, [lint_skipped], final_text="Lint passed.")
    assert rep_lint.passed is False
    assert "MISSING_VERIFICATION_EVIDENCE" in {g.code for g in rep_lint.gaps}

    # 2) `echo pytest` with exit 0 must NOT count as passing pytest verification.
    reqs_test = extract_public_requirements("Run pytest before finishing.")
    echo_pytest = ToolResult(
        "b1", "b1", "bash", "ok", "pytest\n", {"command": "echo pytest", "exit_code": 0}
    )
    rep_echo = evaluate_completion_gate(reqs_test, [echo_pytest], final_text="All tests passed.")
    assert rep_echo.passed is False
    assert "MISSING_VERIFICATION_EVIDENCE" in {g.code for g in rep_echo.gaps}
    assert "UNSUPPORTED_PASS_CLAIM" in {g.code for g in rep_echo.gaps}

    # 3) Only check_syntax ran, yet final response claims "all tests passed" -> UNSUPPORTED_PASS_CLAIM.
    syntax_ok = ToolResult(
        "s1",
        "s1",
        "check_syntax",
        "ok",
        "Syntax check passed",
        {"exit_code": 0, "diagnostic": {"action": "check_syntax", "target": "app.py"}},
    )
    rep_syntax = evaluate_completion_gate((), [syntax_ok], final_text="Done! All tests passed.")
    assert rep_syntax.passed is False
    assert "UNSUPPORTED_PASS_CLAIM" in {g.code for g in rep_syntax.gaps}

    # 4) `tsc --noEmit` satisfies typecheck only, NOT build.
    reqs_build = extract_public_requirements("Run build before finishing.")
    tsc_noemit = ToolResult(
        "tc1",
        "tc1",
        "run_command",
        "ok",
        "",
        {"argv": ["tsc", "--noEmit"], "exit_code": 0},
    )
    rep_tsc = evaluate_completion_gate(reqs_build, [tsc_noemit], final_text="Build succeeded.")
    assert rep_tsc.passed is False
    assert "MISSING_VERIFICATION_EVIDENCE" in {g.code for g in rep_tsc.gaps}
    assert "UNSUPPORTED_PASS_CLAIM" in {g.code for g in rep_tsc.gaps}


def test_p111_full_argv_identity_missing_framework_isolation_and_inspection_flags() -> None:
    from stellarweaver.runtime.task_evidence import TaskEvidence
    from stellarweaver.runtime.verification_receipts import (
        parse_command_verification,
        parse_tool_receipt,
    )

    # Full argv preserved beyond 12 tokens and cwd distinguished.
    long_base = ["pytest", "-q", "-o", "a=1", "-o", "b=2", "-o", "c=3", "-o", "d=4", "-o", "e=5"]
    r_a = parse_tool_receipt(
        ToolResult("c1", "op1", "run_command", "error", "", {"argv": [*long_base, "tests/a.py"], "cwd": ".", "exit_code": 1}),
        0,
    )
    r_b = parse_tool_receipt(
        ToolResult("c2", "op2", "run_command", "ok", "", {"argv": [*long_base, "tests/b.py"], "cwd": ".", "exit_code": 0}),
        1,
    )
    r_cwd = parse_tool_receipt(
        ToolResult("c3", "op3", "run_command", "ok", "", {"argv": [*long_base, "tests/a.py"], "cwd": "sub", "exit_code": 0}),
        2,
    )
    assert not r_b.identity.can_resolve(r_a.identity)
    assert not r_cwd.identity.can_resolve(r_a.identity)

    # Legacy receipt missing framework cannot clear a pytest failure.
    fail_pytest = parse_tool_receipt(
        _run_tests_result("f1", framework="pytest", target="tests", exit_code=1, status="error"),
        0,
    )
    pass_no_fw = parse_tool_receipt(
        _run_tests_result("p1", framework=None, target="tests", exit_code=0, stdout="1 passed"),
        1,
    )
    assert not pass_no_fw.identity.can_resolve(fail_pytest.identity)

    # Inspection-only flags are never treated as verification.
    for cmd in ("pytest --collect-only", "pytest --version", "pytest --help", "python -m pytest --co"):
        is_v, cats = parse_command_verification(command=cmd)
        assert is_v is False and not cats

    # TaskEvidence must not double-count an operation already resolved in parsed results.
    ev = TaskEvidence()
    fail_res = _run_tests_result("op-fail", framework="pytest", target="tests", exit_code=1, status="error")
    pass_res = _run_tests_result("op-pass", framework="pytest", target="tests", exit_code=0, stdout="2 passed")
    ev.observe(fail_res, 1)
    # Intentionally do NOT feed pass_res to ev to verify operation_id deduplication.
    report = evaluate_completion_gate((), [fail_res, pass_res], final_text="All tests passed.", evidence=ev)
    assert report.passed is True


def test_p111_exit_code_5_clean_zero_tests_is_unconfirmed_and_does_not_clear_prior_failure(
    tmp_path: Path,
) -> None:
    """Python 3.12 unittest / pytest exit code 5 (NO TESTS RAN) is unconfirmed, not failed,
    and still MUST NOT clear an earlier unresolved failure."""
    delivery = Delivery(tmp_path, tmp_path / "state", isolated=False)
    delivery.begin()
    delivery.started({"operation_id": "z1", "tool": "run_command", "argv": ["python", "-m", "unittest", "-q"]})
    delivery.result(
        ToolResult(
            "z1",
            "z1",
            "run_command",
            "error",
            "",
            {
                "argv": ["python", "-m", "unittest", "-q"],
                "exit_code": 5,
                "stderr": "Ran 0 tests in 0.000s\n\nNO TESTS RAN\n",
            },
        )
    )
    rep_only = delivery.report("r1", {"run_status": "completed"})
    assert rep_only["verification"] == "unconfirmed"
    assert rep_only["checks"][0]["observed"] == "unconfirmed"

    # Now fail first, then rerun with exit code 5 -> earlier failure MUST remain unresolved.
    d2 = Delivery(tmp_path, tmp_path / "state2", isolated=False)
    d2.begin()
    d2.started({"operation_id": "f1", "tool": "run_command", "argv": ["python", "-m", "unittest", "-q"]})
    d2.result(
        ToolResult(
            "f1",
            "f1",
            "run_command",
            "error",
            "FAIL",
            {"argv": ["python", "-m", "unittest", "-q"], "exit_code": 1, "stderr": "FAILED (failures=1)\n"},
        )
    )
    d2.started({"operation_id": "f2", "tool": "run_command", "argv": ["python", "-m", "unittest", "-q"]})
    d2.result(
        ToolResult(
            "f2",
            "f2",
            "run_command",
            "error",
            "",
            {"argv": ["python", "-m", "unittest", "-q"], "exit_code": 5, "stderr": "Ran 0 tests in 0.000s\n\nNO TESTS RAN\n"},
        )
    )
    rep2 = d2.report("r2", {"run_status": "completed"})
    assert rep2["verification_summary"]["has_unresolved_failure"] is True
    assert rep2["verification_summary"]["safe_to_continue"] is False

