"""Side-effect-free verification receipt parsing shared by Web Delivery and Requirement Gate.

Intentionally has zero Web, database, or frontend dependencies and leaves
TaskEvidence and benchmark evaluation pipelines untouched.
"""

from __future__ import annotations

import ast
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from stellarweaver.domain import ToolResult

VerificationCategory = Literal["test", "build", "lint", "typecheck", "syntax", "generic"]
ObservedVerdict = Literal[
    "passed",
    "failed",
    "timed_out",
    "cancelled",
    "skipped",
    "unconfirmed",
    "not_executed",
]

STRUCTURED_VERIFY_TOOLS = frozenset(
    {"run_tests", "run_visible_tests", "run_reproduction", "run_linter", "check_syntax"}
)
TEST_TOOL_NAMES = frozenset({"run_tests", "run_visible_tests", "run_reproduction"})
CHECK_TOOL_NAMES = frozenset({"run_command", "run_tests", "check_syntax", "run_linter"})

_UNITTEST_RAN_RE = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)
_UNITTEST_EXCLUDED_RE = re.compile(r"\b(skipped|expected failures)=(\d+)")
_PYTEST_EXCLUDED_RE = re.compile(r"\b(\d+)\s+(skipped|xfailed)\b", re.IGNORECASE)
_PYTEST_PASSED_RE = re.compile(r"\b(\d+)\s+passed\b", re.IGNORECASE)
_PYTEST_ZERO_RE = re.compile(
    r"(?:\bno tests ran\b|\bcollected 0 items\b|\b0 passed\b(?!.*\b[1-9]\d*\s+passed\b)|\bno tests found\b)",
    re.IGNORECASE,
)
_COLLECTION_ERROR_RE = re.compile(
    r"(?:Traceback\s*\(most\s+recent\s+call\s+last\)|\bImportError\b|\bModuleNotFoundError\b|\bSyntaxError\b|\bERROR\s*:|\bFAILED\s*\()",
    re.IGNORECASE,
)
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_SHELL_SEP_RE = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")

_NON_VERIFY_PROGRAMS = frozenset(
    {
        "echo",
        "printf",
        "cat",
        "ls",
        "dir",
        "pwd",
        "cd",
        "head",
        "tail",
        "grep",
        "rg",
        "find",
        "true",
        "false",
        "git",
        "sed",
        "awk",
        "wc",
        "stat",
        "test",
        "[",
    }
)
_INSPECTION_ONLY_FLAGS = frozenset(
    {"--help", "-h", "--version", "-V", "--collect-only", "--co", "--list-tests"}
)
_PYTHON_BINS = frozenset({"python", "python3", "python3.11", "python3.12", "python3.13", "py"})
_JS_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun"})


@dataclass(frozen=True)
class CheckIdentity:
    """Stable, non-truncated identity for a verification check."""

    kind: Literal["structured", "command", "bash"]
    tool: str
    framework: str | None = None
    target: str = ""
    selector: str = ""
    keyword: str = ""
    cwd: str = "."
    argv: tuple[str, ...] = ()
    command_normalized: str = ""

    def can_resolve(self, prior: CheckIdentity) -> bool:
        """Return True iff this identity can validly resolve a prior failure of `prior`."""
        if self.kind != prior.kind or self.tool != prior.tool or self.cwd != prior.cwd:
            return False
        if self.kind == "structured":
            if (
                self.target != prior.target
                or self.selector != prior.selector
                or self.keyword != prior.keyword
            ):
                return False
            # Missing framework (None) must never clear a failure from a known framework,
            # nor vice versa; exact match required.
            return self.framework == prior.framework
        if self.kind == "command":
            return self.argv == prior.argv
        return self.command_normalized == prior.command_normalized

    def label(self) -> str:
        if self.kind == "command":
            return "cmd:" + " ".join(self.argv)
        if self.kind == "bash":
            return "bash:" + self.command_normalized[:120]
        parts = [self.tool]
        if self.framework:
            parts.append(self.framework)
        if self.target:
            parts.append(self.target)
        if self.selector:
            parts.append(self.selector)
        if self.keyword:
            parts.append(f"-k {self.keyword}")
        return ":".join(parts)


@dataclass(frozen=True)
class VerificationReceipt:
    operation_id: str
    seq_index: int
    tool_name: str
    is_formal: bool
    is_verification: bool
    identity: CheckIdentity
    executed: bool
    observed: ObservedVerdict
    valid_pass: bool
    categories: frozenset[VerificationCategory]
    skipped: bool
    zero_tests: bool
    exit_code: int | None
    test_count: int | None
    cleanup_confirmed: bool | None


def _normalize_cwd(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return "."
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./") and len(cleaned) > 2:
        cleaned = cleaned[2:]
    return cleaned.rstrip("/") or "."


def _bin_name(token: str) -> str:
    base = PurePosixPath(token.replace("\\", "/")).name.lower()
    if base.endswith(".exe"):
        base = base[:-4]
    if base.endswith(".cmd") or base.endswith(".bat"):
        base = base[:-4]
    return base


def _unwrap_tokens(tokens: Sequence[str]) -> list[str]:
    """Strip leading env assignments and transparent launchers to reach the real executable."""
    idx = 0
    n = len(tokens)
    while idx < n:
        tok = tokens[idx]
        if _ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        name = _bin_name(tok)
        if name == "env":
            idx += 1
            while idx < n and (tokens[idx].startswith("-") or _ENV_ASSIGN_RE.match(tokens[idx])):
                idx += 1
            continue
        if name == "timeout" and idx + 1 < n:
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                idx += 1
            if idx < n and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", tokens[idx]):
                idx += 1
            continue
        if name in {"npx", "pnpx", "bunx"}:
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                idx += 1
            continue
        if name in {"uv", "poetry", "pipenv"} and idx + 1 < n and tokens[idx + 1] == "run":
            idx += 2
            while idx < n and tokens[idx].startswith("-"):
                idx += 1
            continue
        break
    return list(tokens[idx:])


def _classify_segment(tokens: Sequence[str]) -> tuple[bool, frozenset[VerificationCategory]]:
    """Classify one executable invocation into verification categories."""
    unwrapped = _unwrap_tokens(tokens)
    if not unwrapped:
        return False, frozenset()
    prog = _bin_name(unwrapped[0])
    args = unwrapped[1:]
    if prog in _NON_VERIFY_PROGRAMS:
        return False, frozenset()
    if any(arg in _INSPECTION_ONLY_FLAGS for arg in args):
        return False, frozenset()

    # python -m <module> ...
    if prog in _PYTHON_BINS:
        mod_idx: int | None = None
        i = 0
        while i < len(args):
            a = args[i]
            if a == "-m" and i + 1 < len(args):
                mod_idx = i + 1
                break
            if a in {"-c", "-"}:
                return False, frozenset()
            if a.startswith("-"):
                i += 1
                continue
            return False, frozenset()
        if mod_idx is None:
            return False, frozenset()
        module = args[mod_idx].lower()
        mod_args = args[mod_idx + 1 :]
        if any(a in _INSPECTION_ONLY_FLAGS for a in mod_args):
            return False, frozenset()
        if module in {"pytest", "unittest", "nose", "nose2"}:
            return True, frozenset({"test"})
        if module in {"mypy", "pyright", "basedpyright"}:
            return True, frozenset({"typecheck"})
        if module in {"ruff", "flake8", "pylint", "black", "isort"}:
            return True, frozenset({"lint"})
        if module in {"py_compile", "compileall"}:
            return True, frozenset({"syntax"})
        if module in {"build"}:
            return True, frozenset({"build"})
        return False, frozenset()

    if prog in {"pytest", "py.test", "vitest", "jest", "mocha", "tox", "nox", "ctest"}:
        return True, frozenset({"test"})
    if prog == "playwright":
        if args and args[0].lower() == "test":
            return True, frozenset({"test"})
        return False, frozenset()
    if prog in {"mypy", "pyright", "basedpyright", "flow"}:
        return True, frozenset({"typecheck"})
    if prog == "tsc":
        if any(a.lower() in {"--noemit", "-noemit"} for a in args):
            return True, frozenset({"typecheck"})
        return True, frozenset({"build"})
    if prog in {"ruff", "eslint", "flake8", "pylint", "biome", "golangci-lint"}:
        return True, frozenset({"lint"})
    if prog in {"vite", "webpack", "esbuild", "rollup", "parcel", "pyinstaller"}:
        if prog == "vite" and args and args[0].lower() != "build":
            return False, frozenset()
        return True, frozenset({"build"})
    if prog == "node":
        if "--check" in args or "-c" in args:
            return True, frozenset({"syntax"})
        return False, frozenset()
    if prog in _JS_RUNNERS:
        # npm/pnpm/yarn/bun [run] <script>
        sub = [a.lower() for a in args if not a.startswith("-")]
        if not sub:
            return False, frozenset()
        script = sub[1] if sub[0] == "run" and len(sub) >= 2 else sub[0]
        if script in {"test", "tests", "test:unit", "test:e2e", "e2e"} or script.startswith("test:"):
            return True, frozenset({"test"})
        if script in {"build", "compile"} or script.startswith("build:"):
            return True, frozenset({"build"})
        if script in {"lint", "check"} or script.startswith("lint:"):
            return True, frozenset({"lint"})
        if script in {"typecheck", "type-check", "types"}:
            return True, frozenset({"typecheck"})
        return False, frozenset()
    if prog == "cargo":
        subcmd = next((a.lower() for a in args if not a.startswith("-")), "")
        if subcmd == "test":
            return True, frozenset({"test"})
        if subcmd == "build":
            return True, frozenset({"build"})
        if subcmd == "check":
            return True, frozenset({"typecheck"})
        if subcmd == "clippy":
            return True, frozenset({"lint"})
        return False, frozenset()
    if prog == "go":
        subcmd = next((a.lower() for a in args if not a.startswith("-")), "")
        if subcmd == "test":
            return True, frozenset({"test"})
        if subcmd == "build":
            return True, frozenset({"build"})
        if subcmd == "vet":
            return True, frozenset({"lint"})
        return False, frozenset()
    if prog == "make":
        targets = {a.lower() for a in args if not a.startswith("-") and "=" not in a}
        cats: set[VerificationCategory] = set()
        if "test" in targets or "check" in targets:
            cats.add("test")
        if "build" in targets or "all" in targets:
            cats.add("build")
        if "lint" in targets:
            cats.add("lint")
        return (bool(cats), frozenset(cats))
    if prog in {"mvn", "gradle", "gradlew", "dotnet"}:
        lower_args = {a.lower() for a in args}
        cats = set()
        if "test" in lower_args or "verify" in lower_args:
            cats.add("test")
        if lower_args & {"build", "compile", "package"}:
            cats.add("build")
        return (bool(cats), frozenset(cats))
    return False, frozenset()


def parse_command_verification(
    *,
    argv: Sequence[str] | None = None,
    command: str | None = None,
    allow_generic_formal: bool = False,
) -> tuple[bool, frozenset[VerificationCategory]]:
    """Identify whether a command invocation is real verification and which categories it covers."""
    if argv is not None:
        tokens = [str(part) for part in argv if str(part)]
        if not tokens:
            return False, frozenset()
        matched, cats = _classify_segment(tokens)
        if matched:
            return True, cats
        if allow_generic_formal:
            unwrapped = _unwrap_tokens(tokens)
            if unwrapped and _bin_name(unwrapped[0]) not in _NON_VERIFY_PROGRAMS and not any(
                a in _INSPECTION_ONLY_FLAGS for a in unwrapped[1:]
            ):
                return True, frozenset({"generic"})
        return False, frozenset()

    if command is not None and command.strip():
        all_cats: set[VerificationCategory] = set()
        for segment in _SHELL_SEP_RE.split(command.strip()):
            seg = segment.strip()
            if not seg:
                continue
            try:
                seg_tokens = shlex.split(seg)
            except ValueError:
                seg_tokens = seg.split()
            matched, cats = _classify_segment(seg_tokens)
            if matched:
                all_cats.update(cats)
        if all_cats:
            return True, frozenset(all_cats)
    return False, frozenset()


@dataclass(frozen=True)
class TestCounts:
    # Effective count excludes skips and expected failures. None means no known summary.
    count: int | None
    skipped: int = 0
    xfailed: int = 0

    @property
    def all_excluded(self) -> bool:
        return self.count == 0 and self.skipped + self.xfailed > 0


def parse_test_counts(stdout: str, stderr: str) -> TestCounts:
    combined = f"{stdout}\n{stderr}"
    # Prefer the final summary over examples or earlier results in captured output.
    for line in reversed(combined.splitlines()):
        if match := _UNITTEST_RAN_RE.match(line):
            tail = combined.rsplit(line, 1)[-1]
            excluded = dict(_UNITTEST_EXCLUDED_RE.findall(tail))
            skipped = int(excluded.get("skipped", "0"))
            xfailed = int(excluded.get("expected failures", "0"))
            return TestCounts(max(0, int(match[1]) - skipped - xfailed), skipped, xfailed)
        passed = _PYTEST_PASSED_RE.search(line)
        ignored = {key.lower(): int(n) for n, key in _PYTEST_EXCLUDED_RE.findall(line)}
        if passed or ignored:
            return TestCounts(
                int(passed[1]) if passed else 0, ignored.get("skipped", 0), ignored.get("xfailed", 0)
            )
        if _PYTEST_ZERO_RE.search(line):
            return TestCounts(0)
    return TestCounts(None)


def extract_test_count(stdout: str, stderr: str) -> tuple[int | None, bool]:
    count = parse_test_counts(stdout, stderr).count
    return count, count == 0


def _extract_exit_code(data: Mapping[str, object]) -> int | None:
    raw = data.get("exit_code")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    diag = data.get("diagnostic")
    if isinstance(diag, Mapping):
        raw_diag = diag.get("exit_code")
        if isinstance(raw_diag, int) and not isinstance(raw_diag, bool):
            return raw_diag
    return None


def _is_skipped(data: Mapping[str, object]) -> bool:
    diag = data.get("diagnostic")
    return isinstance(diag, Mapping) and diag.get("skipped") is True


def _is_not_executed(status: str, data: Mapping[str, object]) -> bool:
    if status in {"blocked", "denied"}:
        return True
    code = data.get("code")
    return code in {"SUPERSEDED_BY_USER_INPUT", "PERMISSION_DENIED", "WORKSPACE_BUSY"}


def check_identity_from_record(
    tool_name: str,
    data: Mapping[str, object],
    *,
    fallback_argv: Sequence[object] | None = None,
    fallback_cwd: str | None = None,
) -> CheckIdentity:
    """Build a non-truncated, framework-aware CheckIdentity from a ToolResult or Delivery check."""
    cwd = _normalize_cwd(data.get("cwd") or fallback_cwd or ".")
    if tool_name == "run_command":
        raw_argv = data.get("argv")
        argv_seq: Sequence[object] = raw_argv if isinstance(raw_argv, list) else (fallback_argv or ())
        argv_tuple = tuple(str(part) for part in argv_seq)
        return CheckIdentity(kind="command", tool="run_command", cwd=cwd, argv=argv_tuple)
    if tool_name == "bash":
        cmd = " ".join(str(data.get("command") or "").split())
        return CheckIdentity(kind="bash", tool="bash", cwd=cwd, command_normalized=cmd)
    diag = data.get("diagnostic")
    if isinstance(diag, Mapping):
        raw_fw = diag.get("framework")
        framework = str(raw_fw).strip().lower() if isinstance(raw_fw, str) and raw_fw.strip() else None
        return CheckIdentity(
            kind="structured",
            tool=tool_name,
            framework=framework,
            target=str(diag.get("target") or ""),
            selector=str(diag.get("selector") or ""),
            keyword=str(diag.get("keyword") or ""),
            cwd=cwd,
        )
    raw_argv = data.get("argv")
    argv_seq = raw_argv if isinstance(raw_argv, list) else (fallback_argv or ())
    argv_tuple = tuple(str(part) for part in argv_seq)
    return CheckIdentity(
        kind="structured",
        tool=tool_name,
        framework=None,
        cwd=cwd,
        argv=argv_tuple,
    )


def _is_constant_expr(node: ast.AST) -> bool:
    """Return True if an AST expression contains only literal constants (e.g. True, 1 == 1)."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp):
        return _is_constant_expr(node.operand)
    if isinstance(node, ast.BinOp):
        return _is_constant_expr(node.left) and _is_constant_expr(node.right)
    if isinstance(node, ast.BoolOp):
        return all(_is_constant_expr(v) for v in node.values)
    if isinstance(node, ast.Compare):
        return _is_constant_expr(node.left) and all(_is_constant_expr(c) for c in node.comparators)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_constant_expr(e) for e in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            (k is None or _is_constant_expr(k)) and _is_constant_expr(v)
            for k, v in zip(node.keys, node.values, strict=True)
        )
    return False


def extract_python_snippet_code(data: Mapping[str, object] | None) -> str | None:
    """Extract the Python source passed to `run_python_snippet` from its argv."""
    if not isinstance(data, Mapping):
        return None
    raw_argv = data.get("argv")
    if isinstance(raw_argv, (list, tuple)) and len(raw_argv) >= 2:
        if str(raw_argv[-2]) == "run_python_snippet" and isinstance(raw_argv[-1], str):
            return raw_argv[-1]
    return None


def snippet_has_substantive_assertion(code: str | None) -> bool:
    """Return True iff Python snippet imports code and executes at least one non-constant assert."""
    if not isinstance(code, str) or not code.strip() or len(code) > 32768:
        return False
    try:
        tree = ast.parse(code)
    except (RecursionError, SyntaxError, ValueError):
        return False
    has_import = False
    has_real_assert = False
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            has_import = True
        elif isinstance(node, ast.Assert) and not _is_constant_expr(node.test):
            has_real_assert = True
        if has_import and has_real_assert:
            return True
    return False


def classify_delivery_check(
    check: Mapping[str, object],
    *,
    isolated: bool,
) -> tuple[ObservedVerdict, bool, bool]:
    """Classify a Delivery check record into (observed, skipped, zero_tests).

    Checks non-zero exit_code BEFORE zero-test classification so failing runs that
    emit 'Ran 0 tests' are never downgraded to unconfirmed.
    """
    status = str(check.get("status") or "")
    code = check.get("code")
    exit_code = _extract_exit_code(check)
    skipped = _is_skipped(check)
    stdout = str(check.get("stdout") or "")
    stderr = str(check.get("stderr") or "")
    # Delivery captures these counts before clipping the displayed stdout/stderr.
    test_count = check.get("test_count")
    if "all_tests_excluded" in check:
        skipped |= bool(check["all_tests_excluded"])
    else:
        counts = parse_test_counts(stdout, stderr)
        skipped |= counts.all_excluded
        if type(test_count) is not int or counts.count == 0:
            test_count = counts.count
    zero_tests = test_count == 0
    tool_name = str(check.get("tool") or "")

    if _is_not_executed(status, check):
        return "not_executed", skipped, zero_tests
    if status == "cancelled":
        return "cancelled", skipped, zero_tests
    if code == "COMMAND_TIMEOUT":
        return "timed_out", skipped, zero_tests
    # Clean zero-test discovery (pytest / Python 3.12 unittest exit code 5 without errors)
    # is unconfirmed (never valid_pass, and still cannot clear an earlier unresolved failure).
    if exit_code == 5 and zero_tests and not _COLLECTION_ERROR_RE.search(f"{stdout}\n{stderr}"):
        return "unconfirmed", skipped, True
    # Real failure takes precedence over zero-test output (e.g. ImportError + Ran 0 tests).
    if (exit_code is not None and exit_code != 0) or status == "error":
        return "failed", skipped, zero_tests
    if skipped:
        return "skipped", True, zero_tests
    if status == "unknown" or exit_code is None:
        return "unconfirmed", skipped, zero_tests
    if zero_tests:
        return "unconfirmed", skipped, True
    if status != "ok":
        return "failed", skipped, zero_tests

    # Valid exit_code == 0 and status == "ok":
    if tool_name in {"check_syntax", "run_linter"}:
        return "passed", False, False
    if tool_name == "run_python_snippet":
        if (
            snippet_has_substantive_assertion(extract_python_snippet_code(check))
            and isolated
            and check.get("cleanup_confirmed")
            and check.get("input_sha256")
        ):
            return "passed", False, False
        return "unconfirmed", False, False
    if type(test_count) is int and test_count > 0:
        return "passed", False, False
    if isolated and check.get("cleanup_confirmed") and check.get("input_sha256"):
        return "passed", False, False
    return "unconfirmed", False, False


def parse_tool_receipt(result: ToolResult, seq_index: int) -> VerificationReceipt:
    """Parse a runtime ToolResult into a normalized VerificationReceipt."""
    data: Mapping[str, object] = result.data if isinstance(result.data, Mapping) else {}
    tool = result.tool_name
    is_formal = tool == "run_command"
    identity = check_identity_from_record(tool, data)
    executed = not _is_not_executed(result.status, data)
    exit_code = _extract_exit_code(data)
    skipped = _is_skipped(data)
    stdout = str(data.get("stdout") or result.content or "")
    stderr = str(data.get("stderr") or "")
    counts = parse_test_counts(stdout, stderr)
    test_count, zero_tests = counts.count, counts.count == 0
    skipped |= counts.all_excluded
    pm = data.get("process_management")
    cleanup_confirmed = (
        bool(pm.get("cleanup_confirmed"))
        if isinstance(pm, Mapping) and pm.get("cleanup_confirmed") is not None
        else None
    )

    is_verification = False
    categories: frozenset[VerificationCategory] = frozenset()
    if tool in TEST_TOOL_NAMES:
        is_verification = True
        categories = frozenset({"test"})
    elif tool == "run_linter":
        is_verification = True
        categories = frozenset({"lint"})
    elif tool == "check_syntax":
        is_verification = True
        categories = frozenset({"syntax"})
    elif tool == "run_python_snippet":
        if snippet_has_substantive_assertion(extract_python_snippet_code(data)):
            is_verification = True
            categories = frozenset({"generic"})
    elif tool == "run_command":
        raw_argv = data.get("argv")
        argv_list = [str(p) for p in raw_argv] if isinstance(raw_argv, list) else None
        is_verification, categories = parse_command_verification(
            argv=argv_list, allow_generic_formal=True
        )
    elif tool == "bash":
        cmd = str(data.get("command") or "")
        is_verification, categories = parse_command_verification(command=cmd)

    if not executed:
        observed: ObservedVerdict = "not_executed"
    elif result.status == "cancelled":
        observed = "cancelled"
    elif data.get("code") == "COMMAND_TIMEOUT":
        observed = "timed_out"
    elif (
        exit_code == 5
        and zero_tests
        and "test" in categories
        and not _COLLECTION_ERROR_RE.search(f"{stdout}\n{stderr}")
    ):
        observed = "unconfirmed"
    elif (exit_code is not None and exit_code != 0) or result.status == "error":
        observed = "failed"
    elif skipped:
        observed = "skipped"
    elif result.status == "unknown":
        observed = "unconfirmed"
    elif zero_tests and "test" in categories:
        observed = "unconfirmed"
    elif result.status == "ok" and (exit_code is None or exit_code == 0):
        # Structured tools and commands must have exit_code == 0 if provided (and non-skipped).
        if cleanup_confirmed is False:
            observed = "unconfirmed"
        elif exit_code is None and tool in {"run_command", "bash", *TEST_TOOL_NAMES}:
            observed = "unconfirmed"
        else:
            observed = "passed"
    else:
        observed = "unconfirmed"

    valid_pass = is_verification and executed and observed == "passed" and not skipped and not (
        zero_tests and "test" in categories
    )
    return VerificationReceipt(
        operation_id=result.operation_id,
        seq_index=seq_index,
        tool_name=tool,
        is_formal=is_formal,
        is_verification=is_verification,
        identity=identity,
        executed=executed,
        observed=observed,
        valid_pass=valid_pass,
        categories=categories,
        skipped=skipped,
        zero_tests=zero_tests,
        exit_code=exit_code,
        test_count=test_count,
        cleanup_confirmed=cleanup_confirmed,
    )
