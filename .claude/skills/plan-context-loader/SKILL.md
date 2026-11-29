---
name: plan-context-loader
description: 設計・計画の前に `docs/concepts/principles.md`（言語憲章）、`docs/adr/`（DocDag グラフ経由）、`docs/best_practices/rust.md`、`docs/architecture.md`、`docs/roadmap.md` から必要最小限の現行契約を集め、適用される不変条件と潜在的な衝突を 1 画面のブリーフにまとめる。ユーザが「計画を立てて」「設計して」「プランを作って」「過去の ADR 確認して」と言ったときに使う。作成済みのプランを対話的に詰めるには grill-with-docs を使う。
allowed-tools: Bash, Read, Glob, Grep
argument-hint: "<計画・設計の対象>"
---

# Plan Context Loader — Asatsuyu

目的は「たくさん読む」ことではなく、**正しい上位権威と現行契約を少数読む**こと。

## ワークフロー

1. **タスク特定**: 影響クレート（9 クレートのどれか）、対象ドメイン（構文 / HIR / 型推論 / 純粋性 / FFI / コード生成 / CLI / LSP / ツール）、調べるべき論点を 1 行で整理する。
2. **言語憲章と規約を当てる**:
   - `docs/concepts/principles.md`（唯一の上位権威: 5 原則、FFI 3 段階、§8 Non-Goals、§11 設計判断基準）
   - `docs/best_practices/rust.md`（9 クレート一方向依存、エラー/診断境界、`unsafe_code = "deny"`）
   - 対象領域に応じて `docs/concepts/ffi_conformance.md` / `docs/guides/ffi.md` / `docs/grammar.md` / `docs/roadmap.md` の該当節のみ読む
   - **`docs/research/` は現行契約ではない**（探索メモなので根拠に引かない）
3. **ADR グラフを問い合わせる**（ディレクトリ走査せず `docdag` を使う）:
   ```bash
   docdag prime
   docdag query --binding --fields id,title,status,affected_crates
   ./scripts/harness/asatsuyu-harness preflight --crate <crate>
   docdag context <id> --depth 2 --budget 1500
   docdag query <id> --ancestors --fields id,title,status
   ```
4. **衝突検証**: 以下の不変条件と矛盾しないか確認する:
   - 効果システム（type-and-effect）永久 Non-Goal（[[0001]]）、`Ty::Function` に効果スロットを入れない（[[0002]]）
   - Python 3.12+ 透明ソース生成固定・`Option`/`Result`（例外は Python FFI 境界のみ）
   - 9 クレート一方向パイプラインと `asatsuyu-runtime-python` 分離
   - ロスレス CST（trivia 保持）と HIR までの脱糖完了
5. **ブリーフ出力**: 1 画面で読める長さの「計画コンテキストブリーフ」（対象・関連 ADR・適用される憲章/不変条件・潜在的な衝突）を返す。
