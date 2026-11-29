"""Agent harness self-check (H1..H8): verifies hooks, shared blocks, rules, skills, and rule ledger."""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from .common import resolve_repo_root, run_cmd, split_frontmatter

MAX_CLAUDE_MD_LINES = 200
MAX_AGENTS_MD_BYTES = 24_000
HARNESS_REL = "scripts/harness/asatsuyu-harness"
RULE_LEDGER_REL = ".agents/rules/rule-ledger.md"

VALID_HARNESS_SUBCOMMANDS: frozenset[str] = frozenset(
    {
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
    }
)

BAD_ENV_VARS: tuple[str, ...] = ("CLAUDE_TOOL_INPUT", "CLAUDE_FILE_PATHS")
REPO_SCRIPT_REF_RE = re.compile(
    r"(?:\$CLAUDE_PROJECT_DIR|\$\{CLAUDE_PROJECT_DIR\}|\$\(git rev-parse --show-toplevel\))/([^\s'\"]+)"
)
SHARED_MARKER_RE = re.compile(
    r"^\s*<!--\s*shared:([A-Za-z0-9_.-]+):(start|end)\s*-->\s*$"
)
MAX_JUDGMENT_RE = re.compile(r"^\s*max_judgment_rules\s*:\s*([+-]?\d+)\s*$")
HARNESS_CMD_RE = re.compile(
    r"(?:^|[\s`'\"(\[])(?:\./)?scripts/harness/asatsuyu-harness(?:\s+([A-Za-z0-9_-]+))?"
)
BACKTICK_RE = re.compile(r"`([^`\n]+)`")
ADR_REF_RE = re.compile(r"(?:\[\[(\d{4})\]\]|\bADR-(\d{4})\b)")
SEP_ROW_RE = re.compile(r"^\|\s*:?-{2,}")

AGY_FLAT_EVENTS: frozenset[str] = frozenset(
    {"SessionStart", "Stop", "PreInvocation", "PostInvocation"}
)
AGY_GROUPED_EVENTS: frozenset[str] = frozenset({"PreToolUse", "PostToolUse"})


@dataclass(frozen=True)
class SelfcheckFinding:
    code: str
    path: str
    message: str


def _load_json_file(
    path: Path,
    label: str,
    findings: list[SelfcheckFinding],
) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        findings.append(SelfcheckFinding("H1", label, f"failed to parse JSON: {exc}"))
        return None
    if not isinstance(raw, dict):
        findings.append(SelfcheckFinding("H1", label, "root JSON value must be an object"))
        return None
    return raw


def _check_command_refs(
    repo_root: Path,
    label: str,
    cmd: str,
    findings: list[SelfcheckFinding],
) -> None:
    for bad in BAD_ENV_VARS:
        if bad in cmd:
            findings.append(
                SelfcheckFinding("H2", label, f"uses unsupported legacy env var {bad}")
            )
    for m in REPO_SCRIPT_REF_RE.finditer(cmd):
        rel = m.group(1).rstrip(");")
        target = repo_root / rel
        if not target.is_file():
            findings.append(
                SelfcheckFinding("H2", label, f"referenced script does not exist: {rel}")
            )
        elif not os.access(target, os.X_OK):
            findings.append(
                SelfcheckFinding("H2", label, f"referenced script is not executable: {rel}")
            )


def _check_claude_or_codex_hooks(
    repo_root: Path,
    label: str,
    cfg: dict[str, Any],
    *,
    is_claude: bool,
    findings: list[SelfcheckFinding],
) -> int:
    hooks = cfg.get("hooks")
    if not isinstance(hooks, dict):
        findings.append(SelfcheckFinding("H1", label, "missing top-level `hooks` object"))
        return 0
    total = 0
    seen_commands: list[str] = []
    for event, entries in hooks.items():
        if not isinstance(entries, list):
            findings.append(SelfcheckFinding("H1", label, f"hooks.{event} must be a list"))
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                findings.append(SelfcheckFinding("H1", label, f"hooks.{event} item must be an object"))
                continue
            sub_hooks = entry.get("hooks")
            if not isinstance(sub_hooks, list):
                findings.append(SelfcheckFinding("H1", label, f"hooks.{event} item missing `hooks` list"))
                continue
            for h in sub_hooks:
                if not isinstance(h, dict):
                    continue
                cmd = h.get("command")
                if not isinstance(cmd, str) or not cmd.strip():
                    findings.append(SelfcheckFinding("H1", label, f"hooks.{event} handler missing command"))
                    continue
                total += 1
                seen_commands.append(cmd)
                _check_command_refs(repo_root, label, cmd, findings)

    joined = "\n".join(seen_commands)
    required_tokens = ["preflight --hook", "selfcheck --hook", "guard-protected", "guard-exec", "guard-adr-read", "lint-changed --hook"]
    if is_claude:
        required_tokens.append("docdag validate --touching")
    for token in required_tokens:
        if token not in joined:
            findings.append(
                SelfcheckFinding("H3", label, f"missing required hook command token: {token!r}")
            )
    return total


def _check_agy_hooks(
    repo_root: Path,
    label: str,
    cfg: dict[str, Any],
    findings: list[SelfcheckFinding],
) -> int:
    if "hooks" in cfg:
        findings.append(
            SelfcheckFinding(
                "H1",
                label,
                'Antigravity hooks.json must use named top-level hook keys, not a "hooks" wrapper',
            )
        )
        return 0
    total = 0
    seen_commands: list[str] = []
    for name, spec in sorted(cfg.items()):
        if not isinstance(spec, dict):
            findings.append(SelfcheckFinding("H1", label, f"top-level hook {name!r} must be an object"))
            continue
        if spec.get("enabled") is False:
            continue
        for event, entries in spec.items():
            if event == "enabled":
                continue
            if event in AGY_FLAT_EVENTS:
                if not isinstance(entries, list):
                    findings.append(SelfcheckFinding("H1", label, f"{name}.{event} must be a flat list"))
                    continue
                for h in entries:
                    if not isinstance(h, dict) or "hooks" in h:
                        findings.append(
                            SelfcheckFinding("H1", label, f"{name}.{event} must contain flat handler objects")
                        )
                        continue
                    cmd = h.get("command")
                    if not isinstance(cmd, str) or not cmd.strip():
                        findings.append(SelfcheckFinding("H1", label, f"{name}.{event} missing command"))
                        continue
                    total += 1
                    seen_commands.append(cmd)
                    _check_command_refs(repo_root, label, cmd, findings)
            elif event in AGY_GROUPED_EVENTS:
                if not isinstance(entries, list):
                    findings.append(SelfcheckFinding("H1", label, f"{name}.{event} must be a grouped list"))
                    continue
                for group in entries:
                    if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                        findings.append(
                            SelfcheckFinding("H1", label, f"{name}.{event} items must have {{matcher, hooks}}")
                        )
                        continue
                    for h in group["hooks"]:
                        if not isinstance(h, dict):
                            continue
                        cmd = h.get("command")
                        if not isinstance(cmd, str) or not cmd.strip():
                            findings.append(SelfcheckFinding("H1", label, f"{name}.{event} missing command"))
                            continue
                        total += 1
                        seen_commands.append(cmd)
                        _check_command_refs(repo_root, label, cmd, findings)
            else:
                findings.append(SelfcheckFinding("H1", label, f"unknown Antigravity hook event {event!r}"))

    joined = "\n".join(seen_commands)
    for sub in ("session-start", "pre-shell", "pre-adr-read", "pre-edit", "post-edit", "stop"):
        token = f"agy-hook {sub}"
        if token not in joined:
            findings.append(
                SelfcheckFinding("H3", label, f"missing required Antigravity hook: {token!r}")
            )
    return total


def _extract_shared_blocks(
    path: Path,
    label: str,
    findings: list[SelfcheckFinding],
) -> dict[str, str]:
    blocks: dict[str, str] = {}
    if not path.is_file():
        findings.append(SelfcheckFinding("H4", label, "file is missing"))
        return blocks
    current_name = ""
    buf: list[str] = []
    for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        m = SHARED_MARKER_RE.match(line)
        if m:
            name, kind = m.group(1), m.group(2)
            if kind == "start":
                if current_name:
                    findings.append(
                        SelfcheckFinding("H4", f"{label}:{idx}", f"nested shared block {name!r}")
                    )
                current_name = name
                buf = []
            else:
                if current_name != name:
                    findings.append(
                        SelfcheckFinding("H4", f"{label}:{idx}", f"mismatched shared end marker {name!r}")
                    )
                else:
                    blocks[name] = "\n".join(buf)
                current_name = ""
                buf = []
            continue
        if current_name:
            buf.append(line)
    if current_name:
        findings.append(SelfcheckFinding("H4", label, f"unclosed shared block {current_name!r}"))
    return blocks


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


def _check_rules_paths(
    repo_root: Path,
    tracked: list[str],
    findings: list[SelfcheckFinding],
) -> None:
    rules_dir = repo_root / ".claude" / "rules"
    if not rules_dir.is_dir():
        return
    # Match against tracked + working tree files (for freshly added untracked files before git add)
    candidates = set(tracked)
    for p in repo_root.rglob("*"):
        if ".git" in p.parts or "target" in p.parts or "node_modules" in p.parts:
            continue
        if p.is_file():
            candidates.add(p.relative_to(repo_root).as_posix())

    for md in sorted(rules_dir.rglob("*.md")):
        rel = md.relative_to(repo_root).as_posix()
        fm, _ = split_frontmatter(md.read_text(encoding="utf-8"))
        if not fm:
            continue
        in_paths = False
        patterns: list[str] = []
        for line in fm:
            if re.match(r"^paths\s*:", line):
                in_paths = True
                continue
            if in_paths:
                m = re.match(r"^\s*-\s+(.*)$", line)
                if m:
                    val = m.group(1).strip().strip('"').strip("'")
                    if val:
                        patterns.append(val)
                elif line.strip() and not line.strip().startswith("#"):
                    in_paths = False
        for pat in patterns:
            rx = _glob_to_regex(pat)
            if not any(rx.match(c) for c in candidates):
                findings.append(
                    SelfcheckFinding("H6", rel, f"paths glob {pat!r} matches no file in repo")
                )


def _check_skills_parity(repo_root: Path, findings: list[SelfcheckFinding]) -> None:
    claude_skills = repo_root / ".claude" / "skills"
    agents_skills = repo_root / ".agents" / "skills"
    if not claude_skills.is_dir():
        findings.append(SelfcheckFinding("H7", ".claude/skills", "directory missing"))
        return
    if not agents_skills.is_dir():
        findings.append(SelfcheckFinding("H7", ".agents/skills", "directory missing"))
        return

    c_names = {
        d.name for d in claude_skills.iterdir() if d.is_dir() and (d / "SKILL.md").is_file()
    }
    a_names = {
        d.name for d in agents_skills.iterdir() if d.is_dir() and (d / "SKILL.md").is_file()
    }
    for missing in sorted(c_names - a_names):
        findings.append(
            SelfcheckFinding("H7", f".agents/skills/{missing}", "skill exists in .claude/skills but missing in .agents/skills")
        )
    for extra in sorted(a_names - c_names):
        findings.append(
            SelfcheckFinding("H7", f".claude/skills/{extra}", "skill exists in .agents/skills but missing in .claude/skills")
        )
    for name in sorted(c_names & a_names):
        c_text = (claude_skills / name / "SKILL.md").read_text(encoding="utf-8")
        a_text = (agents_skills / name / "SKILL.md").read_text(encoding="utf-8")
        if c_text != a_text:
            findings.append(
                SelfcheckFinding("H7", f".agents/skills/{name}/SKILL.md", "SKILL.md drifted from .claude/skills copy")
            )


def _check_rule_ledger(repo_root: Path, findings: list[SelfcheckFinding]) -> None:
    ledger_path = repo_root / RULE_LEDGER_REL
    if not ledger_path.is_file():
        findings.append(SelfcheckFinding("H8", RULE_LEDGER_REL, "rule ledger file is missing"))
        return
    text = ledger_path.read_text(encoding="utf-8")
    fm, body = split_frontmatter(text)
    max_judgment: int | None = None
    if fm:
        for line in fm:
            m = MAX_JUDGMENT_RE.match(line)
            if m:
                max_judgment = int(m.group(1))
                break
    if max_judgment is None or max_judgment < 0:
        findings.append(
            SelfcheckFinding("H8", RULE_LEDGER_REL, "frontmatter must declare non-negative integer `max_judgment_rules`")
        )
        return

    adr_ids = set()
    adr_dir = repo_root / "docs" / "adr"
    if adr_dir.is_dir():
        for p in adr_dir.iterdir():
            m = re.match(r"^(\d{4})-", p.name)
            if m:
                adr_ids.add(m.group(1))

    header_found = False
    judgment_count = 0
    row_count = 0
    for line_no, line in enumerate(body.splitlines(), start=1):
        s = line.strip()
        if not s.startswith("|"):
            continue
        if SEP_ROW_RE.match(s):
            continue
        cols = [
            c.replace(r"\|", "|").strip()
            for c in re.split(r"(?<!\\)\|", s.strip("|"))
        ]
        if not header_found:
            if cols != ["ID", "規則", "強制手段", "由来"]:
                findings.append(
                    SelfcheckFinding("H8", RULE_LEDGER_REL, f"unexpected table headers: {cols}")
                )
            header_found = True
            continue
        if len(cols) != 4:
            findings.append(
                SelfcheckFinding("H8", f"{RULE_LEDGER_REL}:{line_no}", f"expected 4 columns, got {len(cols)}")
            )
            continue
        row_count += 1
        row_id, _rule, enforcement, origin = cols

        # Validate ADR references in origin
        for m in ADR_REF_RE.finditer(origin):
            ref_id = m.group(1) or m.group(2)
            if ref_id and ref_id not in adr_ids:
                findings.append(
                    SelfcheckFinding("H8", RULE_LEDGER_REL, f"{row_id}: unknown ADR reference {ref_id}")
                )

        if enforcement.startswith("判断"):
            judgment_count += 1
            continue

        # Non-judgment row must cite at least one valid mechanical check
        valid_ref = False
        for m in HARNESS_CMD_RE.finditer(enforcement):
            sub = m.group(1)
            if sub and sub in VALID_HARNESS_SUBCOMMANDS:
                valid_ref = True
            elif sub:
                findings.append(
                    SelfcheckFinding("H8", RULE_LEDGER_REL, f"{row_id}: unknown harness subcommand {sub!r}")
                )
        for bt in BACKTICK_RE.findall(enforcement):
            token = bt.strip().split()[0]
            if token.startswith("./"):
                token = token[2:]
            if "/" in token and (repo_root / token).exists():
                valid_ref = True
            elif token in ("docdag", "cargo"):
                valid_ref = True
        if not valid_ref:
            findings.append(
                SelfcheckFinding(
                    "H8",
                    RULE_LEDGER_REL,
                    f"{row_id}: non-judgment rule must reference an existing script/harness command",
                )
            )

    if row_count == 0:
        findings.append(SelfcheckFinding("H8", RULE_LEDGER_REL, "rule ledger has no rows"))
    if judgment_count != max_judgment:
        findings.append(
            SelfcheckFinding(
                "H8",
                RULE_LEDGER_REL,
                f"judgment rule count ({judgment_count}) != max_judgment_rules ({max_judgment}); "
                "ratchet max_judgment_rules down when mechanizing a rule, and never add new judgment rules without approval",
            )
        )


def run_selfcheck(
    repo_root: Path,
    *,
    env: dict[str, str] | None = None,
) -> tuple[list[SelfcheckFinding], dict[str, Any]]:
    eff_env = dict(os.environ) if env is None else dict(env)
    findings: list[SelfcheckFinding] = []

    tracked_res = run_cmd(["git", "-C", str(repo_root), "ls-files", "-z"], env=eff_env)
    tracked = [x for x in tracked_res.stdout.split("\x00") if x] if tracked_res.returncode == 0 else []

    # H1..H3: 3-agent hooks
    claude_path = repo_root / ".claude" / "settings.json"
    codex_path = repo_root / ".codex" / "hooks.json"
    agy_path = repo_root / ".agents" / "hooks.json"

    claude_hooks = 0
    if claude_path.is_file():
        cfg = _load_json_file(claude_path, ".claude/settings.json", findings)
        if cfg is not None:
            claude_hooks = _check_claude_or_codex_hooks(
                repo_root, ".claude/settings.json", cfg, is_claude=True, findings=findings
            )
    else:
        findings.append(SelfcheckFinding("H1", ".claude/settings.json", "file is missing"))

    codex_hooks = 0
    if codex_path.is_file():
        cfg = _load_json_file(codex_path, ".codex/hooks.json", findings)
        if cfg is not None:
            codex_hooks = _check_claude_or_codex_hooks(
                repo_root, ".codex/hooks.json", cfg, is_claude=False, findings=findings
            )
    else:
        findings.append(SelfcheckFinding("H1", ".codex/hooks.json", "file is missing"))

    agy_hooks = 0
    if agy_path.is_file():
        cfg = _load_json_file(agy_path, ".agents/hooks.json", findings)
        if cfg is not None:
            agy_hooks = _check_agy_hooks(repo_root, ".agents/hooks.json", cfg, findings)
    else:
        findings.append(SelfcheckFinding("H1", ".agents/hooks.json", "file is missing"))

    # H4: Shared blocks between CLAUDE.md and AGENTS.md
    claude_blocks = _extract_shared_blocks(repo_root / "CLAUDE.md", "CLAUDE.md", findings)
    agents_blocks = _extract_shared_blocks(repo_root / "AGENTS.md", "AGENTS.md", findings)
    all_keys = sorted(set(claude_blocks) | set(agents_blocks))
    if not all_keys:
        findings.append(
            SelfcheckFinding("H4", "CLAUDE.md", "no <!-- shared:... --> blocks found between CLAUDE.md and AGENTS.md")
        )
    for key in all_keys:
        if key not in claude_blocks:
            findings.append(SelfcheckFinding("H4", "CLAUDE.md", f"missing shared block {key!r}"))
        elif key not in agents_blocks:
            findings.append(SelfcheckFinding("H4", "AGENTS.md", f"missing shared block {key!r}"))
        elif claude_blocks[key] != agents_blocks[key]:
            findings.append(
                SelfcheckFinding("H4", "AGENTS.md", f"shared block {key!r} differs from CLAUDE.md")
            )

    # H5: Doc size budgets
    claude_md = repo_root / "CLAUDE.md"
    if claude_md.is_file():
        line_count = len(claude_md.read_text(encoding="utf-8").splitlines())
        if line_count > MAX_CLAUDE_MD_LINES:
            findings.append(
                SelfcheckFinding("H5", "CLAUDE.md", f"{line_count} lines exceeds budget of {MAX_CLAUDE_MD_LINES}")
            )
    agents_md = repo_root / "AGENTS.md"
    if agents_md.is_file():
        byte_size = agents_md.stat().st_size
        if byte_size > MAX_AGENTS_MD_BYTES:
            findings.append(
                SelfcheckFinding("H5", "AGENTS.md", f"{byte_size} bytes exceeds Antigravity cap of {MAX_AGENTS_MD_BYTES}")
            )

    # H6: Path-scoped rules match real files
    _check_rules_paths(repo_root, tracked, findings)

    # H7: Skills parity across .claude/skills and .agents/skills
    _check_skills_parity(repo_root, findings)

    # H8: Rule ledger integrity
    _check_rule_ledger(repo_root, findings)

    meta = {
        "claude_hooks": claude_hooks,
        "codex_hooks": codex_hooks,
        "agy_hooks": agy_hooks,
        "shared_blocks": len(all_keys),
    }
    return findings, meta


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

    root_arg = ""
    hook = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-h", "--help"):
            out.write("usage: asatsuyu-harness selfcheck [--root DIR] [--hook]\n")
            return 0
        if arg == "--hook":
            hook = True
            i += 1
        elif arg == "--root" and i + 1 < len(args):
            root_arg = args[i + 1]
            i += 2
        else:
            err.write(f"error: unknown argument {arg!r}\n")
            return 2

    repo_root = Path(root_arg).resolve() if root_arg else resolve_repo_root(cwd, env=env)
    findings, meta = run_selfcheck(repo_root, env=env)

    if hook:
        if findings:
            codes = ", ".join(sorted({f.code for f in findings}))
            out.write(
                f"agent_harness_selfcheck_FAILED: {len(findings)} finding(s) ({codes}); run ./scripts/harness/asatsuyu-harness selfcheck\n"
            )
        else:
            out.write(
                f"agent_harness_selfcheck: OK (claude_hooks={meta['claude_hooks']}, codex_hooks={meta['codex_hooks']}, agy_hooks={meta['agy_hooks']}, shared_blocks={meta['shared_blocks']})\n"
            )
        return 0

    if findings:
        for f in findings:
            out.write(f"{f.code} {f.path}: {f.message}\n")
        return 1
    out.write(
        f"agent_harness_selfcheck: OK (claude_hooks={meta['claude_hooks']}, codex_hooks={meta['codex_hooks']}, agy_hooks={meta['agy_hooks']}, shared_blocks={meta['shared_blocks']})\n"
    )
    return 0
