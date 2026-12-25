---
title: {{ printf "%q" .Title }}
date: {{ .Date }}
status: {{ .Status }}
tags:
  - architecture
affected_crates:
  - repo-wide
{{ if .EdgeBlock }}{{ .EdgeBlock }}{{ else }}# depends-on: ["NNNN"]   # 前提・拡張する既存 ADR がある場合のみ記載（空 stub 禁止）
# supersedes: ["NNNN"]   # 既存 ADR を完全置換する場合のみ、accepted 昇格時に記載（空 stub 禁止）
{{ end }}---
# {{ .ID }}: {{ .Title }}

- ステータス: 提案（確定時に「採用」へ更新）
- 日付: {{ .Date }}

<!-- 以下の 5 つの H2 見出しは docdag.yaml の `sections:` で必須・この順序を強制されている。
     改名・省略・順序変更をしないこと（missing_section / section_order エラー）。 -->

## コンテキスト

<!-- なぜこの決定が必要になったか。前提条件・制約・計測値や現状の事実を記述する。 -->

## 決定

<!-- 何を採用するかを明確に宣言する。 -->

## 言語憲章との関係

<!-- `docs/concepts/principles.md`（唯一の上位権威）との整合性。
     憲章の改訂が必要なら同一コミットで反映し、不要なら「憲章の改訂は不要」と明記する。 -->

## 検討した代替案

<!-- 検討した代替案と却下理由を具体的に列挙する。 -->

## 影響・結果

<!-- この決定で得るもの、引き受けるトレードオフ、反映が必要な箇所、決定を覆す条件（threshold）。 -->

---

関連 ADR: なし（前提・置換する ADR は frontmatter に記載し、本文でも `[[NNNN]]` または相対リンクで言及する）
