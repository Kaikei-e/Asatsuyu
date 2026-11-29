"""Main CLI dispatcher for `asatsuyu-harness`."""

from __future__ import annotations

import sys
from typing import TextIO

from . import (
    adr_gate,
    agy_hook,
    crate_deps,
    guards,
    hygiene,
    lint_changed,
    lint_runner,
    preflight,
    selfcheck,
)

COMMANDS = (
    "preflight",
    "guard-protected",
    "guard-exec",
    "guard-adr-read",
    "adr-gate",
    "crate-deps",
    "hygiene",
    "selfcheck",
    "lint-changed",
    "agy-hook",
    "lint",
)


def main(
    argv: list[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr

    if not args:
        err.write(f"usage: asatsuyu-harness <command> [args]\ncommands: {' '.join(COMMANDS)}\n")
        return 2

    cmd, rest = args[0], args[1:]
    if cmd in ("help", "-h", "--help"):
        out.write(f"asatsuyu-harness commands: {' '.join(COMMANDS)}\n")
        return 0
    if cmd == "preflight":
        return preflight.run(rest, stdin=stdin, stdout=out, stderr=err)
    if cmd == "guard-protected":
        return guards.run_guard_protected(stdin=stdin, stderr=err)
    if cmd == "guard-exec":
        return guards.run_guard_exec(stdin=stdin, stderr=err)
    if cmd == "guard-adr-read":
        return guards.run_guard_adr_read(stdin=stdin, stderr=err)
    if cmd == "adr-gate":
        return adr_gate.run_adr_gate(rest, stdout=out, stderr=err)
    if cmd == "crate-deps":
        return crate_deps.run(rest, stdout=out, stderr=err)
    if cmd == "hygiene":
        return hygiene.run(rest, stdout=out, stderr=err)
    if cmd == "selfcheck":
        return selfcheck.run(rest, stdout=out, stderr=err)
    if cmd == "lint-changed":
        return lint_changed.run(rest, stdin=stdin, stdout=out, stderr=err)
    if cmd == "agy-hook":
        return agy_hook.run(rest, stdin=stdin, stdout=out)
    if cmd == "lint":
        return lint_runner.run(rest, stdout=out, stderr=err)

    err.write(f"unknown command {cmd!r} (valid: {' '.join(COMMANDS)})\n")
    return 2
