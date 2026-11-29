---
title: DocDag による ADR グラフ検証と 3 環境対応のエージェントハーネスを導入する
date: 2026-11-29
status: accepted
tags: [architecture, tooling, harness, docs, ci-cd]
affected_crates: [scripts, docs, ci, repo-wide]
---
# 0003: DocDag による ADR グラフ検証と 3 環境対応のエージェントハーネスを導入する

- ステータス: 採用
- 日付: 2026-11-29

## コンテキスト

Asatsuyu は 9 クレートの一方向パイプライン（`syntax → lexer → parser → ast → hir → ty → backend-python → cli`、および独立した `asatsuyu-runtime-python`）と Python 3.12+ 向け FFI 適合ゲートを持つコンパイラである。設計判断は `docs/adr/` に記録し、`docs/concepts/principles.md` を唯一の上位権威として運用している。

しかし現状では以下の構造的ギャップがあった。

1. `docs/adr/` の既存 ADR（[[0001]]・[[0002]]）に YAML frontmatter が無く、`docdag` が binding ADR や `depends-on` 辺を認識できない（`2 docs, 0 binding`）。
2. 本番コード変更前に現行の確定決定（binding ADR）を確認し、ADR を先行起票する機械的ゲートが存在しない。
3. クレート依存方向（逆依存禁止・`asatsuyu-runtime-python` の分離・ライブラリクレートでの `println!`/`eprintln!`/`std::process::exit` 禁止・`unsafe_code = "deny"`）や作業ツリー衛生（0 バイト破壊・野良バイナリ残留）が文書規約に留まり、エージェント編集時の自動検査が無かった。
4. エージェント設定が gitignore された `.claude/settings.json` に閉じており、Claude Code・Antigravity（`.agents/`）・Codex（`.codex/`）間で一貫したガードレールと `CLAUDE.md` / `AGENTS.md` の同期検証が無かった。

## 決定

以下の構成で DocDag とエージェントハーネスをリポジトリに導入する。

1. **DocDag 厳格設定（`docdag.yaml` + `docs/adr/template.md`）**:
   - 現行の `docs/adr/`・4 桁 `{id}-{slug}.md`・日本語 5 見出し（`コンテキスト` / `決定` / `言語憲章との関係` / `検討した代替案` / `影響・結果`）を維持する。
   - `acyclic_union: true`、`references.dangling: error`、`structural` 厳格化、`affected_crates` / `tags` 語彙検査、`status_drift` / `superseded_orphan` / `accepted_depends_on_withdrawn` 規則を強制する。
   - 既存 ADR（[[0001]]・[[0002]]）に YAML frontmatter を付与し、[[0002]] から [[0001]] への `depends-on` 辺をグラフ化する。
2. **Python 3 標準ライブラリ実装のハーネス CLI（`scripts/harness/`）**:
   - 外部依存ゼロ・ビルド不要の Python 3 パッケージ（エントリポイント `scripts/harness/asatsuyu-harness`）として実装し、`pytest` で単体・結合テストを回せる構成にする。
   - サブコマンド: `preflight`（厳格 ADR 先行ゲート、`docs/**`・`docdag.yaml`・テスト/fixture/snapshot 免除、`ASATSUYU_ADR_PREFLIGHT=disabled` 緊急停止）、`guard-protected`、`guard-exec`、`guard-adr-read`、`adr-gate`、`crate-deps`、`hygiene`、`selfcheck`、`lint-changed`、`agy-hook`、`lint`。
   - 統一リント入口 `scripts/lint/run.sh <target>`（`rust` / `python` / `adr` / `docs` / `harness` / `workflow-safety` / `repo` / `all`）を整備する。
3. **3 環境フック配線と同期検証**:
   - Claude Code（`.claude/settings.json`）、Antigravity（`.agents/hooks.json`）、Codex（`.codex/hooks.json`）をすべて git 追跡し、同一の `asatsuyu-harness` ゲートを接続する。
   - `CLAUDE.md` と `AGENTS.md` の共有ブロック（`<!-- shared:... -->`）および `.agents/rules/rule-ledger.md`（CHECK-07、判断ルール数ラチェット）を `selfcheck` で機械検証する。
   - `.claude/skills/` および `.agents/skills/` に `adr-preflight`・`asatsuyu-adr-writer`・`plan-context-loader`・`grill-with-docs` を配置する。
4. **CI ワークフロー追加**:
   - `.github/workflows/adr-graph.yml`（`docdag validate --immutable-since`・`adr-gate`・`docdag lint --strict`）および `.github/workflows/harness-lint.yml`（`selfcheck`・`crate-deps`・`hygiene`・`pytest tests/test_harness.py`）を追加する。

## 言語憲章との関係

`docs/concepts/principles.md` §0 は「この憲章を唯一の上位権威とし、解釈・改訂の判断は `docs/adr/` に残す」と定めている。本決定はその ADR 運用と `docs/best_practices/rust.md` のクレート境界規約を機械的に検証可能にするものであり、言語仕様や MVP 評価軸（§2）には影響しない。憲章本文の改訂は不要。

## 検討した代替案

**`docs/ADR/NNNNNN.md`（大文字・6 桁・英語見出し）へ移行する。** 却下。既存の [[0001]]・[[0002]] や `docs/concepts/principles.md`・`docs/roadmap.md` からの相対リンクを破壊し、識別子の改番は DocDag の不変識別子原則にも反する。

**ハーネス CLI を Go または Rust で実装する。** 却下。Rust ワークスペースに 10 個目のクレートを足すことは `CLAUDE.md` の「既存の 9 クレート構成を維持する」方針に反し、独立 Cargo プロジェクトは CI ビルド負荷が大きい。Go の自己ビルド構成も選択肢だが、Asatsuyu は既に Rust + Python 3.12+ 構成（`scripts/check_docs_sync.py` や `pytest`）を標準ツールチェーンとしているため、ビルド不要の Python 3 標準ライブラリ実装が最も保守コストが低い。

**`preflight` をグラフ検証のみ（ADR 起票は警告のみ）にする。** 却下。警告のみではエージェントが既存 binding ADR を確認せず本番編集へ進む失敗モードを防げない。テスト・fixture・snapshot・`docs/**` を免除すれば TDD の RED 先行を妨げずに ADR 先行を強制できる。

## 影響・結果

- **得るもの**: `docdag query --binding` で現行の確定決定が即座に引けるようになり、本番コード変更時の ADR 先行・クレート依存方向・保護パス・危険コマンド・作業ツリー衛生が 3 つのエージェント環境と CI で統一強制される。
- **トレードオフ**: 本番コード編集のたびに `docs/adr/NNNN-*.md` の先行ドラフト（`status: proposed`）とテスト通過後の確定昇格（`status: accepted`）の手間が増える。また `selfcheck` の共有ブロックやルール台帳を維持する必要がある。
- **決定を覆す条件（threshold）**: Python ハーネスの起動遅延がフック応答のボトルネック（例: 1 回の編集フックで 500ms 超が定常化）になった場合、ホットパス（`pre-edit` / `pre-shell`）のネイティブバイナリ化を再検討する。

---

関連 ADR: [[0001]]・[[0002]]
