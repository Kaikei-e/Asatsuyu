"""Shared utilities for the Asatsuyu agent harness."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PATCH_LINE_PREFIXES: tuple[str, ...] = (
    "*** Add File: ",
    "*** Update File: ",
    "*** Delete File: ",
    "*** Move to: ",
)

EDIT_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "Edit",
        "Write",
        "NotebookEdit",
        "apply_patch",
    }
)

SHELL_TOOL_NAMES: frozenset[str] = frozenset({"run_command", "Bash", "shell"})

ADR_FILE_REL_RE = re.compile(r"^docs/adr/(\d{4})-[^/]+\.md$")
ADR_FILENAME_RE = re.compile(r"^(\d{4})-[^/]+\.md$")
SANITISE_RE = re.compile(r"[^A-Za-z0-9_.-]")


@dataclass(frozen=True)
class GitIdentity:
    root: Path
    common_dir: Path


@dataclass(frozen=True)
class CmdResult:
    stdout: str
    stderr: str
    returncode: int
    not_found: bool = False


def resolve_real_path(path: str | Path) -> Path:
    p = Path(path).expanduser()
    try:
        return p.resolve(strict=False)
    except OSError:
        return Path(os.path.abspath(str(p)))


def resolve_non_strict(path: str | Path) -> Path:
    """Resolve symlinks along the longest existing ancestor and re-join tail."""
    abs_path = Path(os.path.abspath(str(Path(path).expanduser())))
    probe = abs_path
    tail_parts: list[str] = []
    while not probe.exists():
        parent = probe.parent
        if parent == probe:
            return abs_path
        tail_parts.append(probe.name)
        probe = parent
    try:
        resolved_probe = probe.resolve(strict=True)
    except OSError:
        resolved_probe = probe
    for part in reversed(tail_parts):
        resolved_probe = resolved_probe / part
    return resolved_probe


def is_path_inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def sanitise_token(raw: str, fallback: str) -> str:
    cleaned = SANITISE_RE.sub("_", raw)
    if cleaned in ("", ".", ".."):
        return fallback
    return cleaned


def run_cmd(
    argv: list[str],
    *,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
    stdin_text: str | None = None,
    timeout: int = 60,
) -> CmdResult:
    if not argv:
        return CmdResult("", "empty command", 1, not_found=True)
    effective_env = dict(os.environ) if env is None else dict(env)
    exe = argv[0]
    if os.sep not in exe:
        found = shutil.which(exe, path=effective_env.get("PATH", ""))
        if found is None:
            return CmdResult("", f"{exe}: command not found", 127, not_found=True)
        resolved_argv = [found, *argv[1:]]
    else:
        if not (os.path.isfile(exe) and os.access(exe, os.X_OK)):
            return CmdResult("", f"{exe}: command not found", 127, not_found=True)
        resolved_argv = list(argv)

    try:
        proc = subprocess.run(
            resolved_argv,
            cwd=str(cwd) if cwd is not None else None,
            env=effective_env,
            input=stdin_text,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        return CmdResult(proc.stdout, proc.stderr, proc.returncode, not_found=False)
    except FileNotFoundError:
        return CmdResult("", f"{exe}: command not found", 127, not_found=True)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else ""
        err = exc.stderr if isinstance(exc.stderr, str) else ""
        return CmdResult(out, f"{err}\ncommand timed out after {timeout}s".strip(), 124)


def resolve_git_identity(
    directory: str | Path,
    *,
    env: dict[str, str] | None = None,
) -> GitIdentity | None:
    resolved = resolve_real_path(directory)
    res = run_cmd(
        [
            "git",
            "-C",
            str(resolved),
            "rev-parse",
            "--path-format=absolute",
            "--show-toplevel",
            "--git-common-dir",
        ],
        env=env,
    )
    if res.not_found or res.returncode != 0:
        return None
    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    if len(lines) < 2:
        return None
    return GitIdentity(
        root=resolve_real_path(lines[0]),
        common_dir=resolve_real_path(lines[1]),
    )


def resolve_repo_root(
    cwd: str | Path | None = None,
    *,
    env: dict[str, str] | None = None,
) -> Path:
    def has_marker(d: Path) -> bool:
        return (d / "scripts" / "harness" / "asatsuyu-harness").is_file() or (
            d / "docdag.yaml"
        ).is_file()

    candidates: list[Path] = []
    if cwd is not None and str(cwd).strip():
        candidates.append(resolve_real_path(cwd))
    effective_env = os.environ if env is None else env
    proj_dir = effective_env.get("CLAUDE_PROJECT_DIR", "").strip()
    if proj_dir:
        candidates.append(resolve_real_path(proj_dir))
    try:
        candidates.append(resolve_real_path(os.getcwd()))
    except OSError:
        pass

    for start in candidates:
        probe = start if start.is_dir() else start.parent
        while True:
            if has_marker(probe):
                return probe
            if probe.parent == probe:
                break
            probe = probe.parent
        ident = resolve_git_identity(start if start.is_dir() else start.parent, env=env)
        if ident is not None and has_marker(ident.root):
            return ident.root

    return Path(__file__).resolve().parents[2]


def read_json_payload(raw_bytes: bytes) -> tuple[dict[str, Any] | None, str]:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, f"invalid UTF-8 stdin ({exc})"
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON ({exc.msg})"
    if not isinstance(parsed, dict):
        return None, "expected JSON object"
    return parsed, ""


def payload_cwd(payload: dict[str, Any]) -> str:
    raw_cwd = payload.get("cwd")
    if isinstance(raw_cwd, str) and raw_cwd.strip():
        return raw_cwd.strip()
    ws = payload.get("workspacePaths")
    if isinstance(ws, list):
        for item in ws:
            if isinstance(item, str) and item.strip():
                return item.strip()
    return ""


def payload_session_id(payload: dict[str, Any]) -> str:
    for key in ("conversationId", "session_id"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return "default"


def payload_tool_call(
    payload: dict[str, Any],
) -> tuple[str, dict[str, Any] | None, bool]:
    tc = payload.get("toolCall")
    if isinstance(tc, dict):
        name = tc.get("name")
        args = tc.get("args")
        if isinstance(name, str) and name.strip():
            return name.strip(), args if isinstance(args, dict) else None, True
    name = payload.get("tool_name")
    if isinstance(name, str) and name.strip():
        args = payload.get("tool_input")
        return name.strip(), args if isinstance(args, dict) else None, True
    return "", None, False


def extract_command(
    tool_args: dict[str, Any] | None,
) -> tuple[str | None, list[str] | None, bool]:
    if not isinstance(tool_args, dict):
        return None, None, False
    if "CommandLine" in tool_args:
        raw = tool_args["CommandLine"]
        if isinstance(raw, str):
            return raw, None, True
        return None, None, False
    if "command" in tool_args:
        raw = tool_args["command"]
        if isinstance(raw, str):
            return raw, None, True
        if isinstance(raw, list) and all(isinstance(x, str) for x in raw):
            return None, list(raw), True
        return None, None, False
    return None, None, False


def extract_patch_paths(command_text: str) -> list[str]:
    paths: list[str] = []
    for line in command_text.replace("\r\n", "\n").splitlines():
        for prefix in PATCH_LINE_PREFIXES:
            if line.startswith(prefix):
                candidate = line[len(prefix) :].strip()
                if candidate:
                    paths.append(candidate)
                break
    return paths


def extract_apply_patch_paths(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return extract_patch_paths(raw)
    if isinstance(raw, list):
        parts = [item for item in raw if isinstance(item, str)]
        return extract_patch_paths("\n".join(parts))
    return []


def extract_edit_targets(
    tool_name: str,
    args: dict[str, Any] | None,
) -> tuple[list[str], dict[str, str], str]:
    if not isinstance(args, dict):
        return [], {}, f"missing tool args for {tool_name}"

    ordered: list[str] = []
    seen: set[str] = set()
    added: dict[str, str] = {}

    def add_target(path_val: Any, text: str = "") -> None:
        if not isinstance(path_val, str):
            return
        p = path_val.strip()
        if not p:
            return
        if p not in seen:
            seen.add(p)
            ordered.append(p)
        if p in added and added[p] and text:
            added[p] = added[p] + "\n" + text
        elif p not in added or text:
            added[p] = text

    if tool_name == "write_file":
        add_target(args.get("Path"), str(args.get("Content") or ""))
    elif tool_name == "edit_file":
        add_target(args.get("Path"), str(args.get("Replacement") or ""))
    elif tool_name == "write_to_file":
        add_target(args.get("TargetFile"), str(args.get("CodeContent") or ""))
    elif tool_name == "replace_file_content":
        add_target(args.get("TargetFile"), str(args.get("ReplacementContent") or ""))
    elif tool_name == "multi_replace_file_content":
        chunks: list[str] = []
        raw_chunks = args.get("ReplacementChunks")
        if isinstance(raw_chunks, list):
            for item in raw_chunks:
                if isinstance(item, dict):
                    rep = item.get("ReplacementContent")
                    if isinstance(rep, str) and rep:
                        chunks.append(rep)
        add_target(args.get("TargetFile"), "\n".join(chunks))
    elif tool_name in ("Edit", "Write", "NotebookEdit"):
        text = ""
        for text_key in ("new_string", "content", "new_source"):
            val = args.get(text_key)
            if isinstance(val, str) and val:
                text = val
                break
        for field in ("file_path", "notebook_path"):
            if field in args:
                add_target(args.get(field), text)
    elif tool_name == "apply_patch":
        cmd = args.get("command")
        if cmd is None:
            cmd = args.get("input") or args.get("patch")
        for p in extract_apply_patch_paths(cmd):
            add_target(p, "")
    else:
        for field in ("file_path", "notebook_path", "Path", "TargetFile"):
            if field in args:
                add_target(args.get(field), "")

    if not ordered:
        return [], {}, f"{tool_name} yielded no target path"
    return ordered, added, ""


def is_inside_artifact_dir(raw_path: str, cwd: str, artifact_dir: str) -> bool:
    art_trim = artifact_dir.strip()
    if not art_trim:
        return False
    art_path = resolve_real_path(art_trim)
    if not art_path.exists():
        return False
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        base = cwd.strip() or os.getcwd()
        candidate = Path(base) / candidate
    resolved = resolve_non_strict(candidate)
    return is_path_inside(resolved, art_path)


def split_frontmatter(text: str) -> tuple[list[str] | None, str]:
    normalized = text.replace("\r\n", "\n")
    lines = normalized.split("\n")
    if not lines:
        return None, normalized
    first = lines[0].lstrip("\ufeff").rstrip(" \t")
    if first != "---":
        return None, normalized
    for idx in range(1, len(lines)):
        if lines[idx].rstrip(" \t") == "---":
            return lines[1:idx], "\n".join(lines[idx + 1 :])
    return None, normalized


def cap_lines(text: str, limit: int) -> str:
    trimmed = text.strip("\n")
    if not trimmed:
        return ""
    lines = trimmed.splitlines()
    if len(lines) <= limit:
        return "\n".join(lines)
    kept = lines[: max(1, limit - 1)]
    omitted = len(lines) - len(kept)
    kept.append(f"... ({omitted} more lines omitted)")
    return "\n".join(kept)
