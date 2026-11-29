# Asatsuyu ADR Frontmatter Schema & DocDag Validation

`docs/adr/NNNN-<slug>.md` を執筆・昇格・検証する際のリファレンス。`docdag.yaml` が正準定義である。

## 1. Frontmatter フィールド

| フィールド | 必須 | 規則 |
|---|---|---|
| `title` | 必須 | 決定内容を一文で記述（ADR 番号は含めない） |
| `date` | 必須 | `YYYY-MM-DD` |
| `status` | 必須 | `proposed`（Phase 1 ドラフト）、`accepted`（Phase 2 確定）、`superseded`（他 ADR に置換された旧 ADR）、`withdrawn`（後継なしで撤回） |
| `affected_crates` | 必須（1 件以上） | `asatsuyu-syntax`, `asatsuyu-lexer`, `asatsuyu-parser`, `asatsuyu-ast`, `asatsuyu-hir`, `asatsuyu-ty`, `asatsuyu-backend-python`, `asatsuyu-runtime-python`, `asatsuyu-cli`, `editors-vscode`, `scripts`, `docs`, `ci`, `repo-wide` |
| `tags` | 任意 | `architecture`, `language-design`, `syntax`, `parser`, `hir`, `type-system`, `purity`, `ffi`, `codegen`, `runtime`, `cli`, `lsp`, `formatter`, `diagnostics`, `testing`, `tooling`, `harness`, `docs`, `ci-cd`, `editor` |
| `depends-on` | 任意 | 前提・拡張する 4 桁 ADR ID のリスト（例: `["0001"]`）。不要ならキーごと省略（空リストは `empty_edge` エラー） |
| `supersedes` | 任意 | 完全置換する 4 桁 ADR ID のリスト。Phase 2 の `accepted` 昇格時に追加し、本文にも `[[NNNN]]` / `ADR NNNN` を明記（`adr-gate` 必須）かつ旧 ADR の `status` を同一コミットで `superseded` に更新 |

## 2. 必須 H2 見出し（`docdag.yaml` で順序強制）

1. `## コンテキスト`
2. `## 決定`
3. `## 言語憲章との関係`
4. `## 検討した代替案`
5. `## 影響・結果`

## 3. 検証コマンド

```bash
# 単一 ADR 編集後
docdag validate --touching docs/adr/NNNN-<slug>.md

# 確定昇格・コミット前（--immutable-since + adr-gate + lint --strict）
./scripts/lint/run.sh adr
```
