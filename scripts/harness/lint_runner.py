"""Canonical unified lint runner (`./scripts/lint/run.sh <target>`)."""

from __future__ import annotations

import os
import py_compile
import re
import shutil
import sys
from pathlib import Path
from typing import TextIO

from .adr_gate import run_adr_lint
from .common import resolve_repo_root, run_cmd
from .crate_deps import run as run_crate_deps
from .hygiene import run as run_hygiene
from .selfcheck import run as run_selfcheck

TARGETS: tuple[str, ...] = (
    "rust",
    "python",
    "adr",
    "docs",
    "harness",
    "workflow-safety",
    "repo",
    "all",
)

ELEVATED_TRIGGER_RE = re.compile(r"^\s*(?:pull_request_target|workflow_run)\s*:")
SWALLOW_RE = re.compile(r"(?:\|\|\s*(?:true|:|echo\b|exit\s+0)|continue-on-error\s*:\s*true)")
SWALLOW_OK_RE = re.compile(r"#\s*swallow-ok\s*:\s*\S.{9,}")


def check_workflow_safety(repo_root: Path, stdout: TextIO) -> int:
    """Enforce baseline GitHub Actions fork-PR & non-swallowing safety rules."""
    wf_dir = repo_root / ".github" / "workflows"
    if not wf_dir.is_dir():
        stdout.write("OK: no .github/workflows directory\n")
        return 0
    findings: list[str] = []
    for path in sorted(wf_dir.iterdir()):
        if path.suffix not in (".yml", ".yaml") or not path.is_file():
            continue
        rel = path.relative_to(repo_root).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        for idx, line in enumerate(lines, start=1):
            stripped = line.lstrip()
            if stripped.startswith("#"):
                continue
            if ELEVATED_TRIGGER_RE.match(line):
                findings.append(
                    f"{rel}:{idx}: forbidden elevated-trust trigger (`pull_request_target` / `workflow_run`)"
                )
            if SWALLOW_RE.search(line):
                prev_non_blank = ""
                for prev_idx in range(idx - 2, -1, -1):
                    if lines[prev_idx].strip():
                        prev_non_blank = lines[prev_idx]
                        break
                if not (SWALLOW_OK_RE.search(line) or SWALLOW_OK_RE.search(prev_non_blank)):
                    findings.append(
                        f"{rel}:{idx}: swallows command/step failure without `# swallow-ok: <reason (>=10 chars)>`"
                    )
    if findings:
        for f in findings:
            stdout.write(f"VIOLATION {f}\n")
        return 1
    stdout.write("OK: workflow-safety baseline clean\n")
    return 0


def _run_rust(repo_root: Path, out: TextIO, err: TextIO, env: dict[str, str]) -> int:
    ws = repo_root / "asatsuyu"
    rc = 0
    out.write("==> [rust] cargo fmt --all --check\n")
    r1 = run_cmd(["cargo", "fmt", "--all", "--check"], cwd=ws, env=env, timeout=300)
    if r1.stdout:
        out.write(r1.stdout)
    if r1.stderr:
        err.write(r1.stderr)
    if r1.returncode != 0:
        rc = 1

    out.write("==> [rust] cargo clippy --workspace --all-targets -- -D warnings\n")
    r2 = run_cmd(
        ["cargo", "clippy", "--workspace", "--all-targets", "--", "-D", "warnings"],
        cwd=ws,
        env=env,
        timeout=600,
    )
    if r2.stdout:
        out.write(r2.stdout)
    if r2.stderr:
        err.write(r2.stderr)
    if r2.returncode != 0:
        rc = 1
    return rc


def _run_python(repo_root: Path, out: TextIO, err: TextIO, env: dict[str, str]) -> int:
    py_files: list[Path] = []
    for sub in ("scripts", "tests"):
        base = repo_root / sub
        if base.is_dir():
            for p in sorted(base.rglob("*.py")):
                if "__pycache__" not in p.parts:
                    py_files.append(p)

    out.write(f"==> [python] py_compile ({len(py_files)} files)\n")
    rc = 0
    for p in py_files:
        try:
            py_compile.compile(str(p), doraise=True)
        except py_compile.PyCompileError as exc:
            err.write(f"syntax error: {exc}\n")
            rc = 1

    if shutil.which("ruff", path=env.get("PATH", "")):
        out.write("==> [python] ruff check\n")
        r = run_cmd(["ruff", "check", "scripts", "tests"], cwd=repo_root, env=env)
        if r.stdout:
            out.write(r.stdout)
        if r.stderr:
            err.write(r.stderr)
        if r.returncode != 0:
            rc = 1
    if rc == 0:
        out.write(f"OK: python static check clean ({len(py_files)} files)\n")
    return rc


def _run_docs(repo_root: Path, out: TextIO, err: TextIO, env: dict[str, str]) -> int:
    out.write("==> [docs] python3 scripts/check_docs_sync.py\n")
    r = run_cmd([sys.executable, "scripts/check_docs_sync.py"], cwd=repo_root, env=env)
    if r.stdout:
        out.write(r.stdout)
    if r.stderr:
        err.write(r.stderr)
    return 0 if r.returncode == 0 else 1


def _run_harness(repo_root: Path, out: TextIO, err: TextIO, env: dict[str, str]) -> int:
    rc = 0
    out.write("==> [harness] selfcheck\n")
    if run_selfcheck(["--root", str(repo_root)], stdout=out, stderr=err, env=env) != 0:
        rc = 1
    out.write("==> [harness] crate-deps\n")
    if run_crate_deps(["--root", str(repo_root)], stdout=out, stderr=err) != 0:
        rc = 1
    out.write("==> [harness] hygiene\n")
    if run_hygiene(["--repo-root", str(repo_root)], stdout=out, stderr=err, env=env) != 0:
        rc = 1
    test_file = repo_root / "tests" / "test_harness.py"
    if test_file.is_file() and shutil.which("pytest", path=env.get("PATH", "")):
        out.write("==> [harness] pytest tests/test_harness.py\n")
        r = run_cmd(["pytest", "tests/test_harness.py", "-v", "--tb=short"], cwd=repo_root, env=env)
        if r.stdout:
            out.write(r.stdout)
        if r.stderr:
            err.write(r.stderr)
        if r.returncode != 0:
            rc = 1
    return rc


def _run_repo(repo_root: Path, out: TextIO, err: TextIO, env: dict[str, str]) -> int:
    rc = 0
    if run_adr_lint(repo_root, stdout=out, stderr=err, env=env) != 0:
        rc = 1
    if _run_docs(repo_root, out, err, env) != 0:
        rc = 1
    if run_selfcheck(["--root", str(repo_root)], stdout=out, stderr=err, env=env) != 0:
        rc = 1
    if run_crate_deps(["--root", str(repo_root)], stdout=out, stderr=err) != 0:
        rc = 1
    if run_hygiene(["--repo-root", str(repo_root)], stdout=out, stderr=err, env=env) != 0:
        rc = 1
    if check_workflow_safety(repo_root, out) != 0:
        rc = 1
    return rc


def run(
    args: list[str],
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> int:
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    eff_env = dict(os.environ) if env is None else dict(env)

    if not args or args[0] in ("-h", "--help"):
        out.write(
            "usage: ./scripts/lint/run.sh [--list | <target>]\n"
            f"targets: {', '.join(TARGETS)}\n"
        )
        return 0
    if args[0] == "--list":
        for t in TARGETS:
            out.write(t + "\n")
        return 0

    target = args[0]
    if target not in TARGETS:
        err.write(f"error: unknown lint target {target!r} (valid: {', '.join(TARGETS)})\n")
        return 2

    repo_root = resolve_repo_root(cwd, env=eff_env)

    if target == "rust":
        return _run_rust(repo_root, out, err, eff_env)
    if target == "python":
        return _run_python(repo_root, out, err, eff_env)
    if target == "adr":
        return run_adr_lint(repo_root, stdout=out, stderr=err, env=eff_env)
    if target == "docs":
        return _run_docs(repo_root, out, err, eff_env)
    if target == "harness":
        return _run_harness(repo_root, out, err, eff_env)
    if target == "workflow-safety":
        return check_workflow_safety(repo_root, out)
    if target == "repo":
        return _run_repo(repo_root, out, err, eff_env)

    # `all`: run every suite sequentially and print a PASS/FAIL summary
    results: list[tuple[str, str]] = []
    overall = 0
    for name, fn in (
        ("rust", lambda: _run_rust(repo_root, out, err, eff_env)),
        ("python", lambda: _run_python(repo_root, out, err, eff_env)),
        ("adr", lambda: run_adr_lint(repo_root, stdout=out, stderr=err, env=eff_env)),
        ("docs", lambda: _run_docs(repo_root, out, err, eff_env)),
        ("harness", lambda: _run_harness(repo_root, out, err, eff_env)),
        ("workflow-safety", lambda: check_workflow_safety(repo_root, out)),
    ):
        rc = fn()
        results.append((name, "PASS" if rc == 0 else "FAIL"))
        if rc != 0:
            overall = 1

    out.write("\n==> lint summary\n")
    for name, status in results:
        out.write(f"  {name:<18} {status}\n")
    return overall
