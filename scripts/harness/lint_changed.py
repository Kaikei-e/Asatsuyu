"""Stop-hook & CLI changed-file lint gate for Asatsuyu."""

from __future__ import annotations

import os
import py_compile
import shutil
import sys
from pathlib import Path
from typing import TextIO

from .common import read_json_payload, resolve_repo_root, run_cmd
from .crate_deps import check_crate_deps
from .selfcheck import run_selfcheck


def _changed_files(repo_root: Path, env: dict[str, str]) -> list[str]:
    res = run_cmd(
        [
            "git",
            "-C",
            str(repo_root),
            "--no-optional-locks",
            "-c",
            "core.quotePath=false",
            "status",
            "--porcelain",
            "-uall",
        ],
        env=env,
    )
    if res.returncode != 0:
        return []
    files: list[str] = []
    for line in res.stdout.splitlines():
        if len(line) < 4:
            continue
        xy = line[:2]
        if xy in (" D", "D ", "DD"):
            continue
        raw = line[3:]
        if ("R" in xy or "C" in xy) and " -> " in raw:
            raw = raw.split(" -> ", 1)[1]
        if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
            raw = raw[1:-1]
        files.append(Path(raw).as_posix())
    return files


def check_changed(
    repo_root: Path,
    *,
    env: dict[str, str] | None = None,
) -> list[str]:
    eff_env = dict(os.environ) if env is None else dict(env)
    changed = _changed_files(repo_root, eff_env)
    if not changed:
        return []

    errors: list[str] = []

    # 1. DocDag checks when docs/adr/* or docdag.yaml changed
    adr_changed = any(
        p.startswith("docs/adr/") or p == "docdag.yaml" for p in changed
    )
    if adr_changed:
        v = run_cmd(["docdag", "validate"], cwd=repo_root, env=eff_env)
        if v.not_found or v.returncode != 0:
            errors.append(f"docdag validate failed:\n{(v.stdout + v.stderr).strip()}")
        if "docdag.yaml" in changed:
            l = run_cmd(["docdag", "lint", "--strict"], cwd=repo_root, env=eff_env)
            if l.not_found or l.returncode != 0:
                errors.append(f"docdag lint --strict failed:\n{(l.stdout + l.stderr).strip()}")

    # 2. Rust fmt + crate-deps when Rust workspace files changed
    rust_changed = any(
        p.startswith("asatsuyu/") and (p.endswith(".rs") or p.endswith("Cargo.toml"))
        for p in changed
    )
    if rust_changed:
        dep_findings = check_crate_deps(repo_root)
        if dep_findings:
            errors.append(
                "crate-deps violations:\n"
                + "\n".join(f"  [{f.code}] {f.path}: {f.message}" for f in dep_findings)
            )
        fmt = run_cmd(["cargo", "fmt", "--all", "--check"], cwd=repo_root / "asatsuyu", env=eff_env)
        if not fmt.not_found and fmt.returncode != 0:
            errors.append("cargo fmt --all --check failed; run `cd asatsuyu && cargo fmt --all`")

    # 3. Harness selfcheck when harness / hook / docs config changed
    harness_changed = any(
        p in ("CLAUDE.md", "AGENTS.md")
        or p.startswith((".claude/", ".agents/", ".codex/", "scripts/harness/"))
        for p in changed
    )
    if harness_changed:
        sc_findings, _ = run_selfcheck(repo_root, env=eff_env)
        if sc_findings:
            errors.append(
                "selfcheck violations:\n"
                + "\n".join(f"  {f.code} {f.path}: {f.message}" for f in sc_findings)
            )

    # 4. Changed Python files syntax (+ ruff if available)
    py_files = [
        repo_root / p
        for p in changed
        if p.endswith(".py") and (repo_root / p).is_file()
    ]
    if py_files:
        for pyf in py_files:
            try:
                py_compile.compile(str(pyf), doraise=True)
            except py_compile.PyCompileError as exc:
                errors.append(f"python syntax error in {pyf.relative_to(repo_root)}: {exc}")
        if shutil.which("ruff", path=eff_env.get("PATH", "")):
            r = run_cmd(
                ["ruff", "check", *[str(p) for p in py_files]],
                cwd=repo_root,
                env=eff_env,
            )
            if r.returncode != 0:
                errors.append(f"ruff check failed:\n{(r.stdout + r.stderr).strip()}")

    return errors


def run(
    args: list[str],
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> int:
    in_stream = sys.stdin if stdin is None else stdin
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    eff_env = dict(os.environ) if env is None else dict(env)

    hook = "--hook" in args
    if hook and in_stream is not None:
        raw = in_stream.read().encode("utf-8")
        if raw.strip():
            payload, _ = read_json_payload(raw)
            if isinstance(payload, dict) and payload.get("stop_hook_active") is True:
                return 0

    repo_root = resolve_repo_root(cwd, env=eff_env)
    errors = check_changed(repo_root, env=eff_env)
    if errors:
        msg = "lint-changed gate failed:\n" + "\n\n".join(errors) + "\n"
        if hook:
            err.write(msg)
            return 2
        out.write(msg)
        return 1
    if not hook:
        out.write("OK: lint-changed clean\n")
    return 0
