---
max_judgment_rules: 3
---

# Rule Ledger (CHECK-07)

This ledger pairs every operational and engineering rule in `CLAUDE.md`, `AGENTS.md`, and `.claude/rules/` with its concrete mechanical enforcement mechanism (or marks it as `判断` when human/agent judgment is still required).

`./scripts/harness/asatsuyu-harness selfcheck` (check **H8**) verifies that:
- Every non-`判断` row references an existing repository script, `scripts/harness/asatsuyu-harness <subcommand>`, or standard toolchain command (`docdag` / `cargo`).
- Every `[[NNNN]]` / `ADR-NNNN` reference in `由来` exists in `docs/adr/`.
- The number of `判断` rows equals `max_judgment_rules` monotonically: adding new `判断` rules is blocked, and mechanizing a rule requires lowering `max_judgment_rules` in the same commit.

| ID | 規則 | 強制手段 | 由来 |
|---|---|---|---|
| R-01 | `.git/**`・`.env*`・`*.key`・`*.pem`・`secrets/`・`asatsuyu/vendor/typeshed/**` を直接編集しない | `scripts/harness/asatsuyu-harness guard-protected` | CLAUDE.md / AGENTS.md / [[0003]] |
| R-02 | `git push` / `gh pr create` 等のリモート変更および破壊的一括自動修正（`cargo fix`, `cargo clippy --fix`, `ruff --unsafe-fixes`）を実行しない | `scripts/harness/asatsuyu-harness guard-exec` | CLAUDE.md / AGENTS.md / [[0003]] |
| R-03 | 本番コード編集前に binding ADR を確認し検証済み `docs/adr/NNNN-<slug>.md`（`proposed` → テスト通過後 `accepted`）を起票する（`docs/**`・`docdag.yaml`・テスト/fixture/snapshot のみ免除）。ADR 参照時は `docdag` を使い、確定済み ADR は追記専用 | `scripts/harness/asatsuyu-harness preflight`, `scripts/harness/asatsuyu-harness guard-adr-read`, `scripts/harness/asatsuyu-harness adr-gate`, `scripts/lint/adr.sh` | CLAUDE.md / AGENTS.md / [[0003]] |
| R-04 | 9 クレート一方向パイプライン、`asatsuyu-syntax` 外部依存ゼロ、`asatsuyu-runtime-python` 分離、`unsafe_code = "deny"`、ライブラリクレートでの `println!`/`eprintln!`/`std::process::exit` 禁止を遵守する | `scripts/harness/asatsuyu-harness crate-deps` | CLAUDE.md / docs/best_practices/rust.md / [[0003]] |
| R-05 | 追跡ファイルの 0 バイト破壊、未許可の 0 バイト未追跡ファイル、および野良ネイティブバイナリ成果物の残留を禁止する | `scripts/harness/asatsuyu-harness hygiene` | AGENTS.md / [[0003]] |
| R-06 | `CLAUDE.md` と `AGENTS.md` の共有ブロック整合・3 環境フック構成・文書サイズ上限・スキル同期・ルール台帳を維持する | `scripts/harness/asatsuyu-harness selfcheck` | CLAUDE.md / AGENTS.md / [[0003]] |
| R-07 | Rust コードの書式（`cargo fmt --check`）と `clippy::pedantic`（`-D warnings`）を常に通過させる | `scripts/lint/run.sh`, `cargo` | CLAUDE.md / docs/best_practices/rust.md |
| R-08 | DiagnosticCode 範囲・FFI Verified/Checked 分類・fixture README・スナップショット下限・CLI FFI フラグ文書を実装と同期させる | `scripts/check_docs_sync.py` | docs/concepts/ffi_conformance.md |
| R-09 | CI ワークフローでの昇格トリガ（`pull_request_target` / `workflow_run`）および理由コメント無しの失敗握りつぶし（`continue-on-error: true` や `\|\| true` 等）を禁止する | `scripts/lint/run.sh` | .claude/rules/ci-workflows.md / [[0003]] |
| R-10 | 変更された Rust / Python / ADR / ハーネスファイルの検証違反を残したままエージェント作業を終了しない | `scripts/harness/asatsuyu-harness lint-changed`, `scripts/harness/asatsuyu-harness agy-hook` | AGENTS.md / [[0003]] |
| R-11 | 言語憲章（`docs/concepts/principles.md`）を唯一の上位権威とし、効果システムを永久 Non-Goal として `Ty::Function` に効果スロットを持たせず、純粋性は呼び出しグラフ不動点 + opt-in `pure` で扱う | 判断（設計・レビューで確認） | docs/concepts/principles.md / [[0001]] / [[0002]] |
| R-12 | ロスレス CST（空白・コメント trivia 保持）と不変 IR（AST/HIR/THIR）を維持し、`docs/research/` を現行仕様として引用しない | 判断（設計・コードレビューで確認） | CLAUDE.md / docs/best_practices/rust.md |
| R-13 | 新規テストケースや出力変更時の `insta` スナップショット差分は内容確認のうえ承認する | 判断（スナップショットレビューで確認） | CLAUDE.md |
