---
paths:
  - "asatsuyu/crates/**"
  - "asatsuyu/Cargo.toml"
---

# コンパイラクレート境界ルール

`asatsuyu/crates/` 配下を編集するときの交渉不可ルール（`docs/best_practices/rust.md` 準拠）。

## 一方向パイプラインと分離

1. 依存方向は `asatsuyu-syntax → asatsuyu-lexer → asatsuyu-parser → asatsuyu-ast → asatsuyu-hir → asatsuyu-ty → asatsuyu-backend-python → asatsuyu-cli` の一方向のみ。逆方向依存は禁止。
2. `asatsuyu-syntax` は外部・内部ともに `[dependencies]` ゼロを維持する。
3. `asatsuyu-runtime-python`（PyO3）はコンパイラクレート群と完全に独立させる。コンパイラクレートから `asatsuyu-runtime-python` や `pyo3` に依存しない。
4. 既存の 9 クレート構成を維持する（新クレート追加は ADR と設計合意が必須）。

## 出力・`unsafe`・診断境界

- ライブラリ 7 クレート（`cli` と `runtime-python` 以外）は `println!`・`eprintln!`・`std::process::exit` を呼ばない。ユーザー向け出力と終了コードは `asatsuyu-cli` に集約し、診断は `Vec<Diagnostic>` で返す。
- ワークスペース全体で `unsafe_code = "deny"`。コンパイラクレートで新たに `#[allow(unsafe_code)]` を追加してはならない。
- ユーザー入力やファイル内容で `panic!` しない。`Ty::Function` に効果スロットを追加しない（[[0001]]・[[0002]]）。

## セルフチェック

```bash
./scripts/harness/asatsuyu-harness crate-deps
./scripts/lint/run.sh rust
```
