"""Worktree hygiene scanner (CHECK-06): 0-byte truncations and stray native binaries."""

from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from .common import resolve_repo_root, run_cmd

DEFAULT_EMPTY_GLOBS: tuple[str, ...] = (
    "**/__init__.py",
    "**/.gitkeep",
    "**/py.typed",
)

MACHO_MAGICS: frozenset[bytes] = frozenset(
    {
        b"\xfe\xed\xfa\xce",
        b"\xce\xfa\xed\xfe",
        b"\xfe\xed\xfa\xcf",
        b"\xcf\xfa\xed\xfe",
        b"\xca\xfe\xba\xbe",
        b"\xbe\xba\xfe\xca",
    }
)


@dataclass(frozen=True)
class HygieneFinding:
    code: str
    path: str
    detail: str


@dataclass(frozen=True)
class HygieneStats:
    tracked: int
    untracked: int
    binary_candidates: int


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    pat = pattern.strip().removeprefix("./")
    parts: list[str] = ["^"]
    i = 0
    n = len(pat)
    while i < n:
        if pat.startswith("**/", i):
            parts.append("(?:.+/)?")
            i += 3
        elif pat.startswith("/**", i) and i + 3 == n:
            parts.append("/.+")
            i += 3
        elif pat.startswith("**", i):
            parts.append(".*")
            i += 2
        elif pat[i] == "*":
            parts.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(pat[i]))
            i += 1
    parts.append("$")
    return re.compile("".join(parts))


def _load_allowlist(repo_root: Path, explicit: Path | None) -> list[re.Pattern[str]]:
    path = explicit
    if path is None:
        candidate = repo_root / "scripts" / "lint" / "empty_file_allowlist.toml"
        if candidate.is_file():
            path = candidate
    elif not path.is_file():
        raise ValueError(f"allowlist file not found: {path}")

    if path is None:
        globs = list(DEFAULT_EMPTY_GLOBS)
    else:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        section = data.get("untracked_empty") if isinstance(data, dict) else None
        raw_globs = section.get("globs") if isinstance(section, dict) else None
        if not isinstance(raw_globs, list) or not all(
            isinstance(g, str) and g.strip() for g in raw_globs
        ):
            raise ValueError(
                f"allowlist {path} must define [untracked_empty].globs as non-empty strings"
            )
        globs = list(raw_globs)
    return [_glob_to_regex(g) for g in globs]


def _detect_native_binary(path: Path) -> str:
    try:
        st = path.lstat()
    except OSError:
        return ""
    import stat

    if not stat.S_ISREG(st.st_mode) or st.st_size < 4:
        return ""
    try:
        with path.open("rb") as fh:
            head = fh.read(4)
    except OSError:
        return ""
    if head == b"\x7fELF":
        return "ELF binary"
    if head in MACHO_MAGICS:
        return "Mach-O binary"
    if head[:2] == b"MZ" and path.suffix.lower() in (".exe", ".dll", ".pyd"):
        return "PE binary"
    return ""


def _git_z_list(repo_root: Path, args: list[str], env: dict[str, str]) -> list[str]:
    res = run_cmd(["git", "-C", str(repo_root), *args], env=env)
    if res.not_found or res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr.strip()}")
    return [entry for entry in res.stdout.split("\x00") if entry]


def _git_head_blob_size(repo_root: Path, rel_path: str, env: dict[str, str]) -> int | None:
    res = run_cmd(
        ["git", "-C", str(repo_root), "cat-file", "-s", f"HEAD:{rel_path}"],
        env=env,
    )
    if res.returncode != 0:
        return None
    try:
        return int(res.stdout.strip())
    except ValueError:
        return None


def check_hygiene(
    repo_root: Path,
    *,
    allowlist: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[list[HygieneFinding], HygieneStats]:
    eff_env = dict(os.environ) if env is None else dict(env)
    wt_check = run_cmd(
        ["git", "-C", str(repo_root), "rev-parse", "--is-inside-work-tree"],
        env=eff_env,
    )
    if wt_check.returncode != 0 or wt_check.stdout.strip() != "true":
        raise RuntimeError(f"not inside a git worktree: {repo_root}")

    allow_res = _load_allowlist(repo_root, allowlist)

    # Tracked regular files (100644 / 100755)
    ls_res = run_cmd(["git", "-C", str(repo_root), "ls-files", "-s", "-z"], env=eff_env)
    if ls_res.returncode != 0:
        raise RuntimeError(f"git ls-files failed: {ls_res.stderr.strip()}")
    tracked: list[str] = []
    seen_tracked: set[str] = set()
    for entry in ls_res.stdout.split("\x00"):
        if not entry or "\t" not in entry:
            continue
        meta, rel = entry.split("\t", 1)
        mode = meta.split(" ", 1)[0]
        if mode in ("100644", "100755") and rel not in seen_tracked:
            seen_tracked.add(rel)
            tracked.append(rel)

    untracked = _git_z_list(
        repo_root, ["ls-files", "--others", "--exclude-standard", "-z"], eff_env
    )
    staged_am = _git_z_list(
        repo_root, ["diff", "--cached", "--name-only", "--diff-filter=AM", "-z"], eff_env
    )
    staged_a = _git_z_list(
        repo_root, ["diff", "--cached", "--name-only", "--diff-filter=A", "-z"], eff_env
    )

    findings: list[HygieneFinding] = []
    import stat

    # 1. Tracked files truncated to 0 bytes (when HEAD was non-empty)
    for rel in tracked:
        full = repo_root / rel
        try:
            st = full.lstat()
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and st.st_size == 0:
            head_size = _git_head_blob_size(repo_root, rel, eff_env)
            if head_size is not None and head_size > 0:
                findings.append(
                    HygieneFinding(
                        "HYGIENE-ZERO-TRACKED",
                        rel,
                        f"tracked file truncated to 0 bytes (HEAD size was {head_size} bytes)",
                    )
                )

    def matches_allow(rel_p: str) -> bool:
        return any(rx.match(rel_p) for rx in allow_res)

    # 2. Untracked and newly staged 0-byte files not in allowlist
    for code, bucket in (
        ("HYGIENE-ZERO-UNTRACKED", untracked),
        ("HYGIENE-ZERO-STAGED", staged_a),
    ):
        for rel in bucket:
            if matches_allow(rel):
                continue
            full = repo_root / rel
            try:
                st = full.lstat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_size == 0:
                findings.append(
                    HygieneFinding(
                        code,
                        rel,
                        "empty 0-byte file outside empty_file_allowlist.toml",
                    )
                )

    # 3. Stray binary artifacts among untracked and staged AM files
    bin_candidates = sorted(set(untracked) | set(staged_am))
    for rel in bin_candidates:
        kind = _detect_native_binary(repo_root / rel)
        if kind:
            findings.append(
                HygieneFinding(
                    "HYGIENE-BINARY",
                    rel,
                    f"unexpected {kind} artifact in worktree (remove or add build output dir to .gitignore)",
                )
            )

    return findings, HygieneStats(
        tracked=len(tracked),
        untracked=len(untracked),
        binary_candidates=len(bin_candidates),
    )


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

    repo_arg = ""
    allow_arg = ""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-h", "--help"):
            out.write("usage: asatsuyu-harness hygiene [--repo-root DIR] [--allowlist FILE]\n")
            return 0
        if arg == "--repo-root" and i + 1 < len(args):
            repo_arg = args[i + 1]
            i += 2
        elif arg == "--allowlist" and i + 1 < len(args):
            allow_arg = args[i + 1]
            i += 2
        else:
            err.write(f"ERROR: unknown argument {arg!r}\n")
            return 2

    repo_root = Path(repo_arg).resolve() if repo_arg else resolve_repo_root(cwd, env=env)
    allow_path = Path(allow_arg).resolve() if allow_arg else None
    try:
        findings, stats = check_hygiene(repo_root, allowlist=allow_path, env=env)
    except (RuntimeError, ValueError) as exc:
        err.write(f"ERROR: {exc}\n")
        return 2

    if findings:
        for f in findings:
            out.write(f"[{f.code}] {f.path}: {f.detail}\n")
        return 1

    out.write(
        f"OK: worktree hygiene clean (tracked={stats.tracked}, untracked={stats.untracked}, binary_candidates={stats.binary_candidates})\n"
    )
    return 0
