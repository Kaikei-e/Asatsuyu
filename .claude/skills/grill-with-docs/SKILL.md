---
name: grill-with-docs
description: >-
  計画を Asatsuyu の文書化済みの決定（言語憲章・DocDag 管理の ADR・アーキテクチャ・FFI 信頼モデル）と
  実装コードに突き合わせて詰問するスキル。曖昧な用語を潰し、コードと照合し、
  憲章や既存の binding ADR・クレート境界と矛盾する箇所を洗い出す。
  「この設計を詰めて」「計画を叩いて」「憲章と矛盾してないか見て」「ADR と矛盾してないか見て」
  「この案の穴を突いて」("grill me", "poke holes in this design") などのフレーズで使うこと。
  実装順序やスライスの切り方を決めたいだけなら asatsuyu-slice-planner、
  設計前の横断的な文脈収集だけなら plan-context-loader を使う。
  文書に照らす必要がなく抽象的に設計を議論したいだけなら、このスキルは使わない。
allowed-tools: Read, Grep, Glob, Bash, Agent
---

<what-to-do>

この計画のあらゆる側面について、共通理解に到達するまで容赦なく問い詰めること。設計ツリーの各枝を降りていき、決定間の依存関係を一つずつ解消する。各質問には必ず自分の推奨回答を添える。

質問は一度に一つだけ。各質問への回答を待ってから次に進むこと。

コードベースを調べれば答えが出る質問は、ユーザーに聞かずに自分で調べること。

</what-to-do>

<supporting-info>

## ドメインの土台

このリポジトリの文書化された決定は `docs/` 配下と `CLAUDE.md` にある。ADR（`docs/adr/`）は `docdag.yaml` で有向グラフ管理されている。何かを叩く前に、まず該当する権威を読むこと。

| 権威 | 場所 |
|---|---|
| 言語憲章（最上位。ここと矛盾する計画は却下される） | `docs/concepts/principles.md` |
| 設計判断の記録（現行契約 = binding ADR） | `docs/adr/`（`docdag query --binding`, `docdag context <id>`） |
| コンパイラアーキテクチャ・クレート境界・データフロー | `docs/architecture.md`, `./scripts/harness/asatsuyu-harness crate-deps` |
| 実装済み範囲とマイルストーン | `docs/roadmap.md` |
| 構文の正 | `docs/grammar.md` |
| FFI 信頼段階と CI ゲート | `docs/concepts/ffi_conformance.md`, `docs/guides/ffi.md` |
| Rust 実装規約 | `docs/best_practices/rust.md` |
| リリース手順 | `docs/release-checklist.md` |
| 運用ルール（コマンド、禁止事項、ディレクトリの罠） | `CLAUDE.md`, `AGENTS.md` |

判断の優先順位は **コード > `docs/concepts/principles.md` > binding ADR > その他の `docs/`**。
憲章は「何を守り、何を捨てるか」を固定する文書なので、計画が §3 の 5 原則や §8 の
Non-Goals に触れる場合は、まずそこで勝負がつく。ADR は憲章の下位にあり、憲章の特定の
文言をどう読むかを固定している。憲章 §0 により、ADR が憲章を改訂するときは憲章本文も
同じ変更で直されているはずなので、両者が食い違っていたらそれ自体が指摘事項になる。

### ADR グラフは `docdag` で辿る

`docs/adr/` を Glob / Grep で総当たりせず、`docdag` コマンドで現行契約（`status: accepted` かつ未置換）と依存関係を引く:

- `docdag query --binding --fields id,title,status,affected_crates` — 現行契約の一覧
- `docdag context <id> --depth 2 --budget 1500` — 決定本文・置換先・近傍エッジを一括取得
- `docdag resolve <id> --fields id,title,status` — `supersedes` を辿って最新の有効後継を確認
- `docdag query <id> --ancestors --fields id,title,status` — その決定に依存している波及範囲（blast radius）を確認
- `./scripts/harness/asatsuyu-harness preflight --crate <crate>` — 対象クレートの binding ADR を抽出

### `docs/research/` は契約ではない

`docs/research/` は `.gitignore` されている。`IMPL_PHASES*.md` / `core_concept*.md` /
`refine.md` / `asatsuyu-roadmap.md` は探索メモであって、追跡されている契約ではない。
リポジトリが保証しているのは `docs/concepts/principles.md` の方。research 側の語彙を
現行契約として扱わないこと。

### 文書と実装のズレを機械的に見る

- `make docs-sync`（`python3 scripts/check_docs_sync.py`）が診断コードの範囲・FFI の Verified/Checked 分類・fixture README・スナップショット数・CLI の FFI フラグの一致を検査する。
- `./scripts/harness/asatsuyu-harness crate-deps` が 9 クレート一方向依存・`asatsuyu-runtime-python` 分離・`unsafe_code = "deny"`・ライブラリ出力禁止を検査する。
- `./scripts/lint/run.sh adr` が ADR グラフの整合性・追記専用不変条件を検査する。

## セッション中の振る舞い

### 文書化された語彙で殴る

ユーザーの使う用語が文書の定義と食い違っていたら、その場で指摘する。
「憲章 §4.1 では Verified は "no `Any` leaks" が条件ですが、今の話だと部分 stub を含んでいます。それは Checked ですよね？」

**既知の罠 — FFI の段階名**: コード上の正式な段階は
`FfiTrustLevel::{Unsafe, Checked, Verified}`（`asatsuyu-hir/src/ffi/model.rs`）で、
`Ord` は `Unsafe < Checked < Verified`。`Opaque` は段階名ではなく `Unsafe` の値の
表現（`PyOpaque[module.Symbol]`）。憲章 §4.1 や roadmap の見出しにある
「Unsafe / Opaque FFI」は段階と値表現を並べた書き方なので、`Opaque` を 4 つ目の段階や
`Unsafe` の別名として引かないこと。

### 先送りと書いてある機能が実装済みなことがある

`docs/roadmap.md` の "What Comes Next" は過去に更新漏れを起こしている（`async`/`await`・
`Task(T)`・`let mut` が、実装済みなのに先送り欄に載っていた。現在は訂正済み）。
同じことは再発しうる。**roadmap を根拠に「まだ無い」と断じないこと**。無いと主張する前に
必ずコードかテスト（golden case は `asatsuyu/crates/asatsuyu-cli/tests/cases/`）で確認する。

逆に、憲章 §8 の Non-Goals は生きている。クラス・継承・トレイト・マクロ・依存型・
複数バックエンドは、計画がそこに踏み込んだ時点で憲章違反を指摘する。ただし §8 には
読み違えやすい項目が 2 つあり、ADR と憲章本文が線を引いている。

- **効果**: 禁じられているのは *type-and-effect system*（関数型に効果変数を載せて単一化すること）であり、これは先送りではなく永久の除外（[[0001]]）。純粋な関数と副作用のある関数を*区別すること*は除外されていない。その機構は HIR 呼び出しグラフ上の不動点 + opt-in の `pure` 宣言で決定済み（[[0002]]）。「effect system は Non-Goal だから純粋性も扱えない」は誤読。
- **並行**: `async` / `await` と `Task(T)` は実装済みで、`async def` と `asyncio.run` を生成する。未決なのは表層構文を structured concurrency に置き換えるかどうか。除外されているのは並列スループットの追求（速度は評価軸ではない）。

### 曖昧な言葉を尖らせる

ユーザーが曖昧語・多義語を使ったら、正確な用語を提案する。Asatsuyu で特に潰す価値があるのは以下:

- **「AST」** — CST / AST / HIR / THIR のどれか。ロスレス CST と型なし AST は別物で、責務を持つクレートも違う
- **「型」** — 推論中の `Ty` か、表層の型注釈か、`ThirModule` に載る確定型か
- **「エラー」** — ユーザー向けの `Diagnostic`（code / span / labels / hints 付き）か、クレート内部の `thiserror` 型か。憲章的にはこれは別の生き物
- **「Result」** — Asatsuyu 言語の `Result` か、コンパイラ実装側 Rust の `Result` か
- **「トークンを飛ばす」** — trivia は保持必須。ロスレス性を壊す提案なら即座に指摘
- **「Phase」「Milestone」** — roadmap の Chapter / Milestone / Phase は別軸。かつ `AGENTS.md` によりコード・コメント・docstring には書けない
- **「純粋」** — HIR の不動点が推論した純粋性か、`pure` 宣言による検査対象か（[[0002]]）
- **「文法を変える」** — `docs/grammar.md` は凍結されている。構文の追加は合意が要る変更で、フォーマッタ・LSP・VS Code 拡張の tmLanguage に波及する

### 具体的なシナリオで詰める

概念間の関係が話題になったら、具体例で殴る。境界の曖昧さを露呈させるシナリオを自分で作ること。Asatsuyu なら、生成される Python のスニペットを実際に書かせるのが最も効く。「その設計だと `match` の網羅性が漏れたケースで何が emit されますか？」

### コードと照合する

ユーザーが「これはこう動く」と言ったら、コードがそれに同意しているか確認する。矛盾を見つけたら表に出す。

証拠として使えるもの:

- `cargo test --manifest-path asatsuyu/Cargo.toml -p <crate>` — テスト名がそのまま仕様の主張になっている
- `insta` スナップショット — emitter / parser の出力は snapshot が正
- `asatsuyu/crates/asatsuyu-hir/tests/ffi_conformance.rs` — FFI 分類の実際の主張
- `make docs-sync` / `./scripts/harness/asatsuyu-harness crate-deps` — 文書・境界と実装の機械的一致

cargo は `asatsuyu/` で走らせるか `--manifest-path asatsuyu/Cargo.toml` を渡すこと。

### 確定した用語はその場で記録する

用語が固まったら、最後にまとめてではなく、走っている要約にその場で書き込む。精度こそがこのセッションの目的であり、後回しにすると蒸発する。

`docs/` への書き込みは別行為で、ユーザーの承認が要る。先に聞くこと。頼まれていない新規ドキュメントや勝手な用語集ファイルを作らない。

### 実装へ進む前の ADR-first ハンドオフ

Asatsuyu は **ADR-first ゲート**（[[0003]]）を運用しており、本番コード変更には着手前に `docs/adr/NNNN-<slug>.md`（`status: proposed`）の起票が必須である（`docs/**`・`docdag.yaml`・テスト/fixture/snapshot のみ免除）。

設計が固まって実装へ進む際は、ここで形式を発明せず **asatsuyu-adr-writer**（`--draft`）へ引き継ぐ（4 桁連番、`docs/adr/template.md` の必須 5 見出し、YAML frontmatter）。既存 binding ADR を置換する場合は必ず事前にユーザ承認を取り、憲章の文言に触れる決定なら同一変更で `docs/concepts/principles.md` も改訂する（憲章 §0）。

### 実装順序の話になったら渡す

「で、どういう順で作るのか」に話が移ったら、このスキルの仕事は終わり。**asatsuyu-slice-planner** に渡すこと。このリポジトリには縦に薄い end-to-end 貫通を優先する明示的な方針があり、それはこのスキルの守備範囲ではない。

</supporting-info>
