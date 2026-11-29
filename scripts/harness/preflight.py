"""ADR-first preflight gate for Asatsuyu (modeled after Alt's preflight)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from .common import (
    ADR_FILE_REL_RE,
    EDIT_TOOL_NAMES,
    GitIdentity,
    cap_lines,
    extract_edit_targets,
    payload_cwd,
    payload_session_id,
    payload_tool_call,
    read_json_payload,
    resolve_git_identity,
    resolve_real_path,
    resolve_repo_root,
    run_cmd,
    sanitise_token,
)

MAX_BRIEF_ADRS = 8
MAX_TITLE_CHARS = 120
MAX_FINDING_LINES = 40
KILL_SWITCH_ENV = "ASATSUYU_ADR_PREFLIGHT"
STATE_DIR_ENV = "ASATSUYU_ADR_PREFLIGHT_STATE_DIR"
SELF_CMD = "./scripts/harness/asatsuyu-harness preflight"

TEST_PATH_SEGMENTS: frozenset[str] = frozenset(
    {
        "tests",
        "test",
        "__tests__",
        "e2e",
        "testdata",
        "fixtures",
        "snapshots",
        "examples",
    }
)

TEST_FILE_SUFFIXES: tuple[str, ...] = (
    "_test.rs",
    "_test.py",
    "_test.go",
    "_test.sh",
    ".test.ts",
    ".spec.ts",
    ".test.tsx",
    ".spec.tsx",
    ".test.js",
    ".spec.js",
    ".test.mjs",
    ".snap",
    ".snap.new",
)


@dataclass(frozen=True)
class ValidateResult:
    missing_binary: bool
    returncode: int
    output: str
    summary_line: str


@dataclass(frozen=True)
class BindingADR:
    adr_id: str
    title: str
    rel_path: str
    affected_crates: tuple[str, ...]


def is_disabled(env: dict[str, str]) -> bool:
    return env.get(KILL_SWITCH_ENV, "").strip().lower() == "disabled"


def get_state_dir(env: dict[str, str]) -> Path:
    override = env.get(STATE_DIR_ENV, "").strip()
    if override:
        return Path(override)
    xdg = env.get("XDG_STATE_HOME", "").strip()
    if xdg:
        return Path(xdg) / "asatsuyu-adr-preflight"
    home = env.get("HOME", "").strip() or str(Path.home())
    return Path(home) / ".local" / "state" / "asatsuyu-adr-preflight"


def derive_scope_from_relpath(rel_path: str, is_dir: bool = False) -> str:
    norm = Path(rel_path).as_posix().removeprefix("./")
    if not norm or norm == ".":
        return ""
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return ""
    if parts[0] == "docs":
        return "docs"
    if parts[0] == ".github":
        return "ci"
    if parts[0] == "scripts":
        return "scripts"
    if len(parts) >= 2 and parts[0] == "editors" and parts[1] == "vscode":
        return "editors-vscode"
    if len(parts) >= 3 and parts[0] == "asatsuyu" and parts[1] == "crates":
        return parts[2]
    if len(parts) == 1 and not is_dir:
        return "repo-wide"
    return "repo-wide"


def is_exempt_relpath(rel_path: str, scope: str) -> bool:
    norm = Path(rel_path).as_posix().removeprefix("./")
    if scope in ("", "docs"):
        return True
    return norm == "docdag.yaml"


def is_test_relpath(rel_path: str) -> bool:
    norm = Path(rel_path).as_posix().removeprefix("./")
    if not norm or norm == ".":
        return False
    parts = [p for p in norm.split("/") if p]
    if any(seg in TEST_PATH_SEGMENTS for seg in parts):
        return True
    base = parts[-1]
    if base == "conftest.py":
        return True
    if base.startswith("test_") and base.endswith(".py"):
        return True
    if base.startswith("test-") and base.endswith(".sh"):
        return True
    return any(base.endswith(suf) for suf in TEST_FILE_SUFFIXES)


def _is_non_empty_regular_file(path: Path) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    import stat

    return stat.S_ISREG(st.st_mode) and st.st_size > 0


def _resolve_file_in_repo(
    raw_path: str,
    base_cwd: str,
    script_common_dir: Path,
    git_cache: dict[Path, GitIdentity | None],
    env: dict[str, str],
) -> tuple[Path, str, bool] | None:
    p = Path(raw_path).expanduser()
    joined = p if p.is_absolute() else (Path(base_cwd) / p)
    joined = Path(os.path.abspath(str(joined)))
    target_is_dir = joined.is_dir()
    probe = joined if target_is_dir else joined.parent
    while not probe.is_dir():
        if probe.parent == probe:
            return None
        probe = probe.parent
    probe_real = resolve_real_path(probe)
    try:
        tail = joined.relative_to(probe)
    except ValueError:
        return None
    abs_target = Path(os.path.abspath(str(probe_real / tail)))

    if probe_real not in git_cache:
        git_cache[probe_real] = resolve_git_identity(probe_real, env=env)
    git_info = git_cache[probe_real]
    if git_info is None or git_info.common_dir != script_common_dir:
        return None
    try:
        rel = abs_target.relative_to(git_info.root).as_posix()
    except ValueError:
        return None
    if not rel or rel in (".", "..") or rel.startswith("../"):
        return None
    return git_info.root, rel, target_is_dir


def _is_git_ignored(root: Path, rel_path: str, env: dict[str, str]) -> bool:
    res = run_cmd(
        ["git", "-C", str(root), "check-ignore", "-q", "--", rel_path],
        env=env,
    )
    return res.returncode == 0


def _run_docdag_validate(root: Path, env: dict[str, str]) -> ValidateResult:
    res = run_cmd(["docdag", "validate"], cwd=root, env=env)
    if res.not_found:
        return ValidateResult(
            missing_binary=True,
            returncode=127,
            output="docdag is not on PATH",
            summary_line="docdag missing",
        )
    combined = "\n".join(
        part.strip() for part in (res.stdout, res.stderr) if part.strip()
    )
    first_line = combined.splitlines()[0] if combined else f"exit {res.returncode}"
    return ValidateResult(
        missing_binary=False,
        returncode=res.returncode,
        output=combined,
        summary_line=first_line,
    )


def _load_binding_adrs(root: Path, env: dict[str, str]) -> list[BindingADR]:
    res = run_cmd(
        ["docdag", "query", "--binding", "--format", "json"],
        cwd=root,
        env=env,
    )
    if res.not_found or res.returncode != 0:
        return []
    try:
        raw = json.loads(res.stdout)
    except json.JSONDecodeError:
        return []
    if not isinstance(raw, list):
        return []
    out: list[BindingADR] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        adr_id = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        rel_path = str(item.get("path") or "").strip()
        fields = item.get("fields")
        crates: list[str] = []
        if isinstance(fields, dict):
            raw_crates = fields.get("affected_crates")
            if isinstance(raw_crates, list):
                crates = [str(c).strip() for c in raw_crates if str(c).strip()]
            elif isinstance(raw_crates, str) and raw_crates.strip():
                crates = [raw_crates.strip()]
        if adr_id:
            out.append(
                BindingADR(
                    adr_id=adr_id,
                    title=title,
                    rel_path=rel_path,
                    affected_crates=tuple(crates),
                )
            )
    out.sort(key=lambda a: a.adr_id, reverse=True)
    return out


def _match_binding_adrs(adrs: list[BindingADR], scope: str) -> list[BindingADR]:
    matched: list[BindingADR] = []
    for adr in adrs:
        if scope in adr.affected_crates or "repo-wide" in adr.affected_crates:
            matched.append(adr)
    return matched


def _resolve_base_ref(root: Path, env: dict[str, str]) -> str:
    for ref in ("origin/main", "main", "origin/master", "master"):
        res = run_cmd(
            ["git", "-C", str(root), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            env=env,
        )
        if not res.not_found and res.returncode == 0:
            return ref
    return ""


def _parse_porcelain_line(line: str) -> tuple[str, str]:
    xy = line[:2]
    raw_path = line[3:]
    if "R" in xy or "C" in xy:
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1]
    if len(raw_path) >= 2 and raw_path[0] == '"' and raw_path[-1] == '"':
        raw_path = raw_path[1:-1]
    return xy, raw_path


def detect_active_adrs(root: Path, env: dict[str, str]) -> tuple[list[str], str]:
    """Return active ADR IDs created/updated in worktree or non-default branch."""
    res = run_cmd(
        [
            "git",
            "-C",
            str(root),
            "--no-optional-locks",
            "-c",
            "core.quotePath=false",
            "status",
            "--porcelain",
            "-uall",
            "--",
            "docs/adr",
        ],
        env=env,
    )
    if res.not_found or res.returncode != 0:
        return [], f"git status failed: {(res.stderr or res.stdout).strip()}"

    found: set[str] = set()
    deleted: set[str] = set()

    def add_if_valid(raw_path: str) -> None:
        norm = Path(raw_path.strip()).as_posix()
        if norm in deleted:
            return
        m = ADR_FILE_REL_RE.match(norm)
        if not m:
            return
        if _is_non_empty_regular_file(root / norm):
            found.add(m.group(1))

    # Source A: uncommitted worktree / staged ADRs
    for line in res.stdout.splitlines():
        if len(line) < 4:
            continue
        xy, raw_path = _parse_porcelain_line(line)
        norm = Path(raw_path).as_posix()
        if xy in (" D", "D ", "DD"):
            deleted.add(norm)
            m = ADR_FILE_REL_RE.match(norm)
            if m:
                found.discard(m.group(1))
            continue
        add_if_valid(norm)

    # Source B: commits on a non-default branch
    branch_res = run_cmd(
        ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
        env=env,
    )
    branch = branch_res.stdout.strip() if branch_res.returncode == 0 else ""
    if branch and branch not in ("main", "master"):
        base_ref = _resolve_base_ref(root, env)
        if base_ref:
            diff_res = run_cmd(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "core.quotePath=false",
                    "diff",
                    "--name-only",
                    "--diff-filter=AMCR",
                    f"{base_ref}...HEAD",
                    "--",
                    "docs/adr",
                ],
                env=env,
            )
            if diff_res.returncode == 0:
                for line in diff_res.stdout.splitlines():
                    if line.strip():
                        add_if_valid(line.strip())

    return sorted(found), ""


def _compute_active_fingerprint(
    root: Path,
    active_ids: list[str],
    validate_summary: str,
) -> str:
    h = hashlib.sha256()
    h.update(validate_summary.encode("utf-8"))
    h.update(b"\n")
    adr_dir = root / "docs" / "adr"
    for adr_id in active_ids:
        for path in sorted(adr_dir.glob(f"{adr_id}-*.md")):
            try:
                st = path.stat()
                h.update(f"{path.name}:{st.st_size}:{st.st_mtime_ns}\n".encode("utf-8"))
            except OSError:
                h.update(f"{path.name}:missing\n".encode("utf-8"))
    return h.hexdigest()


def _receipt_dir(env: dict[str, str], session_id: str, agent_id: str) -> Path:
    sess = sanitise_token(session_id, "default")
    agent = sanitise_token(agent_id or "main", "main")
    return get_state_dir(env) / sess / agent


def _clear_session_receipts(env: dict[str, str], session_id: str) -> None:
    sess_dir = get_state_dir(env) / sanitise_token(session_id, "default")
    if not sess_dir.is_dir():
        return
    for root_dir, _, files in os.walk(sess_dir):
        for name in files:
            if name.endswith(".receipt"):
                try:
                    os.remove(os.path.join(root_dir, name))
                except OSError:
                    pass


def _write_receipt(receipt_path: Path, fingerprint: str) -> None:
    try:
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt_path.write_text(fingerprint + "\n", encoding="utf-8")
    except OSError:
        pass


def _format_binding_lines(adrs: list[BindingADR]) -> list[str]:
    lines: list[str] = []
    for adr in adrs[:MAX_BRIEF_ADRS]:
        title = adr.title
        if len(title) > MAX_TITLE_CHARS:
            title = title[: MAX_TITLE_CHARS - 3] + "..."
        lines.append(f"  - [{adr.adr_id}] {title} ({adr.rel_path})")
    if len(adrs) > MAX_BRIEF_ADRS:
        lines.append(f"  ... (+{len(adrs) - MAX_BRIEF_ADRS} more; run `docdag query --binding`)")
    return lines


def _format_missing_adr_block(
    scopes: list[str],
    binding_adrs: list[BindingADR],
    prod_paths: list[str],
) -> str:
    lines = [
        "ADR PREFLIGHT BLOCKED (ADR required before code edits):",
        f"  target production file(s): {', '.join(prod_paths[:5])}",
        f"  affected scope(s): {', '.join(scopes)}",
        "",
        "Binding ADRs for affected scope(s):",
    ]
    shown_ids: set[str] = set()
    scoped_adrs: list[BindingADR] = []
    for scope in scopes:
        for adr in _match_binding_adrs(binding_adrs, scope):
            if adr.adr_id not in shown_ids:
                shown_ids.add(adr.adr_id)
                scoped_adrs.append(adr)
    if scoped_adrs:
        lines.extend(_format_binding_lines(scoped_adrs))
    else:
        lines.append("  (none matching scope; see `docdag query --binding --fields id,title,status`)")

    lines.extend(
        [
            "",
            "Do NOT blindly retry this edit. Complete these 5 steps first:",
            "  1. Review relevant binding ADRs: `docdag context <id> --depth 2 --budget 1500`",
            "     (If your change contradicts a binding ADR, STOP and ask the user first.)",
            '  2. Allocate next 4-digit ID: `docdag new "<title>" --dry-run --format json`',
            "  3. Draft `docs/adr/NNNN-<slug>.md` from `docs/adr/template.md` with `status: proposed`.",
            "  4. Validate: `docdag validate --touching docs/adr/NNNN-<slug>.md`",
            "  5. Retry the production edit (it unlocks automatically once a valid ADR exists).",
        ]
    )
    return "\n".join(lines)


def _run_hook(
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    *,
    cwd: str,
    env: dict[str, str],
    anchor_dir: Path | None,
) -> int:
    raw = stdin.read().encode("utf-8") if stdin is not None else b""
    payload: dict[str, Any] = {}
    if raw.strip():
        parsed, perr = read_json_payload(raw)
        if parsed is None:
            stderr.write(f"ADR PREFLIGHT BLOCKED: invalid hook payload ({perr}).\n")
            return 2
        payload = parsed

    event = str(payload.get("hook_event_name") or payload.get("hookEventName") or "").strip()
    session_id = payload_session_id(payload)
    agent_id = str(payload.get("agent_id") or "").strip()
    eff_cwd = payload_cwd(payload) or cwd

    repo_root = anchor_dir if anchor_dir is not None else resolve_repo_root(eff_cwd, env=env)
    script_ident = resolve_git_identity(repo_root, env=env)

    # SessionStart hook: clear receipts, check health, print 1-paragraph notice, exit 0.
    if event == "SessionStart" or (not event and "tool_name" not in payload and "toolCall" not in payload):
        _clear_session_receipts(env, session_id)
        if is_disabled(env):
            stdout.write(
                "adr_preflight_disabled: ASATSUYU_ADR_PREFLIGHT=disabled; production edits are not ADR-gated.\n"
            )
            return 0
        val = _run_docdag_validate(repo_root, env)
        if val.missing_binary:
            stdout.write(
                "adr_preflight_enabled (WARN: docdag not found on PATH; production edits will block until docdag is installed).\n"
            )
            return 0
        if val.returncode != 0:
            stdout.write(
                f"adr_preflight_enabled (WARN: docdag validate failed: {val.summary_line}; fix docs/adr/ or docdag.yaml before code edits).\n"
            )
            return 0
        stdout.write(
            f"adr_preflight_enabled ({val.summary_line}): before editing production code, check binding ADRs via `docdag context <id>` and draft `docs/adr/NNNN-<slug>.md` (`status: proposed`); docs/**, docdag.yaml, and tests/fixtures/snapshots are exempt.\n"
        )
        return 0

    # PreToolUse hook
    if is_disabled(env):
        return 0

    tool_name, tool_args, has_tool = payload_tool_call(payload)
    if not has_tool:
        stderr.write("ADR PREFLIGHT BLOCKED: hook payload missing tool_name/toolCall.\n")
        return 2
    if tool_name not in EDIT_TOOL_NAMES:
        return 0

    targets, _, terr = extract_edit_targets(tool_name, tool_args)
    if terr:
        stderr.write(f"ADR PREFLIGHT BLOCKED: cannot extract target path ({terr}).\n")
        return 2

    if script_ident is None:
        stderr.write("ADR PREFLIGHT BLOCKED: harness is not inside a git repository.\n")
        return 2

    git_cache: dict[Path, GitIdentity | None] = {}
    repo_targets: list[tuple[Path, str, bool]] = []
    for raw_path in targets:
        resolved = _resolve_file_in_repo(
            raw_path, eff_cwd, script_ident.common_dir, git_cache, env
        )
        if resolved is None:
            continue
        root, rel, is_dir = resolved
        if _is_git_ignored(root, rel, env):
            continue
        repo_targets.append((root, rel, is_dir))

    if not repo_targets:
        return 0

    # Pure docs/** / docdag.yaml edits are always allowed (needed to draft/repair ADRs).
    non_doc_targets = [
        (root, rel, is_dir)
        for root, rel, is_dir in repo_targets
        if not is_exempt_relpath(rel, derive_scope_from_relpath(rel, is_dir))
    ]
    if not non_doc_targets:
        return 0

    # Every non-doc edit (including tests) requires a healthy DocDag graph.
    work_root = non_doc_targets[0][0]
    val = _run_docdag_validate(work_root, env)
    if val.missing_binary:
        stderr.write(
            "ADR PREFLIGHT BLOCKED (docdag not on PATH):\n"
            "  FIX: install docdag (`go install github.com/Kaikei-e/DocDag/cmd/docdag@v0.8.0`) and ensure it is on PATH.\n"
        )
        return 2
    if val.returncode != 0:
        stderr.write(
            "ADR PREFLIGHT BLOCKED (docdag validate failed — docs/** and docdag.yaml remain editable for repair):\n"
            f"{cap_lines(val.output, MAX_FINDING_LINES)}\n"
        )
        return 2

    # Separate test/fixture/snapshot edits from production code edits.
    prod_targets = [
        (root, rel, is_dir)
        for root, rel, is_dir in non_doc_targets
        if not is_test_relpath(rel)
    ]
    if not prod_targets:
        return 0

    # Production edits require an active ADR in worktree or non-default branch.
    active_ids, aerr = detect_active_adrs(work_root, env)
    if aerr:
        stderr.write(f"ADR PREFLIGHT BLOCKED (internal error): {aerr}\n")
        return 2

    scopes = sorted(
        {derive_scope_from_relpath(rel, is_dir) for _, rel, is_dir in prod_targets}
    )
    if not active_ids:
        binding_adrs = _load_binding_adrs(work_root, env)
        prod_rels = [rel for _, rel, _ in prod_targets]
        stderr.write(_format_missing_adr_block(scopes, binding_adrs, prod_rels) + "\n")
        return 2

    # Valid active ADR + clean graph: record receipt and allow immediately.
    fp = _compute_active_fingerprint(work_root, active_ids, val.summary_line)
    receipt = _receipt_dir(env, session_id, agent_id) / "preflight.receipt"
    _write_receipt(receipt, fp)
    return 0


def run(
    args: list[str],
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    anchor_dir: Path | None = None,
) -> int:
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    err_stream = sys.stderr if stderr is None else stderr
    eff_env = dict(os.environ) if env is None else dict(env)
    eff_cwd = cwd if cwd is not None else os.getcwd()

    if any(a in ("-h", "--help") for a in args):
        out_stream.write(
            f"usage: {SELF_CMD} [--hook | --changed | --crate <name> | <path>...]\n"
        )
        return 0

    if "--hook" in args:
        return _run_hook(
            in_stream,
            out_stream,
            err_stream,
            cwd=eff_cwd,
            env=eff_env,
            anchor_dir=anchor_dir,
        )

    repo_root = anchor_dir if anchor_dir is not None else resolve_repo_root(eff_cwd, env=eff_env)

    # `--crate <name>` lookup mode
    if "--crate" in args:
        idx = args.index("--crate")
        if idx + 1 >= len(args):
            err_stream.write("error: --crate requires a crate/scope name\n")
            return 2
        target_crate = args[idx + 1].strip()
        val = _run_docdag_validate(repo_root, eff_env)
        if val.missing_binary or val.returncode != 0:
            err_stream.write(f"error: docdag validate failed: {val.output}\n")
            return 1
        binding_adrs = _load_binding_adrs(repo_root, eff_env)
        for adr in _match_binding_adrs(binding_adrs, target_crate):
            out_stream.write(f"{adr.adr_id}\t{adr.title}\t{adr.rel_path}\n")
        return 0

    # Manual / CLI brief mode (`--changed` or `<path>...`)
    val = _run_docdag_validate(repo_root, eff_env)
    if val.missing_binary or val.returncode != 0:
        err_stream.write(f"error: docdag validate failed:\n{val.output}\n")
        return 1

    raw_paths: list[str] = []
    if "--changed" in args:
        res = run_cmd(
            ["git", "-C", str(repo_root), "status", "--porcelain", "-uall"],
            env=eff_env,
        )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if len(line) >= 4:
                    _, p = _parse_porcelain_line(line)
                    raw_paths.append(p)
    else:
        raw_paths = [a for a in args if not a.startswith("-")]

    if not raw_paths:
        err_stream.write(
            f"usage: {SELF_CMD} [--hook | --changed | --crate <name> | <path>...]\n"
        )
        return 2

    scopes = sorted(
        {
            derive_scope_from_relpath(p, (repo_root / p).is_dir())
            for p in raw_paths
            if not is_exempt_relpath(p, derive_scope_from_relpath(p))
        }
    )
    active_ids, _ = detect_active_adrs(repo_root, eff_env)
    binding_adrs = _load_binding_adrs(repo_root, eff_env)

    out_stream.write(f"docdag: {val.summary_line}\n")
    out_stream.write(f"active ADRs: {', '.join(active_ids) if active_ids else '(none)'}\n")
    out_stream.write(f"scopes: {', '.join(scopes) if scopes else '(exempt)'}\n")
    for scope in scopes:
        matched = _match_binding_adrs(binding_adrs, scope)
        out_stream.write(f"\n[{scope}] binding ADRs ({len(matched)}):\n")
        if matched:
            for line in _format_binding_lines(matched):
                out_stream.write(line + "\n")
        else:
            out_stream.write("  (none)\n")
    return 0
