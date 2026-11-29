"""Antigravity lifecycle hook adapter (`asatsuyu-harness agy-hook <event>`).

Antigravity treats any non-zero exit code as a hook crash, so every subcommand
emits valid camelCase JSON on stdout and exits 0.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, TextIO

from .common import (
    EDIT_TOOL_NAMES,
    SHELL_TOOL_NAMES,
    extract_command,
    extract_edit_targets,
    is_inside_artifact_dir,
    payload_cwd,
    payload_session_id,
    payload_tool_call,
    read_json_payload,
    resolve_repo_root,
    run_cmd,
)
from .guards import (
    check_exec_argv,
    check_exec_command,
    check_protected_path,
    evaluate_adr_read,
)
from .lint_changed import check_changed
from .preflight import KILL_SWITCH_ENV, run as run_preflight
from .selfcheck import run as run_selfcheck_cli


def _emit(stdout: TextIO, obj: dict[str, Any]) -> int:
    stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    return 0


def _handle_session_start(
    stdin: TextIO,
    stdout: TextIO,
    env: dict[str, str],
) -> int:
    raw = stdin.read().encode("utf-8") if stdin is not None else b""
    payload, _ = read_json_payload(raw) if raw.strip() else ({}, "")
    if payload is None:
        payload = {}
    cwd = payload_cwd(payload)
    repo_root = resolve_repo_root(cwd, env=env)
    session_id = payload_session_id(payload)
    event_name = str(payload.get("hookEventName") or "SessionStart")

    msgs: list[str] = []
    pf_in = io.StringIO(
        json.dumps(
            {
                "hook_event_name": event_name,
                "session_id": session_id,
                "cwd": cwd or str(repo_root),
            }
        )
    )
    pf_out = io.StringIO()
    pf_err = io.StringIO()
    run_preflight(
        ["--hook"],
        stdin=pf_in,
        stdout=pf_out,
        stderr=pf_err,
        cwd=cwd or str(repo_root),
        env=env,
        anchor_dir=repo_root,
    )
    if pf_out.getvalue().strip():
        msgs.append(pf_out.getvalue().strip())

    sc_out = io.StringIO()
    run_selfcheck_cli(["--root", str(repo_root), "--hook"], stdout=sc_out, env=env)
    if sc_out.getvalue().strip():
        msgs.append(sc_out.getvalue().strip())

    if not msgs:
        return _emit(stdout, {"injectSteps": []})
    return _emit(
        stdout,
        {
            "injectSteps": [
                {"systemMessage": {"systemMessage": "\n".join(msgs)}}
            ]
        },
    )


def _handle_pre_shell(
    stdin: TextIO,
    stdout: TextIO,
    env: dict[str, str],
) -> int:
    raw = stdin.read().encode("utf-8") if stdin is not None else b""
    payload, perr = read_json_payload(raw)
    if payload is None:
        return _emit(
            stdout,
            {"decision": "deny", "reason": f"BLOCKED: invalid hook payload ({perr})."},
        )
    tool_name, tool_args, ok = payload_tool_call(payload)
    if not ok:
        return _emit(
            stdout,
            {"decision": "deny", "reason": "BLOCKED: hook payload missing toolCall/tool_name."},
        )
    if tool_name not in SHELL_TOOL_NAMES:
        return _emit(stdout, {"decision": "allow"})

    cmd_str, cmd_list, cmd_ok = extract_command(tool_args)
    if not cmd_ok:
        return _emit(
            stdout,
            {"decision": "deny", "reason": f"BLOCKED: missing command for {tool_name}."},
        )

    is_worker = bool(
        str(payload.get("agent_id") or "").strip()
        or str(payload.get("subagent_type") or "").strip()
        or env.get("ASATSUYU_HARNESS_ROLE", "").strip().lower() == "worker"
    )
    if cmd_list is not None:
        msg, err = check_exec_argv(cmd_list, enforce_foreground=is_worker)
    else:
        msg, err = check_exec_command(cmd_str or "", enforce_foreground=is_worker)
    if err:
        return _emit(
            stdout,
            {"decision": "deny", "reason": f"BLOCKED: shell analysis failed ({err})."},
        )
    if not msg and is_worker and isinstance(tool_args, dict) and tool_args.get("IsDaemon") is True:
        msg = "BLOCKED [EXEC-01]: IsDaemon=true is forbidden for worker subagents."
    if msg:
        return _emit(stdout, {"decision": "deny", "reason": msg})
    return _emit(stdout, {"decision": "allow"})


def _handle_pre_adr_read(
    stdin: TextIO,
    stdout: TextIO,
    env: dict[str, str],
) -> int:
    if env.get(KILL_SWITCH_ENV, "").strip().lower() == "disabled":
        return _emit(stdout, {"decision": "allow"})
    raw = stdin.read().encode("utf-8") if stdin is not None else b""
    payload, perr = read_json_payload(raw)
    if payload is None:
        return _emit(
            stdout,
            {"decision": "deny", "reason": f"BLOCKED: adr-read payload error ({perr})."},
        )
    tool_name, tool_args, ok = payload_tool_call(payload)
    if not ok:
        return _emit(
            stdout,
            {"decision": "deny", "reason": "BLOCKED: adr-read missing toolCall."},
        )
    if tool_name not in SHELL_TOOL_NAMES:
        return _emit(stdout, {"decision": "allow"})
    cmd_str, cmd_list, cmd_ok = extract_command(tool_args)
    if not cmd_ok:
        return _emit(
            stdout,
            {"decision": "deny", "reason": f"BLOCKED: missing command for {tool_name}."},
        )
    held, reason, err = evaluate_adr_read(
        cmd_str,
        cmd_list,
        cwd=payload_cwd(payload),
        session_id=payload_session_id(payload),
        agent_id=str(payload.get("agent_id") or ""),
        env=env,
    )
    if err:
        return _emit(
            stdout,
            {"decision": "deny", "reason": f"BLOCKED: adr-read failed ({err})."},
        )
    if held:
        return _emit(stdout, {"decision": "deny", "reason": reason})
    return _emit(stdout, {"decision": "allow"})


def _handle_pre_edit(
    stdin: TextIO,
    stdout: TextIO,
    env: dict[str, str],
) -> int:
    raw = stdin.read().encode("utf-8") if stdin is not None else b""
    payload, perr = read_json_payload(raw)
    if payload is None:
        return _emit(
            stdout,
            {"decision": "deny", "reason": f"BLOCKED: invalid edit hook payload ({perr})."},
        )
    tool_name, tool_args, ok = payload_tool_call(payload)
    if not ok:
        return _emit(
            stdout,
            {"decision": "deny", "reason": "BLOCKED: missing toolCall/tool_name."},
        )
    if tool_name not in EDIT_TOOL_NAMES:
        return _emit(stdout, {"decision": "allow"})

    paths, _, terr = extract_edit_targets(tool_name, tool_args)
    if terr:
        return _emit(
            stdout,
            {"decision": "deny", "reason": f"BLOCKED: cannot extract edit path ({terr})."},
        )

    cwd = payload_cwd(payload)
    repo_root = resolve_repo_root(cwd, env=env)
    artifact_dir = str(payload.get("artifactDirectoryPath") or "")

    # 1. Protected paths (always enforced, even inside artifactDirectoryPath)
    for p in paths:
        msg = check_protected_path(p, cwd)
        if msg:
            return _emit(stdout, {"decision": "deny", "reason": msg})

    # 2. ADR-first preflight gate (exempting artifactDirectoryPath)
    preflight_paths = [
        p for p in paths if not is_inside_artifact_dir(p, cwd, artifact_dir)
    ]
    if preflight_paths:
        eff_cwd = cwd or str(repo_root)
        pf_payload: dict[str, Any] = {
            "hook_event_name": "PreToolUse",
            "session_id": payload_session_id(payload),
            "cwd": eff_cwd,
        }
        if len(preflight_paths) == 1:
            pf_payload["tool_name"] = "Write"
            pf_payload["tool_input"] = {"file_path": preflight_paths[0]}
        else:
            pf_payload["tool_name"] = "apply_patch"
            pf_payload["tool_input"] = {
                "command": "\n".join(f"*** Update File: {p}" for p in preflight_paths)
            }
        agent_id = str(payload.get("agent_id") or "").strip()
        if agent_id:
            pf_payload["agent_id"] = agent_id

        pf_out = io.StringIO()
        pf_err = io.StringIO()
        rc = run_preflight(
            ["--hook"],
            stdin=io.StringIO(json.dumps(pf_payload)),
            stdout=pf_out,
            stderr=pf_err,
            cwd=eff_cwd,
            env=env,
            anchor_dir=repo_root,
        )
        if rc != 0:
            reason = (
                pf_err.getvalue().strip()
                or pf_out.getvalue().strip()
                or f"ADR PREFLIGHT BLOCKED (exit {rc})"
            )
            return _emit(stdout, {"decision": "deny", "reason": reason})

    return _emit(stdout, {"decision": "allow"})


def _handle_post_edit(
    stdin: TextIO,
    stdout: TextIO,
    env: dict[str, str],
) -> int:
    raw = stdin.read().encode("utf-8") if stdin is not None else b""
    payload, _ = read_json_payload(raw) if raw.strip() else (None, "")
    if payload is None:
        return _emit(stdout, {})
    tool_name, tool_args, ok = payload_tool_call(payload)
    if not ok or tool_name not in EDIT_TOOL_NAMES:
        return _emit(stdout, {})
    paths, _, terr = extract_edit_targets(tool_name, tool_args)
    if terr:
        return _emit(stdout, {})

    cwd = payload_cwd(payload) or os.getcwd()
    for p in paths:
        target = Path(p) if Path(p).is_absolute() else (Path(cwd) / p)
        if target.is_file() and target.suffix == ".rs":
            if shutil.which("rustfmt", path=env.get("PATH", "")):
                run_cmd(["rustfmt", "--edition", "2024", str(target)], env=env)
    return _emit(stdout, {})


def _handle_stop(
    stdin: TextIO,
    stdout: TextIO,
    env: dict[str, str],
) -> int:
    raw = stdin.read().encode("utf-8") if stdin is not None else b""
    payload, _ = read_json_payload(raw) if raw.strip() else ({}, "")
    if payload is None:
        payload = {}
    if payload.get("continuationActive") is True:
        return _emit(stdout, {"decision": "allow"})

    term_reason = str(payload.get("terminationReason") or "")
    if term_reason in ("USER_CANCELED", "ERROR", "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS"):
        return _emit(stdout, {"decision": "allow"})

    repo_root = resolve_repo_root(payload_cwd(payload), env=env)
    errors = check_changed(repo_root, env=env)
    if errors:
        return _emit(
            stdout,
            {
                "decision": "continue",
                "reason": "Asatsuyu Stop gate found issues to fix before finishing:\n\n"
                + "\n\n".join(errors),
            },
        )
    return _emit(stdout, {"decision": "allow"})


def run(
    args: list[str],
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    env: dict[str, str] | None = None,
) -> int:
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    eff_env = dict(os.environ) if env is None else dict(env)

    if not args or args[0] in ("-h", "--help"):
        return _emit(
            out_stream,
            {
                "decision": "deny",
                "reason": "usage: asatsuyu-harness agy-hook <session-start|pre-shell|pre-adr-read|pre-edit|post-edit|stop>",
            },
        )
    sub = args[0]
    if sub == "session-start":
        return _handle_session_start(in_stream, out_stream, eff_env)
    if sub == "pre-shell":
        return _handle_pre_shell(in_stream, out_stream, eff_env)
    if sub == "pre-adr-read":
        return _handle_pre_adr_read(in_stream, out_stream, eff_env)
    if sub == "pre-edit":
        return _handle_pre_edit(in_stream, out_stream, eff_env)
    if sub == "post-edit":
        return _handle_post_edit(in_stream, out_stream, eff_env)
    if sub == "stop":
        return _handle_stop(in_stream, out_stream, eff_env)
    return _emit(
        out_stream,
        {"decision": "deny", "reason": f"BLOCKED: unknown agy-hook subcommand {sub!r}."},
    )
