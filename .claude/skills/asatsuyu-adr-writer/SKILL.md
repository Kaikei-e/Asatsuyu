---
name: asatsuyu-adr-writer
description: >-
  Asatsuyu の設計判断を docs/adr/NNNN-<slug>.md に日本語の ADR（Architecture Decision Record）
  として起票・確定するスキル（2 段階ライフサイクル: 実装前ドラフト `status: proposed` → 実装・テスト
  green 後の確定昇格 `status: accepted`）。4 桁採番、YAML frontmatter（title / date / status /
  tags / affected_crates / depends-on / supersedes）、5 つの必須 H2 見出し、言語憲章
  （docs/concepts/principles.md）との整合性、`[[NNNN]]` 参照を扱う。本番コード編集着手前
  （`adr-preflight` ゲート通過時）、テスト通過後の確定昇格時、または以下のフレーズで起動する:
  「ADR を書いて」「ADR書いて」「ADR にまとめて」「ADR に記録して」「ADR起票して」「ADR確定して」
  「設計判断を記録して」「この決定をドキュメントに」「decision record」。言語憲章の解釈・改訂、
  Non-Goals の変更、新依存クレートの採用、コア設計決定の直後にも提案すること。
  障害の事後分析には postmortem-writer を使う（ADR = 決定の記録、postmortem = 障害の記録）。
allowed-tools: Bash, Read, Glob, Grep, Edit, Write
argument-hint: "[決定の対象] [--draft | --finalize <NNNN> | --only-docs]"
---

# Asatsuyu ADR Writer

Asatsuyu の ADR は **2 段階ライフサイクル（Phase 1 実装前ドラフト `proposed` → Phase 2 テスト green 後の確定昇格 `accepted`）** で運用する（[[0003]]）。

## ファイル規約

- 置き場所: `docs/adr/NNNN-<kebab-case-title>.md`（4 桁連番。採番は `ls` ではなく `docdag new "<title>" --dry-run --format json` を使う）
- 言語: 日本語。コード・型名・クレート名は原文のまま。
- 1 ADR = 1 決定。複数の決定が絡む場合は分割する。
- 必須 5 見出し（H2、順序固定、`docdag.yaml` の `sections:` で強制）:
  `## コンテキスト` → `## 決定` → `## 言語憲章との関係` → `## 検討した代替案` → `## 影響・結果`
- frontmatter の詳細スキーマ・許可語彙は [references/frontmatter-and-validation.md](references/frontmatter-and-validation.md) を参照。

## ワークフロー

### Phase 1: `--draft`（実装前起票 — 本番コード編集前の既定）

1. **現行契約確認**: 対象クレートの binding ADR を `./scripts/harness/asatsuyu-harness preflight --crate <crate>` および `docdag context <id> --depth 2 --budget 1500` で確認する。既存 binding ADR や言語憲章（`docs/concepts/principles.md`）と矛盾・置換する場合は**ここで作業を止め、ユーザ承認を得る**。
2. **採番**: `docdag new "<ADR タイトル>" --dry-run --format json` で次の 4 桁 ID とパスを取得する。
3. **ドラフト執筆**: `docs/adr/template.md` を基に `status: proposed`・`- ステータス: 提案` で `docs/adr/NNNN-<slug>.md` を作成する。
   - `depends-on` / `supersedes` に記載する各 ID は、辺を追加する前に必ず 1 本ずつ `docdag context <id>` で本文を確認する。
   - 既存 binding ADR を置換予定のときは、`proposed` 段階では本文に `[[NNNN]]` を明記し、`supersedes:` は Phase 2 昇格時に旧 ADR の `status: superseded` と同一コミットで追加する。
   - `affected_crates` は `docdag.yaml` の許可語彙から 1 つ以上必須。`depends-on` / `supersedes` が不要ならキーごと省略（空 stub は `empty_edge` エラー）。
4. **検証**: `docdag validate --touching docs/adr/NNNN-<slug>.md`（findings が 0 になるまで修正）。
5. **実装へ進む**: 検証済みの ADR が作業ツリーに存在すれば `asatsuyu-harness preflight` ゲートは自動通過する。

### Phase 2: `--finalize`（実装・テスト green 後の確定昇格）

1. **実装確認（Prove It Works）**: 対象領域のテスト・リントをすべて通す。
   - Rust: `cd asatsuyu && cargo fmt --all --check && cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace`
   - Docs / Harness / Python: `make docs-sync`、`./scripts/lint/run.sh repo`、`pytest tests/test_harness.py`（必要時 `make pytest`）
2. **本文・結果の更新**: 実装で確定した事実・実測値・影響・トレードオフ・threshold をドラフトに反映。
3. **確定昇格**: frontmatter を `status: proposed` → `status: accepted`、本文 `- ステータス: 提案` → `- ステータス: 採用` へ更新。承認済み置換対象があればここで `supersedes: ["NNNN"]` を追加し、旧 ADR の frontmatter のみ `status: superseded`（本文の Decision は改変しない）へ同時更新する。
4. **検証**: `./scripts/lint/run.sh adr`（`docdag validate --immutable-since` + `adr-gate` + `docdag lint --strict`）および `make docs-sync` で findings 0 を確認する。
5. **完了報告**: ADR パス、タイトル、`status`、テスト結果、`./scripts/lint/run.sh adr` 結果、および関連するスライス計画・`docs/roadmap.md` への反映要否を報告する（commit はユーザの指示後、`git push` はしない）。

## 憲章の同時改訂

憲章 §0 は「個別の決定は ADR に記録し、**憲章の本文は同じ変更の中で改訂する**」と定めている。
ADR が憲章の文言を変える・絞る・解釈を固定する場合は、`docs/concepts/principles.md` の該当箇所も同じ変更で直し、ADR へのリンクを張る（§8 の Effect systems の段落が実例）。憲章と ADR が食い違ったまま片方だけを残さない。`docs/roadmap.md` の "What Comes Next" に先送りとして載っている項目の扱いが変わる場合も同時に直す。

## 執筆時のルール

- **忖度なしで書く**: 「〜かもしれない」でぼかさず、退けた案は退けたと書く。将来の自分が読む文書であり、対外アピール文書ではない。
- **ユーザ承認済みの判断だけを決定に書く**: エージェントが提案しただけで未承認の内容を決定として書かない。
- **threshold を残す**: 決定を覆す条件（例: 「高階関数が非純粋側に倒れて標準ライブラリが実用にならなくなったら再検討」）が議論に出たら必ず `## 影響・結果` に残す。
- **コードの現状を根拠にするならクレート・ファイル・関数名まで書く**。先行言語の事例を引く場合は一次仕様と該当設計を具体的に書く。
- **`docs/research/` の語彙を現行仕様として引かない**。根拠にできるのは憲章・既存 ADR・コード・テスト。
- **文書の記述を根拠にする前に `make docs-sync` で文書と実装の一致を確認する**。
