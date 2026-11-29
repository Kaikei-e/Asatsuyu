---
paths:
  - ".github/workflows/**"
---

# CI ワークフローの編集ルール

GitHub Actions ワークフローを編集する際の安全・品質ルール。

## 必須事項

- **昇格権限トリガを使わない**: `pull_request_target:` と `workflow_run:` はフォーク PR からの秘密漏洩・RCE ベクタになるため禁止。
- **検査・テストの終了コードを握りつぶさない**: `|| true`、`|| :`、`|| echo`、`|| exit 0`、`continue-on-error: true` を使う場合は、同一行または直前の非空行に `# swallow-ok: <10文字以上の理由>` を記載する。理由が書けないなら握りつぶさない。
- **新規ワークフローのハードニング**: 新設ワークフローでは top-level `permissions: { contents: read }`、`actions/checkout` の `persist-credentials: false`、およびジョブごとの `timeout-minutes` を設定し、`uses:` はコミット SHA でピン留めする。
- **`paths:` フィルタには自身を含める**: `on.push.paths` / `on.pull_request.paths` を定義する場合は、そのワークフロー自身のファイルパスも含める。

## セルフチェック

```bash
./scripts/lint/run.sh workflow-safety
```
