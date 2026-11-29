"""ADR supersedes body-mention gate and combined DocDag ADR lint runner."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import TextIO

from .common import ADR_FILENAME_RE, resolve_repo_root, run_cmd, split_frontmatter

SUP_KEY_RE = re.compile(r"^supersedes\s*:\s*(.*)$")
SUP_ITEM_RE = re.compile(r"(?i)^(?:\[\[)?(?:ADR-)?(\d{4})(?:\|[^\]]*)?(?:\]\])?$")
BLOCK_ITEM_RE = re.compile(r"^\s*-\s+(.*)$")
BODY_REF_RE = re.compile(
    r"(?:\[\[(\d{4})(?:\|[^\]\n]*)?\]\]|\bADR[\s-]+(\d{4})\b|\]\((?:\./)?(\d{4})-[^)\s]+\.md\))",
    re.IGNORECASE,
)


def _strip_yaml_comment(raw: str) -> str:
    quote = ""
    bracket = 0
    for idx, ch in enumerate(raw):
        if quote:
            if ch == quote and (idx == 0 or raw[idx - 1] != "\\"):
                quote = ""
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == "[":
            bracket += 1
        elif ch == "]" and bracket > 0:
            bracket -= 1
        elif ch == "#" and bracket == 0 and (idx == 0 or raw[idx - 1] in (" ", "\t")):
            return raw[:idx]
    return raw


def _normalize_adr_id(token: str) -> str:
    val = token.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        val = val[1:-1].strip()
    m = SUP_ITEM_RE.match(val)
    return m.group(1) if m else ""


def parse_supersedes(fm_lines: list[str] | None) -> list[str]:
    if not fm_lines:
        return []
    targets: list[str] = []
    seen: set[str] = set()

    def add(tok: str) -> None:
        adr_id = _normalize_adr_id(tok)
        if adr_id and adr_id not in seen:
            seen.add(adr_id)
            targets.append(adr_id)

    idx = 0
    while idx < len(fm_lines):
        m = SUP_KEY_RE.match(fm_lines[idx])
        if not m:
            idx += 1
            continue
        rest = _strip_yaml_comment(m.group(1)).strip()
        if rest.startswith("["):
            combined = rest
            while "]" not in combined and idx + 1 < len(fm_lines):
                idx += 1
                combined += " " + _strip_yaml_comment(fm_lines[idx]).strip()
            inner = combined[1 : combined.find("]")] if "]" in combined else combined[1:]
            for item in inner.split(","):
                if item.strip():
                    add(item)
            idx += 1
        elif rest == "":
            idx += 1
            while idx < len(fm_lines):
                sub = fm_lines[idx]
                stripped = sub.strip()
                if not stripped or stripped.startswith("#"):
                    idx += 1
                    continue
                bm = BLOCK_ITEM_RE.match(sub)
                if not bm:
                    break
                raw = _strip_yaml_comment(bm.group(1)).strip()
                if raw:
                    add(raw)
                idx += 1
        else:
            add(rest)
            idx += 1
    return targets


def body_mentioned_ids(body: str) -> set[str]:
    ids: set[str] = set()
    for m in BODY_REF_RE.finditer(body):
        for grp in m.groups():
            if grp:
                ids.add(grp)
    return ids


def run_adr_gate(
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

    base_rev = ""
    adr_dir_arg = "docs/adr"
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-h", "--help"):
            out.write("usage: adr-gate --base REV [--dir PATH]\n")
            return 0
        if arg == "--base":
            if i + 1 >= len(args):
                err.write("error: --base requires a value\n")
                return 2
            base_rev = args[i + 1]
            i += 2
        elif arg.startswith("--base="):
            base_rev = arg.split("=", 1)[1]
            i += 1
        elif arg == "--dir":
            if i + 1 >= len(args):
                err.write("error: --dir requires a value\n")
                return 2
            adr_dir_arg = args[i + 1]
            i += 2
        elif arg.startswith("--dir="):
            adr_dir_arg = arg.split("=", 1)[1]
            i += 1
        else:
            err.write(f"error: unrecognized argument: {arg}\n")
            return 2

    if not base_rev or base_rev.startswith("-"):
        err.write("error: valid --base REV is required\n")
        return 2

    repo_root = resolve_repo_root(cwd, env=eff_env)
    adr_dir = Path(adr_dir_arg)
    if not adr_dir.is_absolute():
        adr_dir = repo_root / adr_dir
    if not adr_dir.is_dir():
        err.write(f"error: ADR directory does not exist: {adr_dir}\n")
        return 2

    rev_check = run_cmd(
        ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", f"{base_rev}^{{commit}}"],
        env=eff_env,
    )
    if rev_check.returncode != 0:
        err.write(f"error: unknown base revision: {base_rev}\n")
        return 2

    try:
        rel_dir = adr_dir.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        err.write(f"error: {adr_dir} is outside repository {repo_root}\n")
        return 2

    findings: list[str] = []
    superseded: set[str] = set()

    for path in sorted(adr_dir.iterdir()):
        if not path.is_file():
            continue
        m = ADR_FILENAME_RE.match(path.name)
        if not m:
            continue
        src_id = m.group(1)
        fm, body = split_frontmatter(path.read_text(encoding="utf-8"))
        current = parse_supersedes(fm)
        if not current:
            continue

        rel_file = f"{rel_dir}/{path.name}" if rel_dir != "." else path.name
        show = run_cmd(
            ["git", "-C", str(repo_root), "show", f"{base_rev}:{rel_file}"],
            env=eff_env,
        )
        base_set: set[str] = set()
        if show.returncode == 0:
            base_fm, _ = split_frontmatter(show.stdout)
            base_set = set(parse_supersedes(base_fm))

        fresh = [dst for dst in current if dst not in base_set]
        if not fresh:
            continue
        refs = body_mentioned_ids(body)
        for dst in fresh:
            superseded.add(dst)
            if dst not in refs:
                findings.append(
                    f"ADR {src_id} adds supersedes: {dst} but its body never references "
                    f"[[{dst}]] or ADR {dst}. Explain why {dst} is replaced in the body, "
                    "use depends-on, or drop the supersedes edge."
                )

    for f in findings:
        out.write(f + "\n")
    ids = sorted(superseded)
    noun = "ADR" if len(ids) == 1 else "ADRs"
    ids_text = ", ".join(ids) if ids else "none"
    out.write(f"Summary: {len(ids)} {noun} superseded by new edges: {ids_text}\n")
    return 1 if findings else 0


def resolve_adr_base(repo_root: Path, env: dict[str, str], stderr: TextIO) -> str | None:
    head_res = run_cmd(
        ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", "HEAD^{commit}"],
        env=env,
    )
    if head_res.returncode != 0 or not head_res.stdout.strip():
        stderr.write("error: cannot resolve HEAD commit\n")
        return None
    head = head_res.stdout.strip()

    raw = env.get("LINT_BASE", "").strip()
    if raw and not all(c == "0" for c in raw):
        target_res = run_cmd(
            ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", f"{raw}^{{commit}}"],
            env=env,
        )
        if target_res.returncode == 0 and target_res.stdout.strip():
            target = target_res.stdout.strip()
            mb = run_cmd(["git", "-C", str(repo_root), "merge-base", target, head], env=env)
            if mb.returncode == 0 and mb.stdout.strip():
                merge_base = mb.stdout.strip()
                if merge_base == head:
                    p = run_cmd(
                        ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", "HEAD~1^{commit}"],
                        env=env,
                    )
                    if p.returncode == 0 and p.stdout.strip():
                        return p.stdout.strip()
                    return head
                return merge_base
        else:
            stderr.write(f"warn: LINT_BASE '{raw}' not found; falling back to origin/main / HEAD~1\n")

    for ref in ("origin/main", "main"):
        t_res = run_cmd(
            ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            env=env,
        )
        if t_res.returncode == 0 and t_res.stdout.strip():
            target = t_res.stdout.strip()
            mb = run_cmd(["git", "-C", str(repo_root), "merge-base", head, target], env=env)
            if mb.returncode == 0 and mb.stdout.strip():
                merge_base = mb.stdout.strip()
                if merge_base == head:
                    p = run_cmd(
                        ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", "HEAD~1^{commit}"],
                        env=env,
                    )
                    return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else head
                return merge_base
    return head


def run_adr_lint(
    repo_root: Path,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    env: dict[str, str] | None = None,
) -> int:
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    eff_env = dict(os.environ) if env is None else dict(env)

    base = resolve_adr_base(repo_root, eff_env, err)
    if base is None:
        return 1

    raw = eff_env.get("LINT_BASE", "").strip() or "<unset>"
    out.write(f"==> [adr] LINT_BASE={raw} base={base}\n")

    status_validate = "pass"
    status_gate = "pass"
    status_lint = "pass"
    overall = 0

    out.write(f"==> [adr] docdag validate --immutable-since {base}\n")
    v_res = run_cmd(["docdag", "validate", "--immutable-since", base], cwd=repo_root, env=eff_env)
    if v_res.stdout:
        out.write(v_res.stdout)
    if v_res.stderr:
        err.write(v_res.stderr)
    if v_res.not_found or v_res.returncode != 0:
        status_validate = "fail"
        overall = 1

    out.write(f"==> [adr] adr-gate --base {base}\n")
    if run_adr_gate(["--base", base, "--dir", str(repo_root / "docs" / "adr")], stdout=out, stderr=err, cwd=str(repo_root), env=eff_env) != 0:
        status_gate = "fail"
        overall = 1

    out.write("==> [adr] docdag lint --strict\n")
    l_res = run_cmd(["docdag", "lint", "--strict"], cwd=repo_root, env=eff_env)
    if l_res.stdout:
        out.write(l_res.stdout)
    if l_res.stderr:
        err.write(l_res.stderr)
    if l_res.not_found or l_res.returncode != 0:
        status_lint = "fail"
        overall = 1

    out.write(f"==> [adr] summary (base={base})\n")
    out.write(f"  {'docdag validate':<24} {status_validate}\n")
    out.write(f"  {'adr_supersede_gate':<24} {status_gate}\n")
    out.write(f"  {'docdag lint --strict':<24} {status_lint}\n")
    return overall
