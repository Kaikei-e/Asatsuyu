---
name: adr-preflight
description: 本番コード編集の前に DocDag の ADR グラフ健全性を検証し、変更先クレートに効く現行契約（binding ADR）を確認したうえで有効な `docs/adr/NNNN-<slug>.md`（`status: proposed`）の先行起票を強制するゲート。新機能実装・バグ修正・リファクタリングの着手時、編集フックが `ADR PREFLIGHT BLOCKED` で本番編集を止めたとき、またはユーザが「ADR 確認して」「preflight 回して」「check binding ADRs」と言ったときに起動する。設計前の横断的な文脈収集には plan-context-loader、ADR の実装前ドラフト作成とテスト通過後の確定昇格には asatsuyu-adr-writer を使用する。
allowed-tools:
  - "Bash(./scripts/harness/asatsuyu-harness preflight *)"
  - "Bash(docdag *)"
  - Read
  - Grep
  - Glob
---

# ADR Preflight Gate（ADR 先行ゲート）

本番コード変更が既存の確定設計判断（binding ADR: `status: accepted` かつ未置換）や言語憲章（`docs/concepts/principles.md`）と無自覚に衝突するのを防ぎ、**本番コード編集前に `docdag` で検証済みの `docs/adr/NNNN-<slug>.md` を起票させる**機械ゲートである（[[0003]]）。

## 1. 適用タイミング・免除対象・自動解除

- **着手時（本番コード編集前）**: 新機能・バグ修正・リファクタリングのいずれであっても、本番コードを変える前に binding ADR を確認し `docs/adr/NNNN-<slug>.md`（`status: proposed`）を起票する。
- **免除対象**: リポジトリ外、git-ignore 対象、**`docs/**`・`docdag.yaml`**（決定コーパス自体）、および **テスト・fixture・snapshot・examples**（`tests/`・`test/`・`__tests__/`・`e2e/`・`testdata/`・`fixtures/`・`snapshots/`・`examples/` 配下、`conftest.py`、`test_*.py`、`*_test.rs` / `*_test.py` / `*.test.ts` / `*.snap` 等）。
  - テストのみの編集は ADR 起票を免除されるが、`docdag validate` 失敗時は fail-closed でブロックされる。
  - 1 回のパッチにテストと本番ファイルが混在する場合は本番側で ADR が必須となる。
- **無条件リトライ不可・`--skip` なし**: 有効な ADR が存在しない限り `PreToolUse` は exit `2`（Antigravity は `decision: "deny"`）でブロックし続ける。
- **自動解除と再ロック**: 作業ツリーに未コミットの有効な `docs/adr/NNNN-<slug>.md`、または非デフォルトブランチ（`main`/`master` 以外）の `<base>...HEAD` 差分に `AMCR` の `docs/adr/NNNN-<slug>.md` が存在し、`docdag validate` が通れば即通過する。ADR が削除・破損されると即座に再ロックされる。

## 2. ブロック時の対処手順

1. 提示された binding ADR を `docdag context <id> --depth 2 --budget 1500` で確認する（既存決定と矛盾する場合は実装せずユーザへ確認する）。
2. `docdag new "<title>" --dry-run --format json` で次の 4 桁 ID とパスを取得する。
3. `docs/adr/template.md` から `docs/adr/NNNN-<slug>.md` を `status: proposed` で作成する（詳細は [asatsuyu-adr-writer/SKILL.md](../asatsuyu-adr-writer/SKILL.md)）。
4. `docdag validate --touching docs/adr/NNNN-<slug>.md` を通す。
5. 本番編集を再試行する（有効な ADR が検知され、即通過する）。

グラフ異常（`docdag validate` 失敗）時は `docs/**` と `docdag.yaml` は修復用に編集可能なまま保たれるため、`fix:` 行に従って修復してから再試行する。

## 3. CLI 実行（フックなし環境・人間用）

```bash
./scripts/harness/asatsuyu-harness preflight <path>...
./scripts/harness/asatsuyu-harness preflight --changed
./scripts/harness/asatsuyu-harness preflight --crate <crate-name>
```

## 4. 緊急停止スイッチ・3 環境配線

- **緊急停止スイッチ**: 環境変数 `ASATSUYU_ADR_PREFLIGHT=disabled`（壊れたツールチェーン退避専用。確認省略に使ってはならない）。
- **配線先**: Claude Code（`.claude/settings.json`）、Antigravity（`.agents/hooks.json`）、Codex（`.codex/hooks.json`）の 3 環境すべてで git 追跡済みの同一 `asatsuyu-harness preflight` を実行する。
