"""Compiler crate dependency direction & Rust boundary invariants for Asatsuyu.

Asatsuyu's native equivalent of Alt's `layers` check:
  1. Exactly the 9 canonical crates exist under `asatsuyu/crates/`.
  2. Unidirectional pipeline dependencies:
       syntax -> lexer -> parser -> ast -> hir -> ty -> backend-python -> cli
     with `asatsuyu-syntax` having zero external or internal dependencies, and
     `asatsuyu-runtime-python` completely isolated from compiler crates.
  3. `unsafe_code = "deny"` at workspace level, inherited by all compiler crates,
     with `#[allow(unsafe_code)]` permitted only in explicit allowlisted files
     with an adjacent `// SAFETY:` comment.
  4. No `println!`, `eprintln!`, or `std::process::exit` in non-test `src/`
     of the 7 compiler library crates.
"""

from __future__ import annotations

import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from .common import resolve_repo_root

PIPELINE_ORDER: tuple[str, ...] = (
    "asatsuyu-syntax",
    "asatsuyu-lexer",
    "asatsuyu-parser",
    "asatsuyu-ast",
    "asatsuyu-hir",
    "asatsuyu-ty",
    "asatsuyu-backend-python",
    "asatsuyu-cli",
)

RUNTIME_CRATE = "asatsuyu-runtime-python"
CANONICAL_CRATES: frozenset[str] = frozenset((*PIPELINE_ORDER, RUNTIME_CRATE))
LIBRARY_CRATES: frozenset[str] = frozenset(PIPELINE_ORDER[:-1])  # everything except cli

# Explicit allowlist for `#[allow(unsafe_code)]` in compiler crates (must carry `// SAFETY:`).
UNSAFE_ALLOWLIST: frozenset[str] = frozenset(
    {"asatsuyu/crates/asatsuyu-syntax/src/syntax_kind.rs"}
)

FORBIDDEN_LIB_CALL_RE = re.compile(
    r"\b(?:println!|eprintln!|std::process::exit|process::exit)\b"
)
ALLOW_UNSAFE_RE = re.compile(r"#!?\[\s*allow\s*\(\s*unsafe_code\s*\)\s*\]")
CFG_TEST_RE = re.compile(r"^\s*#\s*\[\s*cfg\s*\(\s*test\s*\)\s*\]")


@dataclass(frozen=True)
class CrateFinding:
    code: str
    path: str
    message: str


def _strip_comments_and_strings(src: str) -> list[tuple[int, str]]:
    """Return (1-based line_no, code_only_line) with comments & string contents blanked."""
    out_lines: list[tuple[int, str]] = []
    in_block_comment = 0
    in_string = False
    raw_hashes = -1
    buf: list[str] = []
    line_no = 1
    i = 0
    n = len(src)

    while i < n:
        ch = src[i]
        if ch == "\n":
            out_lines.append((line_no, "".join(buf)))
            buf.clear()
            line_no += 1
            i += 1
            continue

        if in_block_comment > 0:
            if ch == "/" and i + 1 < n and src[i + 1] == "*":
                in_block_comment += 1
                i += 2
                continue
            if ch == "*" and i + 1 < n and src[i + 1] == "/":
                in_block_comment -= 1
                i += 2
                continue
            i += 1
            continue

        if raw_hashes >= 0:
            if ch == '"':
                end_hashes = 0
                j = i + 1
                while end_hashes < raw_hashes and j < n and src[j] == "#":
                    end_hashes += 1
                    j += 1
                if end_hashes == raw_hashes:
                    raw_hashes = -1
                    i = j
                    continue
            i += 1
            continue

        if in_string:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue

        # Line comment
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        # Block comment
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            in_block_comment = 1
            i += 2
            continue
        # Raw string r#"..."# or br#"..."#
        if ch == "r" and (i == 0 or not (src[i - 1].isalnum() or src[i - 1] == "_")):
            j = i + 1
            hashes = 0
            while j < n and src[j] == "#":
                hashes += 1
                j += 1
            if j < n and src[j] == '"':
                raw_hashes = hashes
                buf.append('""')
                i = j + 1
                continue
        if ch == '"':
            in_string = True
            buf.append('""')
            i += 1
            continue

        buf.append(ch)
        i += 1

    if buf or not out_lines:
        out_lines.append((line_no, "".join(buf)))
    return out_lines


def _strip_cfg_test_blocks(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Exclude `#[cfg(test)] mod ... { ... }` and `#[cfg(test)] fn ... { ... }` items."""
    kept: list[tuple[int, str]] = []
    i = 0
    n = len(lines)
    while i < n:
        ln, text = lines[i]
        if CFG_TEST_RE.match(text):
            # Skip attribute + following item (brace-balanced block or single semicolon stmt)
            i += 1
            depth = 0
            saw_brace = False
            while i < n:
                _, body_text = lines[i]
                for c in body_text:
                    if c == "{":
                        depth += 1
                        saw_brace = True
                    elif c == "}":
                        depth -= 1
                if saw_brace and depth <= 0:
                    i += 1
                    break
                if not saw_brace and ";" in body_text:
                    i += 1
                    break
                i += 1
            continue
        kept.append((ln, text))
        i += 1
    return kept


def check_crate_deps(repo_root: Path) -> list[CrateFinding]:
    findings: list[CrateFinding] = []
    ws_dir = repo_root / "asatsuyu"
    ws_toml = ws_dir / "Cargo.toml"
    crates_dir = ws_dir / "crates"

    if not ws_toml.is_file() or not crates_dir.is_dir():
        findings.append(
            CrateFinding("CRATE-00", "asatsuyu/Cargo.toml", "Rust workspace not found")
        )
        return findings

    # 1. Workspace lint check: unsafe_code = "deny"
    try:
        ws_data = tomllib.loads(ws_toml.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        findings.append(CrateFinding("CRATE-00", "asatsuyu/Cargo.toml", str(exc)))
        return findings

    ws_rust_lints = (
        ws_data.get("workspace", {}).get("lints", {}).get("rust", {})
        if isinstance(ws_data, dict)
        else {}
    )
    if ws_rust_lints.get("unsafe_code") != "deny":
        findings.append(
            CrateFinding(
                "CRATE-UNSAFE",
                "asatsuyu/Cargo.toml",
                '[workspace.lints.rust] must set `unsafe_code = "deny"`',
            )
        )

    # 2. Crate set check (9 canonical crates)
    actual_crates = sorted(
        d.name
        for d in crates_dir.iterdir()
        if d.is_dir() and (d / "Cargo.toml").is_file()
    )
    for name in actual_crates:
        if name not in CANONICAL_CRATES:
            findings.append(
                CrateFinding(
                    "CRATE-COUNT",
                    f"asatsuyu/crates/{name}/Cargo.toml",
                    f"unexpected crate {name!r}; CLAUDE.md fixes the 9-crate architecture "
                    "(update ADR + crate_deps.py only after explicit design approval)",
                )
            )
    for expected in sorted(CANONICAL_CRATES):
        if expected not in actual_crates:
            findings.append(
                CrateFinding(
                    "CRATE-COUNT",
                    f"asatsuyu/crates/{expected}",
                    f"expected canonical crate {expected!r} is missing",
                )
            )

    rank = {name: idx for idx, name in enumerate(PIPELINE_ORDER)}

    # 3. Per-crate dependency direction, isolation, and lint inheritance
    for name in actual_crates:
        if name not in CANONICAL_CRATES:
            continue
        toml_path = crates_dir / name / "Cargo.toml"
        rel_toml = toml_path.relative_to(repo_root).as_posix()
        try:
            data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            findings.append(CrateFinding("CRATE-TOML", rel_toml, str(exc)))
            continue

        deps = data.get("dependencies") or {}
        if not isinstance(deps, dict):
            deps = {}

        if name == "asatsuyu-syntax" and deps:
            findings.append(
                CrateFinding(
                    "CRATE-DEPS",
                    rel_toml,
                    f"asatsuyu-syntax must have zero [dependencies], found: {', '.join(sorted(deps))}",
                )
            )

        if name == RUNTIME_CRATE:
            for dep in sorted(deps):
                if dep in CANONICAL_CRATES:
                    findings.append(
                        CrateFinding(
                            "CRATE-ISOLATION",
                            rel_toml,
                            f"{RUNTIME_CRATE} must remain independent of compiler crate {dep!r}",
                        )
                    )
            continue

        # Compiler crate checks
        lints = data.get("lints")
        if not (isinstance(lints, dict) and lints.get("workspace") is True):
            findings.append(
                CrateFinding(
                    "CRATE-UNSAFE",
                    rel_toml,
                    f"{name} must inherit `[lints] workspace = true` (enforces unsafe_code = deny)",
                )
            )

        my_rank = rank[name]
        for dep in sorted(deps):
            if dep == RUNTIME_CRATE or dep == "pyo3":
                findings.append(
                    CrateFinding(
                        "CRATE-ISOLATION",
                        rel_toml,
                        f"compiler crate {name} must not depend on {dep!r}",
                    )
                )
            elif dep in rank and rank[dep] >= my_rank:
                findings.append(
                    CrateFinding(
                        "CRATE-DEPS",
                        rel_toml,
                        f"reverse/same-layer dependency: {name} (stage {my_rank}) -> {dep} (stage {rank[dep]})",
                    )
                )

    # 4. Source scans in compiler crates (unsafe allowlist + no println/eprintln/exit in lib crates)
    for name in PIPELINE_ORDER:
        src_dir = crates_dir / name / "src"
        if not src_dir.is_dir():
            continue
        for rs_file in sorted(src_dir.rglob("*.rs")):
            rel_rs = rs_file.relative_to(repo_root).as_posix()
            raw_text = rs_file.read_text(encoding="utf-8")
            raw_lines = raw_text.splitlines()
            stripped = _strip_cfg_test_blocks(_strip_comments_and_strings(raw_text))

            for line_no, code in stripped:
                if ALLOW_UNSAFE_RE.search(code):
                    if rel_rs not in UNSAFE_ALLOWLIST:
                        findings.append(
                            CrateFinding(
                                "CRATE-UNSAFE",
                                f"{rel_rs}:{line_no}",
                                "unexpected `allow(unsafe_code)` outside explicit allowlist",
                            )
                        )
                    else:
                        window = "\n".join(
                            raw_lines[max(0, line_no - 1) : min(len(raw_lines), line_no + 8)]
                        )
                        if "// SAFETY:" not in window:
                            findings.append(
                                CrateFinding(
                                    "CRATE-UNSAFE",
                                    f"{rel_rs}:{line_no}",
                                    "`allow(unsafe_code)` must include a `// SAFETY:` comment",
                                )
                            )

                if name in LIBRARY_CRATES:
                    m = FORBIDDEN_LIB_CALL_RE.search(code)
                    if m:
                        findings.append(
                            CrateFinding(
                                "CRATE-IO",
                                f"{rel_rs}:{line_no}",
                                f"library crate {name} must not call `{m.group(0)}` "
                                "(terminal I/O and process exit belong exclusively to asatsuyu-cli)",
                            )
                        )

    return findings


def run(
    args: list[str],
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    cwd: str | None = None,
) -> int:
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr

    root_arg = ""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-h", "--help"):
            out.write("usage: asatsuyu-harness crate-deps [--root DIR]\n")
            return 0
        if arg == "--root" and i + 1 < len(args):
            root_arg = args[i + 1]
            i += 2
        else:
            err.write(f"error: unknown argument {arg!r}\n")
            return 2

    repo_root = Path(root_arg).resolve() if root_arg else resolve_repo_root(cwd)
    findings = check_crate_deps(repo_root)
    if findings:
        for f in findings:
            out.write(f"VIOLATION [{f.code}] {f.path}: {f.message}\n")
        return 1
    out.write(
        f"OK: crate-deps clean ({len(CANONICAL_CRATES)} crates, pipeline unidirectional, library I/O & unsafe boundaries intact)\n"
    )
    return 0
