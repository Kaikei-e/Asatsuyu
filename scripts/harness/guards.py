"""PreToolUse guards: protected paths, unsafe exec/push commands, and ADR shell reads."""

from __future__ import annotations

import os
import posixpath
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from .common import (
    EDIT_TOOL_NAMES,
    SHELL_TOOL_NAMES,
    extract_command,
    extract_edit_targets,
    payload_cwd,
    payload_session_id,
    payload_tool_call,
    read_json_payload,
    resolve_non_strict,
    sanitise_token,
)
from .preflight import KILL_SWITCH_ENV, get_state_dir

BLOCKED_RC = 2
MAX_RECURSION = 32

ENV_ALLOWED_SUFFIXES: tuple[str, ...] = (".example", ".template", ".sample")
KEY_SUFFIXES: tuple[str, ...] = (".key", ".pem")
PROTECTED_DIRS: frozenset[str] = frozenset({".git", "secrets"})

PUSH_BLOCK_MESSAGE = (
    "BLOCKED: git/gh push-class commands are forbidden by user policy. "
    "Ask the user to run push manually."
)

# ── Shell Tokenizer ──────────────────────────────────────────────────────────

CONTROL_KEYWORDS: frozenset[str] = frozenset(
    {"if", "then", "elif", "else", "do", "while", "until", "!", "{"}
)
SIMPLE_WRAPPERS: frozenset[str] = frozenset({"time", "command", "exec", "builtin"})
SHELL_NAMES: frozenset[str] = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
SHELL_VALUE_FLAGS: frozenset[str] = frozenset({"--rcfile", "--init-file", "-o", "+o"})
FALSE_BOOLS: frozenset[str] = frozenset({"false", "0", "no", "off"})
CARGO_VALUE_FLAGS: frozenset[str] = frozenset(
    {"-C", "--manifest-path", "--target-dir", "--config", "--color", "-Z"}
)
GIT_VALUE_FLAGS: frozenset[str] = frozenset(
    {
        "-C",
        "-c",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--super-prefix",
        "--config-env",
        "--exec-path",
    }
)
WRAPPER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "env": frozenset({"-u", "--unset", "-C", "--chdir"}),
    "sudo": frozenset(
        {"-u", "-g", "-C", "-h", "-p", "-r", "-t", "-T", "-U", "--user", "--group"}
    ),
    "timeout": frozenset({"-k", "--kill-after", "-s", "--signal"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "xargs": frozenset(
        {
            "-a",
            "-d",
            "-E",
            "-I",
            "-L",
            "-n",
            "-P",
            "-s",
            "--arg-file",
            "--delimiter",
            "--eof",
            "--replace",
            "--max-lines",
            "--max-args",
            "--max-procs",
            "--max-chars",
        }
    ),
    "uv": frozenset(
        {
            "-p",
            "-w",
            "--project",
            "--directory",
            "--python",
            "--with",
            "--from",
            "--group",
            "--extra",
            "--package",
        }
    ),
    "pnpm": frozenset(
        {"-C", "--dir", "-F", "--filter", "--prefix", "-p", "--package"}
    ),
    "npx": frozenset({"-p", "--package"}),
}

E1_FLAG_RULES: dict[str, tuple[str, str]] = {
    "clippy-driver": ("--fix", "clippy-driver --fix"),
    "ruff": ("--unsafe-fixes", "ruff --unsafe-fixes"),
    "biome": ("--unsafe", "biome --unsafe"),
    "golangci-lint": ("--fix", "golangci-lint --fix"),
}

ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*")
REDIR_STANDALONE_RE = re.compile(r"^(?:\d+|&)?(?:>>|>\||>&|>|<<-|<<|<<<|<&)$")
REDIR_ATTACHED_RE = re.compile(r"^(?:\d+|&)?(?:>>|>\||>&|>|<<-|<<|<<<|<&).+$")

ADR_NUMBERED_FILE_RE = re.compile(r"(?:^|/)docs/adr/(\d{4})-[^/]+\.md$")
ADR_DIR_RE = re.compile(r"(?:^|/)docs/adr/?$")
ADR_DIRECT_CHILD_RE = re.compile(r"(?:^|/)docs/adr/([^/]+)$")

WATCHED_ADR_READERS: frozenset[str] = frozenset(
    {"grep", "egrep", "fgrep", "rg", "sed", "awk", "gawk", "mawk", "nawk", "cat", "head", "tail", "less"}
)

GREP_VALUE_FLAGS: frozenset[str] = frozenset(
    {"-m", "--max-count", "-A", "--after-context", "-B", "--before-context", "-C", "--context", "-D", "-d", "--exclude", "--exclude-dir", "--include"}
)
RG_VALUE_FLAGS: frozenset[str] = frozenset(
    {"-A", "--after-context", "-B", "--before-context", "-C", "--context", "-m", "--max-count", "-g", "--glob", "--iglob", "-t", "--type", "-T", "--type-not", "-d", "--max-depth", "-j", "--threads"}
)
HEAD_TAIL_VALUE_FLAGS: frozenset[str] = frozenset({"-n", "--lines", "-c", "--bytes"})


@dataclass(frozen=True)
class Token:
    text: str
    quoted: bool = False


@dataclass
class Segment:
    tokens: list[Token]
    preceded_by_pipe: bool = False
    substitutions: list[str] | None = None


def _base_name(raw: str) -> str:
    return posixpath.basename(raw.replace("\\", "/"))


def _scan_dollar_paren(cmd: str, start: int) -> tuple[str, int]:
    depth = 1
    i = start
    n = len(cmd)
    quote = ""
    while i < n and depth > 0:
        ch = cmd[i]
        if quote == "'":
            if ch == "'":
                quote = ""
            i += 1
            continue
        if quote == '"':
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                quote = ""
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "$" and i + 1 < n and cmd[i + 1] == "(":
            depth += 1
            i += 2
            continue
        if ch == ")":
            depth -= 1
            if depth == 0:
                return cmd[start:i], i + 1
        i += 1
    return cmd[start:i], i


def _scan_backtick(cmd: str, start: int) -> tuple[str, int]:
    i = start
    n = len(cmd)
    out: list[str] = []
    while i < n:
        ch = cmd[i]
        if ch == "\\" and i + 1 < n:
            out.append(cmd[i + 1])
            i += 2
            continue
        if ch == "`":
            return "".join(out), i + 1
        out.append(ch)
        i += 1
    return "".join(out), i


def split_shell_segments(command: str) -> list[Segment]:
    segs: list[Segment] = []
    cur_tokens: list[Token] = []
    cur_subs: list[str] = []
    buf: list[str] = []
    has_token = False
    was_quoted = False
    next_pipe = False
    quote = ""

    def flush_token() -> None:
        nonlocal has_token, was_quoted
        if has_token or buf:
            cur_tokens.append(Token("".join(buf), quoted=was_quoted))
            buf.clear()
            has_token = False
            was_quoted = False

    def flush_seg(upcoming_pipe: bool) -> None:
        nonlocal next_pipe
        flush_token()
        if cur_tokens or cur_subs:
            segs.append(
                Segment(
                    tokens=list(cur_tokens),
                    preceded_by_pipe=next_pipe,
                    substitutions=list(cur_subs),
                )
            )
            cur_tokens.clear()
            cur_subs.clear()
        next_pipe = upcoming_pipe

    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if quote == "'":
            if ch == "'":
                quote = ""
            else:
                buf.append(ch)
            i += 1
            continue
        if quote == '"':
            if ch == "\\" and i + 1 < n:
                nxt = command[i + 1]
                buf.append(nxt if nxt in ('"', "\\", "$", "`", "\n") else "\\" + nxt)
                i += 2
                continue
            if ch == "$" and i + 1 < n and command[i + 1] == "(":
                inner, nxt_i = _scan_dollar_paren(command, i + 2)
                cur_subs.append(inner)
                buf.append(command[i:nxt_i])
                i = nxt_i
                continue
            if ch == "`":
                inner, nxt_i = _scan_backtick(command, i + 1)
                cur_subs.append(inner)
                buf.append(command[i:nxt_i])
                i = nxt_i
                continue
            if ch == '"':
                quote = ""
            else:
                buf.append(ch)
            i += 1
            continue

        # Normal state
        if ch in (" ", "\t", "\r"):
            flush_token()
            i += 1
            continue
        if ch == "#" and not has_token and not buf:
            while i < n and command[i] != "\n":
                i += 1
            continue
        if ch == "\\" and i + 1 < n:
            has_token = True
            if command[i + 1] != "\n":
                buf.append(command[i + 1])
            i += 2
            continue
        if ch == "$" and i + 1 < n and command[i + 1] == "'":
            has_token = True
            was_quoted = True
            i += 2
            while i < n and command[i] != "'":
                if command[i] == "\\" and i + 1 < n:
                    buf.append(command[i + 1])
                    i += 2
                else:
                    buf.append(command[i])
                    i += 1
            if i < n:
                i += 1
            continue
        if ch == "'":
            has_token = True
            was_quoted = True
            quote = "'"
            i += 1
            continue
        if ch == '"':
            has_token = True
            was_quoted = True
            quote = '"'
            i += 1
            continue
        if ch == "$" and i + 1 < n and command[i + 1] == "(":
            inner, nxt_i = _scan_dollar_paren(command, i + 2)
            cur_subs.append(inner)
            has_token = True
            buf.append(command[i:nxt_i])
            i = nxt_i
            continue
        if ch == "`":
            inner, nxt_i = _scan_backtick(command, i + 1)
            cur_subs.append(inner)
            has_token = True
            buf.append(command[i:nxt_i])
            i = nxt_i
            continue
        if ch in ("\n", ";", "(", ")", "&", "|"):
            upcoming_pipe = False
            step = 1
            if ch == "|":
                if i + 1 < n and command[i + 1] == "|":
                    step = 2
                elif i + 1 < n and command[i + 1] == "&":
                    step = 2
                    upcoming_pipe = True
                else:
                    upcoming_pipe = True
            elif ch == "&" and i + 1 < n and command[i + 1] == "&":
                step = 2
            flush_seg(upcoming_pipe)
            i += step
            continue
        has_token = True
        buf.append(ch)
        i += 1

    flush_seg(False)
    return segs


def has_background_ampersand(command: str) -> bool:
    quote = ""
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if quote:
            if quote == '"' and ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "&":
            prev = command[i - 1] if i > 0 else ""
            nxt = command[i + 1] if i + 1 < n else ""
            if prev in ("&", ">", "<", "|") or nxt in ("&", ">"):
                i += 2 if nxt == "&" else 1
                continue
            return True
        i += 1
    return False


def _skip_wrapper_flags(
    tokens: list[Token],
    start: int,
    value_flags: frozenset[str],
    skip_one: bool = False,
) -> int:
    idx = start
    n = len(tokens)
    while idx < n:
        text = tokens[idx].text
        if text == "--":
            idx += 1
            break
        if text in value_flags:
            idx += 2
            continue
        if text.startswith("-"):
            idx += 1
            continue
        break
    if skip_one and idx < n:
        idx += 1
    return idx


def _unwrap_command_prefix(
    tokens: list[Token],
) -> tuple[list[Token], bool, list[str]]:
    extra: list[str] = []
    saw_nohup = False
    idx = 0
    n = len(tokens)
    while idx < n:
        tok = tokens[idx]
        if ENV_ASSIGN_RE.match(tok.text):
            idx += 1
            continue
        base = _base_name(tok.text)
        if not tok.quoted and base in CONTROL_KEYWORDS:
            idx += 1
            continue
        if base == "nohup":
            saw_nohup = True
            idx += 1
            continue
        if base == "env":
            j = idx + 1
            while j < n:
                t = tokens[j].text
                if t == "--":
                    j += 1
                    break
                if t in ("-S", "--split-string"):
                    if j + 1 < n:
                        extra.append(tokens[j + 1].text)
                        j += 2
                        continue
                    j = n
                    break
                if t.startswith("--split-string="):
                    extra.append(t.split("=", 1)[1])
                    j += 1
                    continue
                if t in WRAPPER_VALUE_FLAGS["env"]:
                    j += 2
                    continue
                if t.startswith("-"):
                    j += 1
                    continue
                break
            idx = j
            continue
        if base in SIMPLE_WRAPPERS:
            idx = _skip_wrapper_flags(tokens, idx + 1, frozenset())
            continue
        if base in ("sudo", "nice", "xargs", "npx", "timeout"):
            idx = _skip_wrapper_flags(
                tokens,
                idx + 1,
                WRAPPER_VALUE_FLAGS.get(base, frozenset()),
                skip_one=(base == "timeout"),
            )
            continue
        if base == "uv":
            j = _skip_wrapper_flags(tokens, idx + 1, WRAPPER_VALUE_FLAGS["uv"])
            if j < n and tokens[j].text == "run":
                idx = _skip_wrapper_flags(tokens, j + 1, WRAPPER_VALUE_FLAGS["uv"])
                continue
        if base == "uvx":
            idx = _skip_wrapper_flags(tokens, idx + 1, WRAPPER_VALUE_FLAGS["uv"])
            continue
        if base in ("python", "python3"):
            j = idx + 1
            matched_m = False
            while j < n:
                t = tokens[j].text
                if t == "-m" and j + 1 < n:
                    idx = j + 1
                    matched_m = True
                    break
                if t.startswith("-"):
                    j += 1
                    continue
                break
            if matched_m:
                continue
        break
    return tokens[min(idx, n) :], saw_nohup, extra


def _extract_nested_scripts(remaining: list[Token]) -> list[str]:
    if not remaining:
        return []
    base = _base_name(remaining[0].text)
    if base == "eval":
        args = [t.text for t in remaining[1:]]
        if args and args[0] == "--":
            args = args[1:]
        joined = " ".join(args).strip()
        return [joined] if joined else []
    if base in SHELL_NAMES:
        i = 1
        n = len(remaining)
        while i < n:
            t = remaining[i].text
            if t == "--":
                return []
            if t in SHELL_VALUE_FLAGS:
                i += 2
                continue
            if t.startswith("--"):
                i += 1
                continue
            if len(t) >= 2 and t[0] in ("-", "+"):
                flags = t[1:]
                has_c = t[0] == "-" and "c" in flags
                has_o = "o" in flags
                if has_c:
                    arg_idx = i + 2 if has_o else i + 1
                    return [remaining[arg_idx].text] if arg_idx < n else []
                i += 2 if has_o else 1
                continue
            return []
    return []


# ── Protected Path Guard ─────────────────────────────────────────────────────


def is_protected_env_name(name: str) -> bool:
    is_env = name == ".env" or name.startswith(".env.") or name.endswith(".env")
    if not is_env:
        return False
    return not any(name.endswith(suf) for suf in ENV_ALLOWED_SUFFIXES)


def _check_static_protected(raw_path: str, norm_path: Path) -> str:
    name = norm_path.name
    if is_protected_env_name(name):
        return (
            f"Blocked edit to {raw_path}: environment files matching .env are protected "
            "unless they end in .example, .template, or .sample."
        )
    for suf in KEY_SUFFIXES:
        if name.endswith(suf):
            return (
                f"Blocked edit to {raw_path}: private key/certificate files (*.key, *.pem) "
                "must not be modified directly by agents."
            )
    parent_parts = norm_path.parent.parts
    for seg in parent_parts:
        if seg in PROTECTED_DIRS:
            if seg == ".git":
                return (
                    f"Blocked edit to {raw_path}: files inside '.git' are protected. "
                    "Use standard git CLI commands instead."
                )
            return (
                f"Blocked edit to {raw_path}: files inside '{seg}' are protected. "
                "Ask the user before modifying secret material."
            )
    # Protect vendored upstream typeshed stubs under asatsuyu/vendor/typeshed/
    posix_str = norm_path.as_posix()
    if "/asatsuyu/vendor/typeshed/" in posix_str or posix_str.startswith(
        "asatsuyu/vendor/typeshed/"
    ):
        return (
            f"Blocked edit to {raw_path}: vendored upstream typeshed stubs under "
            "asatsuyu/vendor/typeshed/ must not be hand-edited."
        )
    return ""


def check_protected_path(raw_path: str, cwd: str = "") -> str:
    candidates: list[Path] = []
    seen: set[str] = set()

    def add(p: Path) -> None:
        key = str(p)
        if key not in seen:
            seen.add(key)
            candidates.append(p)

    raw_p = Path(raw_path).expanduser()
    add(raw_p)
    base = cwd.strip() or os.getcwd()
    joined = raw_p if raw_p.is_absolute() else Path(os.path.abspath(str(Path(base) / raw_p)))
    add(joined)
    add(resolve_non_strict(joined))

    for cand in candidates:
        msg = _check_static_protected(raw_path, cand)
        if msg:
            return msg
    return ""


def run_guard_protected(
    stdin: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    in_stream = sys.stdin if stdin is None else stdin
    err_stream = sys.stderr if stderr is None else stderr
    raw = in_stream.read().encode("utf-8") if in_stream is not None else b""
    payload, perr = read_json_payload(raw)
    if payload is None:
        err_stream.write(f"BLOCKED: guard-protected could not read hook payload ({perr}).\n")
        return BLOCKED_RC
    tool_name, tool_args, ok = payload_tool_call(payload)
    if not ok:
        err_stream.write("BLOCKED: guard-protected missing tool_name/toolCall.\n")
        return BLOCKED_RC
    if tool_name not in EDIT_TOOL_NAMES:
        return 0
    paths, _, terr = extract_edit_targets(tool_name, tool_args)
    if terr:
        err_stream.write(f"BLOCKED: guard-protected cannot resolve target ({terr}).\n")
        return BLOCKED_RC
    cwd = payload_cwd(payload)
    violations = [msg for p in paths if (msg := check_protected_path(p, cwd))]
    if violations:
        err_stream.write("\n".join(violations) + "\n")
        return BLOCKED_RC
    return 0


# ── Exec & Push Guard ────────────────────────────────────────────────────────


def _first_positional(args: list[str], start: int = 0) -> tuple[str, int]:
    i = start
    while i < len(args):
        tok = args[i]
        if tok == "--":
            return (args[i + 1], i + 2) if i + 1 < len(args) else ("", len(args))
        if tok.startswith("-"):
            i += 1
            continue
        return tok, i + 1
    return "", len(args)


def _check_git_push(args: list[str]) -> str:
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            i += 1
            break
        if tok in GIT_VALUE_FLAGS:
            i += 2
            continue
        if (tok.startswith("-C") and len(tok) > 2) or (
            tok.startswith("-c") and len(tok) > 2
        ):
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        break
    if i >= len(args):
        return ""
    sub = args[i]
    rest = args[i + 1 :]
    if sub == "push":
        return "git push"
    if sub == "remote":
        action, _ = _first_positional(rest)
        if action in ("add", "set-url", "update"):
            return f"git remote {action}"
    if sub == "fetch":
        for a in rest:
            if a in ("push", "--push"):
                return "git fetch ... push"
    return ""


def _check_gh_push(args: list[str]) -> str:
    group, nxt = _first_positional(args)
    if not group:
        return ""
    action, _ = _first_positional(args, nxt)
    if group == "pr" and action in ("create", "merge"):
        return f"gh pr {action}"
    if group == "release" and action in ("create", "upload"):
        return f"gh release {action}"
    if group == "repo" and action == "sync":
        return "gh repo sync"
    if group == "workflow" and action == "run":
        return "gh workflow run"
    if group == "run" and action in ("rerun", "cancel"):
        return f"gh run {action}"
    return ""


def _check_push_cmd(cmd: list[str]) -> str:
    if not cmd:
        return ""
    base = _base_name(cmd[0])
    if base == "git":
        return _check_git_push(cmd[1:])
    if base == "gh":
        return _check_gh_push(cmd[1:])
    return ""


def check_push_command(command: str, depth: int = 0) -> tuple[str, str]:
    if depth > MAX_RECURSION:
        return "", "command nesting exceeded maximum recursion depth"
    if not command.strip():
        return "", ""
    for seg in split_shell_segments(command):
        for sub in seg.substitutions or []:
            hit, err = check_push_command(sub, depth + 1)
            if err or hit:
                return hit, err
        hit, err = _check_push_tokens(seg.tokens, depth)
        if err or hit:
            return hit, err
    return "", ""


def _check_push_tokens(tokens: list[Token], depth: int) -> tuple[str, str]:
    remaining, _, extra = _unwrap_command_prefix(tokens)
    for script in extra:
        hit, err = check_push_command(script, depth + 1)
        if err or hit:
            return hit, err
    if not remaining:
        return "", ""
    hit = _check_push_cmd([t.text for t in remaining])
    if hit:
        return hit, ""
    for nested in _extract_nested_scripts(remaining):
        hit, err = check_push_command(nested, depth + 1)
        if err or hit:
            return hit, err
    return "", ""


def check_push_argv(argv: list[str]) -> tuple[str, str]:
    return _check_push_tokens([Token(a) for a in argv], 0)


def _is_enabled_flag(arg: str, flag_name: str) -> bool:
    if arg == flag_name:
        return True
    prefix = flag_name + "="
    if arg.startswith(prefix):
        return arg[len(prefix) :].strip().lower() not in FALSE_BOOLS
    return False


def _check_cargo_e1(args: list[str]) -> str:
    i = 0
    sub = ""
    while i < len(args):
        tok = args[i]
        if tok.startswith("+") and not sub:
            i += 1
            continue
        if tok in CARGO_VALUE_FLAGS and not sub:
            i += 2
            continue
        if tok.startswith("-") and not sub:
            i += 1
            continue
        sub = tok
        i += 1
        break
    if sub == "fix":
        return "cargo fix"
    if sub == "clippy":
        for a in args[i:]:
            if _is_enabled_flag(a, "--fix"):
                return "cargo clippy --fix"
    return ""


def _check_e1_cmd(cmd: list[str]) -> str:
    if not cmd:
        return ""
    base = _base_name(cmd[0])
    if "@" in base and not base.startswith("@"):
        base = base.split("@", 1)[0]
    if base == "cargo":
        return _check_cargo_e1(cmd[1:])
    spec = E1_FLAG_RULES.get(base)
    if spec is None:
        return ""
    flag_name, label = spec
    for a in cmd[1:]:
        if _is_enabled_flag(a, flag_name):
            return label
    return ""


def check_exec_command(
    command: str,
    *,
    enforce_foreground: bool = False,
    depth: int = 0,
) -> tuple[str, str]:
    """Returns (block_message, analysis_error)."""
    if depth > MAX_RECURSION:
        return "", "command nesting exceeded maximum recursion depth"
    if not command.strip():
        return "", ""

    push_hit, push_err = check_push_command(command, depth)
    if push_err:
        return "", push_err
    if push_hit:
        return PUSH_BLOCK_MESSAGE, ""

    if enforce_foreground and has_background_ampersand(command):
        return (
            "BLOCKED [EXEC-01]: foreground synchronous execution is required "
            "(background `&` is forbidden for worker subagents).",
            "",
        )

    for seg in split_shell_segments(command):
        for sub in seg.substitutions or []:
            msg, err = check_exec_command(
                sub, enforce_foreground=enforce_foreground, depth=depth + 1
            )
            if err or msg:
                return msg, err
        msg, err = _check_exec_tokens(seg.tokens, enforce_foreground, depth)
        if err or msg:
            return msg, err
    return "", ""


def _check_exec_tokens(
    tokens: list[Token],
    enforce_foreground: bool,
    depth: int,
) -> tuple[str, str]:
    remaining, saw_nohup, extra = _unwrap_command_prefix(tokens)
    for script in extra:
        msg, err = check_exec_command(
            script, enforce_foreground=enforce_foreground, depth=depth + 1
        )
        if err or msg:
            return msg, err
    if remaining:
        e1 = _check_e1_cmd([t.text for t in remaining])
        if e1:
            return (
                f"BLOCKED [EXEC-01]: bulk autofix ({e1}) is forbidden. "
                "Edit affected lines manually and verify with `./scripts/lint/run.sh <target>`.",
                "",
            )
        for nested in _extract_nested_scripts(remaining):
            msg, err = check_exec_command(
                nested, enforce_foreground=enforce_foreground, depth=depth + 1
            )
            if err or msg:
                return msg, err
    if enforce_foreground and saw_nohup:
        return (
            "BLOCKED [EXEC-01]: foreground synchronous execution is required "
            "(nohup is forbidden for worker subagents).",
            "",
        )
    return "", ""


def check_exec_argv(argv: list[str], *, enforce_foreground: bool = False) -> tuple[str, str]:
    push_hit, push_err = check_push_argv(argv)
    if push_err:
        return "", push_err
    if push_hit:
        return PUSH_BLOCK_MESSAGE, ""
    return _check_exec_tokens([Token(a) for a in argv], enforce_foreground, 0)


def run_guard_exec(
    stdin: TextIO | None = None,
    stderr: TextIO | None = None,
    env: dict[str, str] | None = None,
) -> int:
    in_stream = sys.stdin if stdin is None else stdin
    err_stream = sys.stderr if stderr is None else stderr
    eff_env = dict(os.environ) if env is None else dict(env)
    raw = in_stream.read().encode("utf-8") if in_stream is not None else b""
    payload, perr = read_json_payload(raw)
    if payload is None:
        err_stream.write(f"BLOCKED [EXEC-01]: could not parse hook payload ({perr}).\n")
        return BLOCKED_RC
    tool_name, tool_args, ok = payload_tool_call(payload)
    if not ok:
        err_stream.write("BLOCKED [EXEC-01]: missing tool_name/toolCall.\n")
        return BLOCKED_RC
    if tool_name not in SHELL_TOOL_NAMES:
        return 0
    cmd_str, cmd_list, cmd_ok = extract_command(tool_args)
    if not cmd_ok:
        err_stream.write(f"BLOCKED [EXEC-01]: missing or invalid command for {tool_name}.\n")
        return BLOCKED_RC

    is_worker = bool(
        str(payload.get("agent_id") or "").strip()
        or str(payload.get("subagent_type") or "").strip()
        or eff_env.get("ASATSUYU_HARNESS_ROLE", "").strip().lower() == "worker"
    )
    if cmd_list is not None:
        msg, err = check_exec_argv(cmd_list, enforce_foreground=is_worker)
    else:
        msg, err = check_exec_command(cmd_str or "", enforce_foreground=is_worker)
    if err:
        err_stream.write(f"BLOCKED [EXEC-01]: command analysis failed ({err}).\n")
        return BLOCKED_RC
    if not msg and is_worker and isinstance(tool_args, dict) and tool_args.get("IsDaemon") is True:
        msg = "BLOCKED [EXEC-01]: IsDaemon=true is forbidden for worker subagents."
    if msg:
        err_stream.write(msg + "\n")
        return BLOCKED_RC
    return 0


# ── ADR Direct-Read Guard (one-time per session) ─────────────────────────────


def _extract_input_redirs(tokens: list[Token]) -> tuple[list[Token], list[str]]:
    clean: list[Token] = []
    inputs: list[str] = []
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok.quoted:
            clean.append(tok)
            i += 1
            continue
        t = tok.text
        if t in ("<", "0<", "<>"):
            if i + 1 < n:
                inputs.append(tokens[i + 1].text)
                i += 2
                continue
        elif t.startswith("0<") and not t.startswith(("0<<", "0<&")) and len(t) > 2:
            inputs.append(t[2:])
            i += 1
            continue
        elif t.startswith("<>") and len(t) > 2:
            inputs.append(t[2:])
            i += 1
            continue
        elif t.startswith("<") and not t.startswith(("<<", "<&", "<(")) and len(t) > 1:
            inputs.append(t[1:])
            i += 1
            continue
        elif REDIR_STANDALONE_RE.match(t):
            i += 2
            continue
        elif REDIR_ATTACHED_RE.match(t):
            i += 1
            continue
        clean.append(tok)
        i += 1
    return clean, inputs


def _classify_adr_target(raw_target: str, virtual_cwd: str) -> tuple[bool, str]:
    target = raw_target.strip().replace("\\", "/")
    if not target or target == "-":
        return False, ""
    if not target.startswith("/") and virtual_cwd:
        joined = posixpath.normpath(virtual_cwd + "/" + target)
    else:
        joined = posixpath.normpath(target)

    for candidate in (target, joined):
        m = ADR_NUMBERED_FILE_RE.search(candidate)
        if m:
            return True, m.group(1)
        if ADR_DIR_RE.search(candidate):
            return True, ""
        cm = ADR_DIRECT_CHILD_RE.search(candidate)
        if cm:
            child = cm.group(1)
            if "*" in child or "?" in child or "[" in child:
                return True, ""
            if child.lower() not in ("template.md", "readme.md"):
                return True, ""
    return False, ""


def _extract_reader_targets(
    cmd_base: str,
    args: list[str],
    input_redirs: list[str],
    preceded_by_pipe: bool,
) -> list[str]:
    targets: list[str] = []
    if cmd_base in ("grep", "egrep", "fgrep", "rg"):
        is_rg = cmd_base == "rg"
        val_flags = RG_VALUE_FLAGS if is_rg else GREP_VALUE_FLAGS
        has_pattern = False
        positionals: list[str] = []
        i = 0
        while i < len(args):
            tok = args[i]
            if tok == "--":
                positionals.extend(args[i + 1 :])
                break
            if tok in ("-e", "--regexp", "-f", "--file"):
                has_pattern = True
                i += 2
                continue
            if tok.startswith(("--regexp=", "--file=")):
                has_pattern = True
                i += 1
                continue
            if tok in val_flags:
                i += 2
                continue
            if tok.startswith("-"):
                i += 1
                continue
            positionals.append(tok)
            i += 1
        file_args = positionals if has_pattern else positionals[1:]
        if not file_args and is_rg and not preceded_by_pipe and not input_redirs:
            file_args = ["."]
        targets.extend(file_args)
    elif cmd_base in ("sed", "awk", "gawk", "mawk", "nawk"):
        has_script = False
        positionals = []
        i = 0
        while i < len(args):
            tok = args[i]
            if tok == "--":
                positionals.extend(args[i + 1 :])
                break
            if tok in ("-e", "-f", "--expression", "--file", "--source"):
                has_script = True
                i += 2
                continue
            if tok in ("-F", "-v"):
                i += 2
                continue
            if tok.startswith("-"):
                i += 1
                continue
            positionals.append(tok)
            i += 1
        targets.extend(positionals if has_script else positionals[1:])
    elif cmd_base in ("cat", "head", "tail", "less"):
        i = 0
        while i < len(args):
            tok = args[i]
            if tok == "--":
                targets.extend(args[i + 1 :])
                break
            if cmd_base in ("head", "tail") and tok in HEAD_TAIL_VALUE_FLAGS:
                i += 2
                continue
            if tok.startswith("-"):
                i += 1
                continue
            targets.append(tok)
            i += 1
    targets.extend(input_redirs)
    return targets


def detect_adr_read_command(
    command: str,
    initial_cwd: str = "",
    depth: int = 0,
) -> tuple[bool, list[str], str]:
    if depth > MAX_RECURSION:
        return False, [], "command nesting exceeded maximum recursion depth"
    if not command.strip():
        return False, [], ""

    virtual_cwd = posixpath.normpath(initial_cwd.replace("\\", "/")) if initial_cwd.strip() else ""
    matched = False
    ids: set[str] = set()

    for seg in split_shell_segments(command):
        for sub in seg.substitutions or []:
            sub_m, sub_ids, err = detect_adr_read_command(sub, virtual_cwd, depth + 1)
            if err:
                return False, [], err
            if sub_m:
                matched = True
                ids.update(sub_ids)
        clean, redirs = _extract_input_redirs(seg.tokens)
        remaining, _, extra = _unwrap_command_prefix(clean)
        for script in extra:
            sub_m, sub_ids, err = detect_adr_read_command(script, virtual_cwd, depth + 1)
            if err:
                return False, [], err
            if sub_m:
                matched = True
                ids.update(sub_ids)
        if not remaining:
            continue
        cmd_base = _base_name(remaining[0].text)
        args = [t.text for t in remaining[1:]]
        if cmd_base == "cd" and args:
            target_dir = args[0].replace("\\", "/")
            if target_dir.startswith("/"):
                virtual_cwd = posixpath.normpath(target_dir)
            elif virtual_cwd:
                virtual_cwd = posixpath.normpath(virtual_cwd + "/" + target_dir)
            else:
                virtual_cwd = posixpath.normpath(target_dir)
            continue
        if cmd_base in WATCHED_ADR_READERS:
            for tgt in _extract_reader_targets(cmd_base, args, redirs, seg.preceded_by_pipe):
                hit, adr_id = _classify_adr_target(tgt, virtual_cwd)
                if hit:
                    matched = True
                    if adr_id:
                        ids.add(adr_id)
            continue
        for nested in _extract_nested_scripts(remaining):
            sub_m, sub_ids, err = detect_adr_read_command(nested, virtual_cwd, depth + 1)
            if err:
                return False, [], err
            if sub_m:
                matched = True
                ids.update(sub_ids)
    return matched, sorted(ids), ""


def evaluate_adr_read(
    cmd_str: str | None,
    cmd_list: list[str] | None,
    *,
    cwd: str,
    session_id: str,
    agent_id: str,
    env: dict[str, str],
) -> tuple[bool, str, str]:
    if env.get(KILL_SWITCH_ENV, "").strip().lower() == "disabled":
        return False, "", ""
    effective_cmd = " ".join(cmd_list) if cmd_list is not None else (cmd_str or "")
    matched, ids, err = detect_adr_read_command(effective_cmd, cwd)
    if err:
        return False, "", err
    if not matched:
        return False, "", ""

    sess = sanitise_token(session_id, "default")
    agent = sanitise_token(agent_id or "main", "main")
    receipt = get_state_dir(env) / sess / agent / "adr-read.receipt"
    if receipt.exists():
        return False, "", ""
    try:
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text("held\n", encoding="utf-8")
    except OSError as exc:
        return False, "", f"cannot write receipt {receipt}: {exc}"

    if ids:
        primary = ids[0]
        guidance = "\n".join(
            [
                f"ADR READ GUARD (one-time per session): prefer `docdag` over direct shell reads of `docs/adr/` (detected: {', '.join(ids)}).",
                "Try instead:",
                f"  docdag context {primary}",
                f"  docdag resolve {primary} --fields id,title,status",
                "  docdag query --binding --where affected_crates=contains:<crate> --fields id,title,status",
                "This hold happens only once per session; re-run the command if raw text outside docdag is needed.",
            ]
        )
    else:
        guidance = "\n".join(
            [
                "ADR READ GUARD (one-time per session): prefer `docdag` over direct shell search of `docs/adr/`.",
                "Try instead:",
                "  docdag query --binding --fields id,title,status",
                "  docdag query --binding --where affected_crates=contains:<crate> --fields id,title,status",
                "  docdag context <id>",
                "This hold happens only once per session; re-run the command if raw text outside docdag is needed.",
            ]
        )
    return True, guidance, ""


def run_guard_adr_read(
    stdin: TextIO | None = None,
    stderr: TextIO | None = None,
    env: dict[str, str] | None = None,
) -> int:
    in_stream = sys.stdin if stdin is None else stdin
    err_stream = sys.stderr if stderr is None else stderr
    eff_env = dict(os.environ) if env is None else dict(env)
    if eff_env.get(KILL_SWITCH_ENV, "").strip().lower() == "disabled":
        return 0
    raw = in_stream.read().encode("utf-8") if in_stream is not None else b""
    payload, perr = read_json_payload(raw)
    if payload is None:
        err_stream.write(f"BLOCKED: adr-read guard could not read hook payload ({perr}).\n")
        return BLOCKED_RC
    tool_name, tool_args, ok = payload_tool_call(payload)
    if not ok:
        err_stream.write("BLOCKED: adr-read guard missing tool_name/toolCall.\n")
        return BLOCKED_RC
    if tool_name not in SHELL_TOOL_NAMES:
        return 0
    cmd_str, cmd_list, cmd_ok = extract_command(tool_args)
    if not cmd_ok:
        err_stream.write(f"BLOCKED: adr-read guard missing command for {tool_name}.\n")
        return BLOCKED_RC
    held, reason, err = evaluate_adr_read(
        cmd_str,
        cmd_list,
        cwd=payload_cwd(payload),
        session_id=payload_session_id(payload),
        agent_id=str(payload.get("agent_id") or ""),
        env=eff_env,
    )
    if err:
        err_stream.write(f"BLOCKED: adr-read guard failed ({err}).\n")
        return BLOCKED_RC
    if held:
        err_stream.write(reason + "\n")
        return BLOCKED_RC
    return 0
