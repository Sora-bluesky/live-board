[English](README.md) | [日本語](README.ja.md)

# live-board

Antigravity や Claude Code など、複数の AI コーディングエージェントを並行して動かす人のためのローカル進捗盤です。

複数のセッションやプロジェクトを同時に進めると、「今どのエージェントが動いているか」「どれが自分の判断や回答を待っているか」「どの作業が止まっているか」をウィンドウや会話をまたいで追うのに手間がかかります。タスクを別の管理ツールへ手作業で写すのも負担になります。

live-board は、Antigravity のセッション状態（読み取り専用）と Claude Code プラグインの hook 記録、さらに手元で管理しているバックログ（YAML）や WBS（`wbs.json`）を 1 つのローカル進捗盤にまとめます。同じ作業フォルダーに属する Antigravity と Claude Code のセッションは自動で 1 つのプロジェクトに統合され、SSE で約 1 秒ごとに追従します。データは手元の PC だけで処理し、外部には送りません。ふつうのブラウザーでも、Claude Code デスクトップアプリのブラウザーペインでも開けます。画面の文言は日本語です。

![live-board demo](assets/demo-ja.gif)

## 主な機能（v0.3.0）

- **Antigravity セッションの自動検出（読み取り専用）**: `antigravity-sessions` アダプターが Antigravity のローカル DB（`conversation_summaries.db`）とトランスクリプト／バックグラウンドタスクを読み取り専用で参照し、親・子・サブエージェントの階層、稼働中・質問待ち・子稼働中・待機中・完了・停止済みの状態、実行中のツールやバックグラウンドタスクを表示します。
- **Claude Code hooks 連携**: プラグインの hook が各 Claude Code セッションの作業リスト・直近の依頼文（先頭 120 字）・質問待ち状態を自動で記録し、作業フォルダー（Git ルート）ごとにプロジェクト化します。同じ作業フォルダーの Antigravity セッションとは自動で統合されます。
- **プロジェクト横断カンバン（`#for-you?tab=board`）**: 全プロジェクトの課題を 1 枚のカンバンに並べ、動的な `Group by` スイムレーンと展開できる右サイドドロワーで詳細を確認できます。「あなた向け」画面では進行中と自分待ちの課題を横断して追えます。
- **エージェント × 種別の AND 複数選択クイックフィルタ**: キーワード検索に加えて、エージェントチップ（`Antigravity` / `Claude` / `Codex` / `計画台帳`）の複数選択と、「進行中のみ」「自分待ちのみ」「ブロックのみ」ピルを組み合わせて絞り込めます。実行エージェントと `計画台帳` を同時選択すると、そのエージェントに紐づく計画台帳だけを表示します。
- **バックログ YAML・WBS（`wbs.json`）統合**: すでに運用している YAML バックログ（`winsmux-backlog`）や WBS JSON（`wbs-cards`）をそのまま盤に追加できます。任意のファイル数進捗や実行中ジョブからの通知（`activity_dir`）、認証済み `gh` による GitHub PR・CI 状態表示にも対応しています。
- **ローカル完結・SSE ライブ更新**: Python サーバーは `127.0.0.1` のみで待ち受け、正本ファイルを 1 秒ごとに確認して SSE で画面へ反映します。読込失敗時は最後に正常取得した内容を保持し、正本の経過時間・確認遅延・切断警告・検証エラーを表示します。

### ビュー一覧

- あなた向け（横断カンバン `#for-you?tab=board` / 進行中・自分待ち一覧）
- プロジェクト一覧
- プロジェクト別: 概要・タイムライン・バックログ・ボード・一覧・リリース

## 仕組み

- **Antigravity（`antigravity-sessions`）**: `source` に指定した Antigravity データフォルダー内の `conversation_summaries.db` を読み取り専用（`mode=ro` / `PRAGMA query_only = ON`）で開き、各セッションの `brain/<conversation_id>/.system_generated/` 配下のログ・タスク・未配信メッセージを参照します。既定では直近 48 時間以内または稼働中のセッションを表示します（`retention_hours` で変更可）。
- **Claude Code（`claude-sessions`）**: プラグインの hook が各セッションを `${CLAUDE_PLUGIN_DATA}/sessions` に記録します。記録内容はデスクトップアプリの計画ツールまたは CLI タスクツールの作業リスト、直近の依頼文の先頭 120 字、質問を出して待っているかどうかです。作業リストのツールを持たないモデルでは直近の依頼文を表示します。直近 7 日以内（終了済みは 1 日以内）の記録を作業フォルダーごとのプロジェクトにまとめます。
- **バックログ / WBS（`winsmux-backlog` / `wbs-cards`）**: `winsmux-backlog` はローカルの `build_py` モジュールで YAML を読み込み、`wbs-cards` は `cards` と `done_hidden` を持つ schema 1 の WBS JSON を読み込みます。
- **WBS の状態**: `p-run`（進行中）、`p-hold`（未着手）、`p-wait`（待ち）、`p-owner`（自分待ち）の 4 つです。旧形式の `p-sora` も警告付きで `p-owner` として受け付け、未知の値は警告付きで未着手として表示します。完了時はカードを `cards` から外し、`done_hidden` を増やします（`status: "done"` は使えません）。
- **記述履歴の保存**: カードの記述が変わっていない時間と、進行中カードの最も古い記述の経過時間を追跡します（時間だけでは警告しません）。履歴は絶対パスへ解決した設定ファイルの隣の `tmp/card-history.json`（プラグイン利用時は `${CLAUDE_PLUGIN_DATA}/tmp/card-history.json`）に保存し、再起動やプラグイン更新後も残ります。`--history PATH` で保存先を変更できます。

## 導入と起動

Python 3.13 以降、サーバーを起動する Python 環境の PyYAML、ブラウザーが必要です。PyYAML がない場合はその環境で次を実行してください。

```sh
python -m pip install pyyaml
```

### 方法 1: clone して起動（Antigravity 併用・単体利用）

Antigravity のセッション監視を含めて複数エージェントをまとめて表示する場合は、リポジトリを clone して設定ファイルを用意します。

```sh
git clone https://github.com/Sora-bluesky/live-board.git
cd live-board
python -c "import shutil; shutil.copyfile('projects.example.json', 'projects.local.json')"
```

`projects.local.json` のサンプルパスを自分の環境に合わせて書き換え（使わない項目は削除し）、サーバーを起動します。

```sh
python skills/live-board/scripts/server.py --config projects.local.json --port 8795
```

ブラウザーで <http://127.0.0.1:8795/> を開きます。終了は `Ctrl+C` です。`--config` は必ず指定してください。`projects.local.json` は Git 対象外です。

### 方法 2: Claude Code プラグインとして導入

Claude Code のセッション自動記録とチャットからの操作を使う場合は、プラグインを導入します。

```sh
claude plugin marketplace add Sora-bluesky/live-board
claude plugin install live-board@live-board
```

導入後、Claude Code に次のように依頼して盤を開いたり管理したりできます。

- 「live-boardを開いて」
- 「C:/work/alphaのプロジェクトを、そこにある.claude/local/wbs/wbs.jsonで盤に追加して」
- 「設定済みのプロジェクトalphaを盤から削除して」
- 「自動表示されるフォルダーC:/work/alphaを盤から隠して」

プラグインは Claude Code セッションを自動で記録し、作業フォルダー（Git リポジトリ内ではルート）ごとに 1 つのプロジェクトとして表示します。[スキル](skills/live-board/SKILL.md)は `${CLAUDE_PLUGIN_DATA}/projects.json` がなければセッション用の設定を作り、追加の正本や非表示フォルダーもそこで管理します。v0.1.0 からの設定にセッション用の項目がない場合は、追加するか確認します。このフォルダーはプラグイン更新後も残ります（`${CLAUDE_PLUGIN_DATA}` はスキル本文で置換する値で、シェル環境変数ではありません）。設定変更の反映には盤の再起動が必要です。Claude が起動した盤は Claude が再起動し、`/healthz` を確認します。

同じ `${CLAUDE_PLUGIN_DATA}/projects.json` に `antigravity-sessions` の項目を足せば、プラグイン構成のまま Antigravity と Claude Code を並べて監視できます。

## 設定

[projects.example.json](projects.example.json) の最上位に `projects` 配列を置きます。各項目のキーは次のとおりです。

| キー | 意味 |
| --- | --- |
| `id` | 重複しないプロジェクト識別子。 |
| `name` | 表示名。 |
| `adapter` | `antigravity-sessions`、`claude-sessions`、`winsmux-backlog`、`wbs-cards`。 |
| `source` | Antigravity データフォルダー、Claude セッションフォルダー、バックログ YAML、または WBS JSON の絶対パス。 |
| `hidden` | 任意。非表示にするフォルダーの絶対パスの配列。`antigravity-sessions` と `claude-sessions` に対応。パスはセッションのグループ化と同じ方法で正規化します（Windows では大文字・小文字を区別しません）。 |
| `retention_hours` | 任意。過去のセッションを表示対象に残す時間（正の数値、既定 48）。`antigravity-sessions` のみ。 |
| `agent` | 任意。計画台帳（`wbs-cards` / `winsmux-backlog`）を紐づけるエージェント名（例: `Antigravity`、`Claude`、`Codex`）。エージェントフィルタと `計画台帳` の同時選択時に参照します。 |
| `build_py` | 信頼するローカル Python モジュールの絶対パス。`winsmux-backlog` では必須。 |
| `github_repo` | 任意。PR 状態を取得する GitHub リポジトリを `owner/name` 形式で指定。 |
| `activity_dir` | 任意。ジョブの実行状況ファイルを置くフォルダーの絶対パス。`winsmux-backlog` と `wbs-cards` に対応。 |

`winsmux-backlog` で PR 状態を表示するには、`gh` を認証し、`github_repo` を設定して YAML の課題に `pr: 6` または `pr: [6, 7]` を加えます。非公開の設定や実行状況ファイルをコミットしないでください。

## カードの書き方

- 題（WBS の `text`、winsmux-backlog の `title`）は作業の名前だけを 40 字以内で書きます。字数は Python の `len` で数え、経緯・数値・PR は `note` に移します。
- WBS の `label` は 12 字以内の短いバッジです。文章は `note` に書きます。
- WBS の `status` に書く値は、`p-run`（進行中）、`p-hold`（未着手）、`p-wait`（待ち）、`p-owner`（自分待ち）の 4 つの文字列だけです。
- 旧形式の `p-sora` と `ball: true` は意味を保ったまま警告します。代わりに `status: "p-owner"` と書いてください。`ball` は省略でき、省略時は `false` です。指定する場合は真偽値にします。
- WBS のカードのキーは `code`, `section`, `text`, `note`, `status`, `label`, `ball`, `progress`、最上位のキーは `schema`, `lane`, `repo`, `handoff`, `generated_at`, `done_hidden`, `cards` です。それ以外には、ボードに表示されないため内容を `note` に移すよう警告します。

書き方の警告があってもカードは読み込めます。WBS 検査 CLI と任意のフックも同じ警告を報告し、`check_wbs.py` は警告が 1 つでもあると終了 1 になります。

## 任意の WBS 検査フック

clone のルートで `python skills/live-board/scripts/tools/check_wbs.py /absolute/path/to/wbs.json` を実行できます。正常なら終了 0、エラーや警告なら終了 1 です。WBS だけの検査には PyYAML は不要です。
任意の Claude Code 用 `PostToolUse` フックは `skills/live-board/scripts/tools/wbs_hook.py` です。既存の `wbs.json` を検査し、問題を Claude へ返します。
自動登録はしません。使いたい場合はスキルに登録手順を尋ねてください。

## 行わないこと・セキュリティ上の注意

- 正本ファイルや課題の状態、Antigravity の DB は一切書き換えず、課題管理ツールの代わりにもなりません。盤自身の記述履歴は別ファイルに保存します。
- 任意の `gh` による GitHub への読取要求以外に外部送信はなく、認証情報も `gh` が管理します。
- live-board は一人で使うマシンを想定しています。盤の実行中は、記録された依頼文の先頭部分やタスク名も含めて、ほかのローカルアカウントから表示内容を読み取れるため、共有マシンで非公開プロジェクトを扱う場合は実行しないでください。よくあるトークンやパスワードの形式は保存・表示前にマスクしますが、それ以外の機微な文章はマスクしないため、共有マシンでは依頼文の冒頭に秘密情報を貼り付けないでください。
- `build_py` はサーバープロセスの権限でローカルの Python コードを実行します。信頼するファイルだけを指定してください。そのスクリプトを隔離する仕組みはありません。

## 開発

JavaScript のテストには Node.js 24 を使います。リポジトリのルートで実行してください。

```sh
python -m unittest discover -s tests -t .
node tests/test_app.cjs
node tests/test_app.cjs layout
```

3 つ目は任意で、Playwright と Chromium が必要です。既存のものを使う場合は `PLAYWRIGHT_MODULE` と `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` で指定できます。テストはローカルのフィクスチャと偽の `gh` を使い、GitHub へ接続しません。

## ライセンス

MIT。[LICENSE](LICENSE) を参照してください。
