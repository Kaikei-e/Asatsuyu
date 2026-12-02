---
title: DocDag のピン留めバージョンを v0.8.0 から v0.9.0 へ引き上げる
date: 2026-12-02
status: accepted
tags:
  - tooling
  - harness
  - ci-cd
  - docs
affected_crates:
  - scripts
  - ci
  - docs
depends-on: ["0003"]
---
# 0004: DocDag のピン留めバージョンを v0.8.0 から v0.9.0 へ引き上げる

- ステータス: 採用
- 日付: 2026-12-02

## コンテキスト

[[0003]] で DocDag による ADR グラフ検証と 3 環境対応のエージェントハーネスを導入し、CI と開発手順で使う DocDag CLI のバージョンを `v0.8.0` にピン留めした。ピン留め箇所は次の 2 ファイルに存在する。

- `scripts/lint/adr.sh`: `readonly DOCDAG_VERSION="v0.8.0"`（`.github/workflows/adr-graph.yml` が `sed` で読み取り `go install` に使用する）
- `scripts/harness/preflight.py`: `docdag` が `PATH` に無いときの導入手順（`FIX:` ヒント）に記載された `go install github.com/Kaikei-e/DocDag/cmd/docdag@v0.8.0`

DocDag `v0.9.0` がリリースされ、`lint` の健全性検査強化や `--immutable-since`・`resolve`・`--at`・`new` の挙動改善と新機能が追加されたため、リポジトリのピン留めバージョンを更新し、既存ハーネスとの互換性を明示的に確認する必要がある。

### 根拠

- DocDag v0.9.0 リリース: https://github.com/Kaikei-e/DocDag/releases/tag/v0.9.0
- DocDag v0.9.0 CHANGELOG: https://github.com/Kaikei-e/DocDag/blob/v0.9.0/CHANGELOG.md

## 決定

[[0003]] で導入した DocDag CLI のピン留めバージョンを `v0.8.0` から `v0.9.0` へ引き上げる。

1. `scripts/lint/adr.sh` の `DOCDAG_VERSION` を `"v0.9.0"` へ更新する（`.github/workflows/adr-graph.yml` は同ファイルから自動取得するため、CI キャッシュキーおよびインストール対象も連動して `v0.9.0` へ切り替わる）。
2. `scripts/harness/preflight.py` の `FIX:` ヒントに記載されたインストールコマンドを `docdag@v0.9.0` へ更新する。

## 言語憲章との関係

`docs/concepts/principles.md` §0 は、憲章を唯一の上位権威とし、解釈・改訂や設計判断を `docs/adr/` に記録することを定めている。本決定はその ADR グラフを検証する外部ツールのピン留めバージョン更新であり、言語仕様・型システム・評価軸（§2）には影響しない。憲章本文の改訂は不要。

## 検討した代替案

1. **v0.8.0 に留まる。** 却下。v0.9.0 で強化された `docdag lint` の健全性検査や `--immutable-since` の改善、`schema_version` 付与などの恩恵を取り込めず、今後の DocDag 更新とのバージョン乖離が蓄積するため。

## 影響・結果

### v0.9.0 の変更点と Asatsuyu ハーネスへの影響

`rg -n "docdag new|--at |--envelope|exit" scripts/harness` およびハーネス実装の確認結果に基づき、DocDag v0.9.0（CHANGELOG 記載）の各変更点が Asatsuyu のハーネスに影響するかを以下に示す。

1. **`query` / `resolve` の JSON 出力と `schema_version`**: `query` と `resolve` の JSON は `--envelope` を渡さない限り素の配列（bare array）のままで、オブジェクト形式の出力には `schema_version` が追加された。
   - 影響なし。`scripts/harness/preflight.py` の `_load_binding_adrs` は `docdag query --binding --format json` を `--envelope` なしで呼び出してトップレベル配列を解析するため、既存コードのまま動作する。
2. **`docdag new` の先行レコード書き換え条件と終了コード**: `docdag new` は新規レコードが binding 状態で開かれる場合のみ先行レコードを書き換えるようになり、不正な作成入力時の終了コードが `3` から `2` へ変更された。
   - 影響なし。`rg` で確認した通り、`scripts/harness/` 配下で `docdag new` は実行しておらず（`scripts/harness/preflight.py` の案内メッセージ文字列にのみ出現）、終了コード `3` への依存も無い。
3. **`resolve` の binding 定義追従**: `resolve` は設定された binding 定義に従うようになった。
   - 影響なし。ハーネスは `docdag resolve` を実行しない（`scripts/harness/guards.py` の案内文のみ）。
4. **`--at <rev>` のスナップショット評価**: `--at <rev>` は `<rev>:docdag.yaml` とそのコミッター日時を含む指定リビジョンのスナップショットを評価するようになった。
   - 影響なし。ハーネスは `--at` オプションを使用していない。
5. **`--immutable-since` の検査対象拡大**: `--immutable-since` はステータスを持たない `append_only` 種別も検査するようになった。
   - 互換維持。`scripts/harness/adr_gate.py` が `docdag validate --immutable-since <base>` を実行するが、現行の `docdag.yaml`（`preset: adr`）および既存 ADR に対して正常に通過する。
6. **追加機能**: `extend:` プリセット、`docdag hook`、`new --edge`、`new --edge-attr`、`new --retract`、およびより厳格な `lint` 健全性検査が追加された。
   - 得るもの: `scripts/harness/adr_gate.py` と `scripts/harness/lint_changed.py` が実行する `docdag lint --strict` で、より厳格な健全性検査が有効になる（現行の `docdag.yaml` は変更なしで通過する）。新規の `extend:` や `docdag hook` の採用は本決定の範囲外とする。

### トレードオフと決定を覆す条件（threshold）

- **トレードオフ**: CI のキャッシュキー（`hashFiles('scripts/lint/adr.sh')`）が変わるため初回 CI 実行時に `go install` が 1 回走り、開発環境でも `docdag` を `v0.9.0` へ更新する必要がある。
- **決定を覆す条件（threshold）**: `v0.9.0` において `docdag validate --immutable-since` または `docdag lint --strict` にリグレッションが発生し、Asatsuyu の ADR 検証や CI が恒常的に失敗する場合は、`v0.8.0` への巻き戻しまたは修正版（`v0.9.x`）へのピン更新を検討する。

---

関連 ADR: [[0003]]
