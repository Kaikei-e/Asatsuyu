"""Unit and integration tests for the Asatsuyu agent harness (scripts/harness/)."""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.harness import (  # noqa: E402
    adr_gate,
    agy_hook,
    crate_deps,
    guards,
    hygiene,
    lint_runner,
    preflight,
    selfcheck,
)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        capture_output=True,
        check=True,
    )


def _init_temp_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "docs" / "adr").mkdir(parents=True)
    (repo / "asatsuyu" / "crates" / "asatsuyu-ty" / "src").mkdir(parents=True)
    (repo / "asatsuyu" / "crates" / "asatsuyu-ty" / "src" / "lib.rs").write_text(
        "pub fn ok() {}\n", encoding="utf-8"
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_sample.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    (repo / "docdag.yaml").write_text("preset: adr\ndir: docs/adr\n", encoding="utf-8")
    (repo / "docs" / "adr" / "0001-initial.md").write_text(
        "---\ntitle: Initial\ndate: 2026-01-01\nstatus: accepted\naffected_crates: [asatsuyu-ty]\n---\n"
        "# 0001: Initial\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    return repo


def _install_fake_docdag(bin_dir: Path, *, validate_rc: int = 0) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "docdag"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "cmd = sys.argv[1] if len(sys.argv) > 1 else ''\n"
        "if cmd == 'validate':\n"
        f"    if {validate_rc} == 0:\n"
        "        print('OK: 1 docs, 0 typed edges, no cycles')\n"
        "    else:\n"
        "        print('docs/adr/0001-initial.md:1: ERROR broken')\n"
        f"    sys.exit({validate_rc})\n"
        "if cmd == 'query':\n"
        "    print(json.dumps([{'id': '0001', 'title': 'Initial', 'status': 'accepted', "
        "'path': 'docs/adr/0001-initial.md', 'fields': {'affected_crates': ['asatsuyu-ty']}}]))\n"
        "    sys.exit(0)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


# ── Guard: Protected Paths ───────────────────────────────────────────────────


def test_guard_protected_blocks_secrets_env_git_and_vendored_typeshed(tmp_path: Path) -> None:
    assert guards.check_protected_path(".env", str(tmp_path)) != ""
    assert guards.check_protected_path(".env.production", str(tmp_path)) != ""
    assert guards.check_protected_path("foo.key", str(tmp_path)) != ""
    assert guards.check_protected_path("cert.pem", str(tmp_path)) != ""
    assert guards.check_protected_path(".git/config", str(tmp_path)) != ""
    assert guards.check_protected_path("secrets/token.txt", str(tmp_path)) != ""
    assert (
        guards.check_protected_path(
            "asatsuyu/vendor/typeshed/stdlib/os.pyi", str(tmp_path)
        )
        != ""
    )

    # Allowed templates and normal files
    assert guards.check_protected_path(".env.example", str(tmp_path)) == ""
    assert guards.check_protected_path(".env.template", str(tmp_path)) == ""
    assert guards.check_protected_path("asatsuyu/crates/asatsuyu-ty/src/lib.rs", str(tmp_path)) == ""


def test_guard_protected_blocks_symlink_to_env(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("SECRET=1\n", encoding="utf-8")
    link = tmp_path / "benign.txt"
    link.symlink_to(env_file)
    assert guards.check_protected_path("benign.txt", str(tmp_path)) != ""


# ── Guard: Exec & Push ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "cmd",
    [
        "git push origin main",
        "git -C /tmp/repo push",
        "git -C/tmp/repo push",
        "env FOO=1 git push",
        "sh -c 'git push origin main'",
        "gh pr create --title test",
        "gh pr merge 1",
        "gh release create v1.0.0",
        "git remote set-url origin https://example.com/a.git",
        "cargo fix --allow-dirty",
        "cargo clippy --workspace --fix",
        "uv run ruff check --unsafe-fixes .",
    ],
)
def test_guard_exec_blocks_push_and_unsafe_autofix(cmd: str) -> None:
    msg, err = guards.check_exec_command(cmd)
    assert err == ""
    assert msg != ""


@pytest.mark.parametrize(
    "cmd",
    [
        "git status",
        "git diff --stat",
        "cargo fmt --all --check",
        "cargo clippy --workspace --all-targets -- -D warnings",
        "cargo test --workspace",
        "gh run list",
        "gh run view 12345",
        "docdag validate",
    ],
)
def test_guard_exec_allows_safe_commands(cmd: str) -> None:
    msg, err = guards.check_exec_command(cmd)
    assert err == ""
    assert msg == ""


def test_guard_exec_blocks_background_for_workers() -> None:
    msg_main, _ = guards.check_exec_command("nohup cargo test", enforce_foreground=False)
    assert msg_main == ""
    msg_worker, _ = guards.check_exec_command("nohup cargo test", enforce_foreground=True)
    assert "EXEC-01" in msg_worker
    msg_amp, _ = guards.check_exec_command("cargo test &", enforce_foreground=True)
    assert "EXEC-01" in msg_amp


# ── Guard: ADR Read (one-time per session) ───────────────────────────────────


def test_guard_adr_read_holds_once_then_allows(tmp_path: Path) -> None:
    env = {
        **os.environ,
        "ASATSUYU_ADR_PREFLIGHT_STATE_DIR": str(tmp_path / "state"),
    }
    env.pop("ASATSUYU_ADR_PREFLIGHT", None)

    held1, reason1, err1 = guards.evaluate_adr_read(
        "cat docs/adr/0001-effect-system-permanent-non-goal.md",
        None,
        cwd=str(REPO_ROOT),
        session_id="sess-test-1",
        agent_id="main",
        env=env,
    )
    assert err1 == ""
    assert held1 is True
    assert "docdag context 0001" in reason1

    # Second read in same session passes
    held2, reason2, err2 = guards.evaluate_adr_read(
        "cat docs/adr/0001-effect-system-permanent-non-goal.md",
        None,
        cwd=str(REPO_ROOT),
        session_id="sess-test-1",
        agent_id="main",
        env=env,
    )
    assert err2 == ""
    assert held2 is False
    assert reason2 == ""

    # Reading template.md is never blocked
    held_tpl, _, err_tpl = guards.evaluate_adr_read(
        "cat docs/adr/template.md",
        None,
        cwd=str(REPO_ROOT),
        session_id="sess-test-2",
        agent_id="main",
        env=env,
    )
    assert err_tpl == ""
    assert held_tpl is False


# ── Preflight Gate ───────────────────────────────────────────────────────────


def test_preflight_blocks_prod_without_adr_and_unlocks_with_draft(tmp_path: Path) -> None:
    repo = _init_temp_repo(tmp_path)
    fake_bin = tmp_path / "bin"
    _install_fake_docdag(fake_bin, validate_rc=0)
    env = {
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "HOME": str(tmp_path),
        "ASATSUYU_ADR_PREFLIGHT_STATE_DIR": str(tmp_path / "state"),
    }

    prod_payload = json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "session_id": "s1",
            "cwd": str(repo),
            "tool_name": "Edit",
            "tool_input": {"file_path": "asatsuyu/crates/asatsuyu-ty/src/lib.rs"},
        }
    )

    # 1. Production edit without an active ADR -> blocked (exit 2)
    err1 = io.StringIO()
    rc1 = preflight.run(
        ["--hook"],
        stdin=io.StringIO(prod_payload),
        stdout=io.StringIO(),
        stderr=err1,
        cwd=str(repo),
        env=env,
        anchor_dir=repo,
    )
    assert rc1 == 2
    assert "ADR PREFLIGHT BLOCKED" in err1.getvalue()
    assert "[0001]" in err1.getvalue()

    # 2. Blind retry still blocked
    rc_retry = preflight.run(
        ["--hook"],
        stdin=io.StringIO(prod_payload),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        cwd=str(repo),
        env=env,
        anchor_dir=repo,
    )
    assert rc_retry == 2

    # 3. Test file edit is exempt when graph is healthy
    test_payload = json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "session_id": "s1",
            "cwd": str(repo),
            "tool_name": "Edit",
            "tool_input": {"file_path": "tests/test_sample.py"},
        }
    )
    rc_test = preflight.run(
        ["--hook"],
        stdin=io.StringIO(test_payload),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        cwd=str(repo),
        env=env,
        anchor_dir=repo,
    )
    assert rc_test == 0

    # 4. Drafting docs/adr/0002-new-feature.md automatically unlocks prod edit
    draft = repo / "docs" / "adr" / "0002-new-feature.md"
    draft.write_text(
        "---\ntitle: New feature\ndate: 2026-11-29\nstatus: proposed\n---\n# 0002\n",
        encoding="utf-8",
    )
    rc2 = preflight.run(
        ["--hook"],
        stdin=io.StringIO(prod_payload),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        cwd=str(repo),
        env=env,
        anchor_dir=repo,
    )
    assert rc2 == 0

    # 5. Deleting the draft re-locks immediately
    draft.unlink()
    rc3 = preflight.run(
        ["--hook"],
        stdin=io.StringIO(prod_payload),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        cwd=str(repo),
        env=env,
        anchor_dir=repo,
    )
    assert rc3 == 2


def test_preflight_blocks_tests_when_graph_broken_but_allows_docs_repair(
    tmp_path: Path,
) -> None:
    repo = _init_temp_repo(tmp_path)
    fake_bin = tmp_path / "bin"
    _install_fake_docdag(fake_bin, validate_rc=1)
    env = {
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "HOME": str(tmp_path),
        "ASATSUYU_ADR_PREFLIGHT_STATE_DIR": str(tmp_path / "state"),
    }

    # Test edit blocked when docdag validate fails
    test_payload = json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "session_id": "s2",
            "cwd": str(repo),
            "tool_name": "Edit",
            "tool_input": {"file_path": "tests/test_sample.py"},
        }
    )
    assert (
        preflight.run(
            ["--hook"],
            stdin=io.StringIO(test_payload),
            stdout=io.StringIO(),
            stderr=io.StringIO(),
            cwd=str(repo),
            env=env,
            anchor_dir=repo,
        )
        == 2
    )

    # docs/adr/* remains editable for repair
    doc_payload = json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "session_id": "s2",
            "cwd": str(repo),
            "tool_name": "Edit",
            "tool_input": {"file_path": "docs/adr/0001-initial.md"},
        }
    )
    assert (
        preflight.run(
            ["--hook"],
            stdin=io.StringIO(doc_payload),
            stdout=io.StringIO(),
            stderr=io.StringIO(),
            cwd=str(repo),
            env=env,
            anchor_dir=repo,
        )
        == 0
    )


# ── ADR Supersedes Gate ──────────────────────────────────────────────────────


def test_adr_gate_requires_body_mention_for_new_supersedes(tmp_path: Path) -> None:
    repo = _init_temp_repo(tmp_path)
    # Add ADR 0002 superseding 0001 without mentioning 0001 in body -> fail
    adr2 = repo / "docs" / "adr" / "0002-replace.md"
    adr2.write_text(
        "---\ntitle: Replace\ndate: 2026-11-29\nstatus: accepted\nsupersedes: ['0001']\n---\n"
        "# 0002: Replace\n\nNo mention here.\n",
        encoding="utf-8",
    )
    out1 = io.StringIO()
    rc1 = adr_gate.run_adr_gate(["--base", "HEAD", "--dir", str(repo / "docs" / "adr")], stdout=out1, stderr=io.StringIO(), cwd=str(repo))
    assert rc1 == 1
    assert "never references [[0001]]" in out1.getvalue()

    # Add [[0001]] in body -> pass
    adr2.write_text(
        "---\ntitle: Replace\ndate: 2026-11-29\nstatus: accepted\nsupersedes: ['0001']\n---\n"
        "# 0002: Replace\n\nReplaces [[0001]] due to new constraints.\n",
        encoding="utf-8",
    )
    out2 = io.StringIO()
    rc2 = adr_gate.run_adr_gate(["--base", "HEAD", "--dir", str(repo / "docs" / "adr")], stdout=out2, stderr=io.StringIO(), cwd=str(repo))
    assert rc2 == 0


# ── Antigravity Hook Adapter ─────────────────────────────────────────────────


def test_agy_hook_always_exits_zero_with_valid_json(tmp_path: Path) -> None:
    # Malformed stdin -> exit 0 + decision=deny
    out = io.StringIO()
    rc = agy_hook.run(["pre-shell"], stdin=io.StringIO("not-json"), stdout=out)
    assert rc == 0
    data = json.loads(out.getvalue())
    assert data["decision"] == "deny"

    # Push command -> exit 0 + decision=deny
    out2 = io.StringIO()
    payload = json.dumps(
        {
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "git push origin main"},
            },
            "cwd": str(REPO_ROOT),
        }
    )
    rc2 = agy_hook.run(["pre-shell"], stdin=io.StringIO(payload), stdout=out2)
    assert rc2 == 0
    assert json.loads(out2.getvalue())["decision"] == "deny"

    # Artifact directory edit bypasses ADR preflight but still checks protected paths
    art_dir = tmp_path / "artifacts"
    art_dir.mkdir()
    out3 = io.StringIO()
    payload3 = json.dumps(
        {
            "toolCall": {
                "name": "write_file",
                "args": {"Path": str(art_dir / "plan.md"), "Content": "# Plan\n"},
            },
            "artifactDirectoryPath": str(art_dir),
            "cwd": str(REPO_ROOT),
        }
    )
    rc3 = agy_hook.run(["pre-edit"], stdin=io.StringIO(payload3), stdout=out3)
    assert rc3 == 0
    assert json.loads(out3.getvalue())["decision"] == "allow"


# ── Repo-level Invariant Checks ──────────────────────────────────────────────


def test_crate_deps_passes_on_real_repo() -> None:
    findings = crate_deps.check_crate_deps(REPO_ROOT)
    assert findings == [], f"crate-deps violations: {findings}"


def test_hygiene_detects_zero_byte_and_elf(tmp_path: Path) -> None:
    repo = _init_temp_repo(tmp_path)
    (repo / "empty_bad.txt").write_bytes(b"")
    (repo / "stray_bin").write_bytes(b"\x7fELF\x02\x01\x01\x00")
    findings, _ = hygiene.check_hygiene(repo)
    codes = {f.code for f in findings}
    assert "HYGIENE-ZERO-UNTRACKED" in codes
    assert "HYGIENE-BINARY" in codes


def test_selfcheck_passes_on_real_repo() -> None:
    findings, meta = selfcheck.run_selfcheck(REPO_ROOT)
    assert findings == [], f"selfcheck violations: {findings}"
    assert meta["claude_hooks"] > 0
    assert meta["codex_hooks"] > 0
    assert meta["agy_hooks"] > 0
    assert meta["shared_blocks"] >= 1


def test_workflow_safety_passes_on_real_repo() -> None:
    out = io.StringIO()
    assert lint_runner.check_workflow_safety(REPO_ROOT, out) == 0


@pytest.mark.skipif(shutil.which("docdag") is None, reason="docdag not on PATH")
def test_real_repo_docdag_adr_lint() -> None:
    out = io.StringIO()
    err = io.StringIO()
    rc = adr_gate.run_adr_lint(REPO_ROOT, stdout=out, stderr=err)
    assert rc == 0, f"adr lint failed:\n{out.getvalue()}\n{err.getvalue()}"
