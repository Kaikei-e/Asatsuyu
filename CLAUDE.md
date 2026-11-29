# Asatsuyu

## WHAT

Asatsuyu は **Python 3.12+ ソースコードにコンパイルする静的型付き関数型言語**（Rust 実装）。5 段パイプライン、9 クレートの一方向依存（`./scripts/harness/asatsuyu-harness crate-deps` で機械検証）。

```
Source (.asty) → asatsuyu-lexer (logos) → asatsuyu-parser (rowan CST + format)
  → asatsuyu-ast → asatsuyu-hir (名前解決・脱糖・FFI・純粋性) → asatsuyu-ty (HM・網羅性・THIR)
  → asatsuyu-backend-python (Python 3.12+) → asatsuyu-cli (check/build/run/fmt/new/lock/lsp/verify-ffi)
```

- `asatsuyu-syntax` — 全クレート共有の最下層（SyntaxKind, Span, Diagnostic）。外部依存ゼロ
- `asatsuyu-runtime-python` — Checked FFI 用の PyO3 ランタイム境界層（コンパイラクレートとは独立）
- 配置: `asatsuyu/`（Cargo workspace・examples・fixtures・`vendor/typeshed`）、`docs/`、`editors/vscode/`、`tests/`、`scripts/`（`harness/`・`lint/`・`check_docs_sync.py`）、`Makefile`

## WHY

- **憲章が唯一の上位権威** — `docs/concepts/principles.md`。解釈・改訂は `docs/adr/` に記録し憲章本文を同じ変更で直す。
- **評価軸の順序は固定** — 型エラーメッセージの質 → 生成コードの可読性 → Python 資産の低摩擦利用。速度は評価軸ではない。
- **縦に薄く貫通 & 透明な出力** — 細い機能を `.asty` → 生成 `.py` → 実行まで通し、生成 Python の可読性・追跡性を守る。

## HOW

Rust ワークスペースは `asatsuyu/` 配下。`make`・`scripts/` はリポジトリルートから実行する。

```bash
cd asatsuyu && cargo fmt --all && cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace
cd asatsuyu && cargo run -q -p asatsuyu-cli -- run examples/hello.asty
./scripts/lint/run.sh <target>     # rust | python | adr | docs | harness | workflow-safety | repo | all
make docs-sync | adr | harness | dev | pytest | verify-ffi | package-install | ci | release-gate
cd editors/vscode && pnpm run check-types && pnpm test
```

- **Snapshots (`insta`)**: CI は `INSTA_UPDATE=no`。`cd asatsuyu && cargo insta pending-snapshots` で確認し、エージェントは `*.snap.new` を Read で確認してから `cargo insta accept`（対話 UI の `review` は使わない）。
- **DocDag & Agent Harness (`docdag` / `scripts/harness/asatsuyu-harness`)**:
  - 探索はディレクトリ走査ではなくグラフ参照: `docdag prime`、`docdag context <id> --depth 2 --budget 1500`、`docdag query --binding --fields id,title,status,affected_crates`、`./scripts/harness/asatsuyu-harness preflight --crate <crate>`。
  - 2 段階 ADR ライフサイクル（`asatsuyu-adr-writer`）: 本番編集前に `docdag new "<title>" --dry-run --format json` → `docs/adr/template.md` から `status: proposed` 起票 → `docdag validate --touching <path>`。テスト通過後に `status: accepted` へ昇格（置換時は同一コミットで `supersedes:` と旧 ADR `status: superseded`）。検証は `./scripts/lint/run.sh adr` / `harness`。

## Critical Rules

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

## Skills

ユーザスコープと衝突する場合はこの表を優先する（`.claude/skills/` と `.agents/skills/` で同一同期）。

| フレーズ / 状況 | 呼ぶスキル |
|---|---|
| 本番編集前の ADR 確認・`ADR PREFLIGHT BLOCKED` 解除 | `adr-preflight` |
| 「ADR書いて」「ADR起票して」「ADR確定して」「設計判断を記録して」 | `asatsuyu-adr-writer` |
| 「過去の ADR 確認して」「設計前の文脈集めて」 | `plan-context-loader` |
| 「計画立てて」「スライス切って」「次に何をやるべきか」 | `asatsuyu-slice-planner` + Plan agent |
| 「この設計を詰めて」「憲章/ADR と矛盾してないか見て」 | `grill-with-docs` |
| 「TDDで」「失敗テストから」 | `tdd-workflow` |
| 「セキュリティレビュー」「脆弱性チェック」「OWASP」 | `security-auditor` |
| 「公式ドキュメント確認して」「調べて」「リサーチして」 | `web-researcher` |
| 「ポストモーテム書いて」 | `postmortem-writer`（ユーザスコープ） |
| emitter 変更・生成 Python snapshot 変化 | `asatsuyu-emitter-review` |
| `asatsuyu/crates/**/*.rs` を書く・直す | `asatsuyu-compiler-dev`, `bp-rust` |
| 長いセッションで前提がずれた | `/reload`（手動） |

## Antigravity MCP delegation

`.mcp.json`（gitignore 済み）が `antigravity`（`agy-orch-mcp`）を登録。ワーカー規約は `AGENTS.md`。

- `antigravity_run` は既定 `mode: "plan"` / `autonomy: "safe"`（変更指示時のみ `accept-edits`）。`workspace` はルート絶対パス。パケットは GOAL / SCOPE / CONSTRAINTS / HANDOFF を 15 分以内で切る。
- ワーカーには 1 コール 1 単純コマンド（`cargo test --manifest-path asatsuyu/Cargo.toml --workspace` 等、`cd … &&` 禁止）。並列調査は複数 `antigravity_run`、並列コード変更は clean tree で `antigravity_batch` + `antigravity_fetch`。
- フォローアップ・`TIMEOUT`（`resumable: true`）は `antigravity_continue`、`BUSY` は `queue_timeout_seconds` で待つ。`model` / `effort` は渡さず再帰委譲禁止。
- ワーカーの散文を信用せず `verified_outputs` と `git diff` を検証し、fmt → clippy → test は自分で回し直す。

## Things That Will Bite You & Conventions

- **clippy pedantic**: `clippy::all` + `clippy::pedantic` が warn（allow は `module_name_repetitions` / `missing_panics_doc` / `missing_errors_doc` / `assert_is_empty` のみ）。CI は `RUSTFLAGS=-D warnings` で警告失敗。
- **単一 `SyntaxKind` enum / 不変 IR / 識別子**: `#[repr(u16)] SyntaxKind`（`__LAST` 末尾維持）、AST/HIR/THIR は不変（HIR は `la-arena`）、識別子は `smol_str::SmolStr`、Visibility は `pub(crate)` 既定、edition `2024`、診断は `Vec<Diagnostic>` → CLI で `miette` 表示。
- **Python テスト & docs-sync**: `make pytest` は `make dev`（PyO3 wheel）前提、`make verify-ffi` は pyright/mypy 使用。`make docs-sync` は snapshot 数下限を監視。
- **言語設計前提**: ADT（Gleam 風）/ Record（Go 風）/ `Option`・`Result`（例外は Python 境界のみ）/ `let mut`（ローカル限定）/ `|>`（HIR までに脱糖）/ `pure fn`（HIR 不動点、型に載せない [[0002]]、type-and-effect 永久 Non-Goal [[0001]]）/ `async`/`await`/`Task(T)` 実装済み / FFI は `FfiTrustLevel::{Unsafe, Checked, Verified}`（`PyOpaque` は `Unsafe` の値表現）/ Python 3.12+ ソース生成固定。

## References

- @docs/concepts/principles.md — 言語憲章（**唯一の上位権威**） / @docs/best_practices/rust.md — Rust 実装規約
- `docs/adr/` — 設計判断（`docdag.yaml` 管理、`docdag` 経由で参照） / `docs/architecture.md`（大ファイル、必要時のみ）
- `docs/roadmap.md` / `docs/grammar.md`（凍結） / `docs/concepts/ffi_conformance.md` / `docs/guides/ffi.md` / `docs/release-checklist.md`
- `AGENTS.md` / `.agents/rules/rule-ledger.md` — 委譲先ワーカー向けプレイブックと機械強制ルール台帳
