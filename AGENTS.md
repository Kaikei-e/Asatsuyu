# AGENTS Playbook — Asatsuyu

Guardrails for AI coding agents working in this repository — including delegated workers
(Antigravity CLI via `agy-orch-mcp`, Codex) that do not load `CLAUDE.md` automatically.
Root `CLAUDE.md` stays the canonical project context; shared critical rules below are
verified byte-for-byte against `CLAUDE.md` by `./scripts/harness/asatsuyu-harness selfcheck`.

## Mission & Scope

- Asatsuyu is a statically typed functional language that compiles to Python 3.12+ source. The compiler is written in Rust.
- The language charter, `docs/concepts/principles.md`, is the single top-level authority. A change that contradicts it is rejected, however attractive. Decisions that interpret or revise it live in `docs/adr/` (managed by `docdag.yaml`).
- Enforce mechanical guardrails consistently across Claude Code (`.claude/settings.json`), Antigravity (`.agents/hooks.json`), and Codex (`.codex/hooks.json`).
- `docs/research/` is git-ignored exploration, not a contract. Do not cite its vocabulary as current specification.

## Baseline Workflow for Agents

1. **Confirm context** — Read this playbook, relevant binding ADRs via `docdag` (`docdag prime`, `docdag context <id>`), and crate conventions.
2. **Plan & draft ADR** — Before editing production code, check binding ADRs for the target crate(s) (`./scripts/harness/asatsuyu-harness preflight --crate <crate>`) and draft `docs/adr/NNNN-<slug>.md` (`status: proposed`) from `docs/adr/template.md` (`docs/**`, `docdag.yaml`, and tests/fixtures/snapshots are exempt).
3. **Implement surgically** — Follow the 9-crate unidirectional pipeline and `docs/best_practices/rust.md`. Write/update tests alongside changes.
4. **Verify & finalize ADR** — Run fmt → clippy (`-D warnings`) → workspace tests → `./scripts/lint/run.sh <target>`. Once tests pass, promote the drafted ADR (`proposed` → `accepted`) and run `./scripts/lint/run.sh adr`.
5. **Communicate** — Follow the Handoff Checklist below. Never push or open PRs autonomously.

## Repository Map

- `asatsuyu/` — the Cargo workspace. All Rust code lives under `asatsuyu/crates/`.
  - `asatsuyu-syntax` — shared definitions (`SyntaxKind`, `Span`, `Diagnostic`). Zero external dependencies.
  - `asatsuyu-lexer` → `asatsuyu-parser` (lossless CST on rowan, formatter in `format/`) → `asatsuyu-ast` → `asatsuyu-hir` (name resolution, desugaring, FFI, purity) → `asatsuyu-ty` (Hindley-Milner, exhaustiveness, THIR) → `asatsuyu-backend-python` → `asatsuyu-cli` (subcommands and the LSP server in `lsp/`).
  - `asatsuyu-runtime-python` — PyO3 boundary layer for Checked FFI, independent of the compiler crates.
  - `examples/`, `fixtures/projects/`, `vendor/typeshed/` — sample sources, executable fixture projects, bundled upstream stubs.
- `docs/` — charter (`docs/concepts/principles.md`), ADRs (`docs/adr/`), Rust best practices, architecture, roadmap, grammar, FFI guides.
- `editors/vscode/` — VS Code extension (TypeScript, pnpm, esbuild).
- `tests/` — pytest suite for the runtime, FFI, and agent harness (`tests/test_harness.py`).
- `scripts/` — stdlib-only Python agent harness (`scripts/harness/asatsuyu-harness`), canonical lint entry (`scripts/lint/run.sh`), docs-sync, and FFI verification.

## Commands

The Cargo workspace is **not** at the repository root. For delegated workers, run one simple command per call without chaining `cd … &&` — pass `--manifest-path asatsuyu/Cargo.toml` from the repository root:

```bash
cargo fmt --all --manifest-path asatsuyu/Cargo.toml -- --check
cargo clippy --manifest-path asatsuyu/Cargo.toml --workspace --all-targets -- -D warnings
cargo test --manifest-path asatsuyu/Cargo.toml --workspace
cargo test --manifest-path asatsuyu/Cargo.toml -p asatsuyu-parser
cargo run -q --manifest-path asatsuyu/Cargo.toml -p asatsuyu-cli -- check asatsuyu/examples/hello.asty
python3 scripts/check_docs_sync.py
```

Canonical lint gate, DocDag, and harness commands (run from repository root):

```bash
./scripts/lint/run.sh <target>     # rust | python | adr | docs | harness | workflow-safety | repo | all
./scripts/lint/run.sh --list
docdag prime
docdag query --binding --fields id,title,status,affected_crates
docdag context <id> --depth 2 --budget 1500
docdag validate --touching <path>
./scripts/harness/asatsuyu-harness selfcheck
./scripts/harness/asatsuyu-harness crate-deps
./scripts/harness/asatsuyu-harness hygiene
./scripts/harness/asatsuyu-harness preflight <paths>
pytest tests/test_harness.py -v
```

- Snapshot tests use `insta`. CI runs with `INSTA_UPDATE=no`, so a pending snapshot fails the build. Read every `*.snap.new` before running `cargo insta accept`; `cargo insta review` is interactive and will hang a headless session.
- Full Python tests (`pytest tests/`) need the PyO3 runtime installed into the active virtualenv first (`maturin develop` in `asatsuyu/crates/asatsuyu-runtime-python`).
- VS Code extension: `pnpm run check-types` and `pnpm test` inside `editors/vscode/`.

## Critical Rules

These rules are synchronized byte-for-byte with root `CLAUDE.md`; `./scripts/harness/asatsuyu-harness selfcheck` fails if the two copies diverge.

<!-- shared:critical-rules:start -->
1. **IMPORTANT: ADR First** — 本番コード編集前に binding ADR を確認し、`docs/adr/NNNN-<slug>.md`（`status: proposed`）を起票・検証してから編集し、テスト通過後に `accepted` へ昇格する（`docs/**`・`docdag.yaml`・テスト/fixture/snapshot は免除、`asatsuyu-harness preflight` が強制、[[0003]]）。
2. **IMPORTANT: 完了前に fmt → clippy → test** — 実装完了前に `cargo fmt --all --check` → `cargo clippy --workspace --all-targets -- -D warnings` → `cargo test --workspace` をこの順で通す。診断コード・FFI 分類・fixture・CLI フラグ・`docs/` を触れたら `make docs-sync`（`./scripts/lint/run.sh repo`）も通す。
3. **IMPORTANT: 憲章が唯一の上位権威** — `docs/concepts/principles.md` に反する変更はしない。解釈を変えるなら実装より先に ADR で記録し憲章本文も同時改訂する。`docs/research/` は契約ではなく現行仕様として引用しない。
4. **IMPORTANT: ユーザ入力で panic しない / ロスレス CST 維持** — `.asty` / `.pyi` / `asatsuyu.toml` 由来の失敗は `Diagnostic` に載せ、パーサはリカバリする。空白・コメント・改行はすべて trivia トークンとして保持する。
5. **IMPORTANT: 9 クレート一方向パイプライン維持** — 新クレート・新依存の追加は先にユーザ承認を得る。逆依存・`asatsuyu-runtime-python` のコンパイラ混入・ライブラリクレートでの `println!`/`eprintln!`/`std::process::exit` は禁止（`asatsuyu-harness crate-deps`）。
6. **IMPORTANT: `unsafe` 禁止・lint を黙らせない** — ワークスペース全体で `unsafe_code = "deny"`（例外は `asatsuyu-runtime-python` と `asatsuyu-syntax/src/syntax_kind.rs` の `// SAFETY:` 付きのみ）。無断の `#[allow(...)]` や `#[ignore]` は禁止。
7. **snapshot は読んでから accept / 生成 Python を手編集しない** — `*.snap.new` を Read で確認してから `cargo insta accept` し、保留スナップショットを残さない。生成 Python の不具合は常にコンパイラ側で直す。
8. **No bulk unsafe autofix / No push** — `cargo fix` / `cargo clippy --fix` / `ruff --unsafe-fixes` および `git push` / `gh pr create` 等のリモート変更は禁止（`asatsuyu-harness guard-exec`）。
9. **Protect secrets & vendored stubs** — `.git/**`・`.env*`・`*.key`・`*.pem`・`secrets/`・`asatsuyu/vendor/typeshed/**` は直接編集禁止（`asatsuyu-harness guard-protected`）。
10. **Working directory & frozen grammar** — Cargo workspace は `asatsuyu/` 配下（ルートからは `--manifest-path asatsuyu/Cargo.toml`）。`docs/grammar.md` は凍結済みで、構文変更には合意とフォーマッタ・LSP・VS Code 拡張への波及確認が要る。
<!-- shared:critical-rules:end -->

- **No issue numbers or phase names in code, comments or docstrings.** Commit messages, code comments and docstrings are in English.

## ADR Preflight, Crate Boundaries & Rule Ledger

- **ADR Preflight**: Workflow, exemptions, and hook wiring live in `.agents/skills/adr-preflight/SKILL.md` (mirrored in `.claude/skills/adr-preflight/SKILL.md`). `asatsuyu-harness preflight` blocks production edits across Claude Code, Antigravity, and Codex until `docdag validate` passes and a valid new/updated `docs/adr/NNNN-<slug>.md` exists (`docs/**`, `docdag.yaml`, and tests/fixtures/snapshots exempt; emergency kill switch `ASATSUYU_ADR_PREFLIGHT=disabled`).
- **Crate Boundaries**: Run `./scripts/harness/asatsuyu-harness crate-deps` after editing any `Cargo.toml` or Rust crate source.
- **Rule Ledger (CHECK-07)**: Every rule is mapped to its mechanical check (or marked `判断`) in [`.agents/rules/rule-ledger.md`](.agents/rules/rule-ledger.md); `selfcheck` (H8) verifies all citations and enforces a monotonic `max_judgment_rules` ratchet.

## Conventions Worth Reading

- `docs/best_practices/rust.md` — Rust implementation rules (visibility, errors vs diagnostics, ownership, output policy).
- `.claude/skills/asatsuyu-compiler-dev/SKILL.md` — compiler design rules (stage responsibilities, parser recovery, diagnostics, tests).
- `.claude/skills/tdd-workflow/SKILL.md` — which test harness to write first for each kind of change.
- `docs/architecture.md` — crate layout and data flow. Large; read only the section you need.

## Git & Delegation Policy

- Never run `git push`, `gh pr create`, `gh pr merge`, `gh workflow run`, `gh run rerun` or `gh run cancel`. Report that the work is ready instead.
- Commit only when the task says so. Do not commit per step; the one exception is test-first work, where the failing tests and the implementation go in two separate commits. Never use `--no-verify` or skip signing.
- **Host orchestrator** (Claude Code, Codex): decomposes work into task packets sized for a resumable turn of at most 15 minutes, then reviews `git diff` and the machine-extracted `verified_outputs` ledger rather than the worker's prose.
- **Worker** (Antigravity CLI): explores, edits and tests directly inside the workspace it was given. **No recursive delegation** — never invoke `agy-orch-mcp` or delegate back to the host.
- A task packet states the **goal**, **file scope**, **constraints and acceptance commands**, and **expected handoff**. When a command is denied, do not look for a workaround; report the denied command and why it was needed.

## Handoff Checklist

- Files changed, with the reason for each.
- Commands run and their results — fmt, clippy, tests, `./scripts/lint/run.sh repo`, and `./scripts/lint/run.sh adr` when applicable.
- Pending snapshots (`cargo insta pending-snapshots`): none, or each one listed with what changed.
- Drafted ADR promoted to `status: accepted` (when tests pass) and worktree hygiene clean (`./scripts/harness/asatsuyu-harness hygiene`).
- Anything skipped, blocked or left undecided, stated plainly.
