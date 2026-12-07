# agent-skills

個人用の Codex / Claude / agy Skill を管理するリポジトリです。
各 Skill は `skills/<skill-name>/SKILL.md` を起点に、手順、スクリプト、参照資料をまとめています。

[実装委譲の公開評価アーカイブ](evals/implementation-delegation/README.md)

## 取り込み方針

このリポジトリは公開前提です。次の条件を満たす Skill だけを管理します。

- Git 管理元が見つからないもの、または配布元と実質的な差分があるもの
- 秘密値、Cookie、認証トークン、社内運用情報、本番環境情報を含まないもの

`~/.codex/skills/.system` やプラグインキャッシュ配下の Skill は配布元管理のため対象外です。組織固有の運用 Skill は別の非公開リポジトリで管理します。

## ディレクトリ構成

```text
.
├── AGENTS.md
├── README.md
├── evals/
│   └── implementation-delegation/
├── scripts/
│   ├── agent-go-build
│   ├── rtk_codex_hook.py
│   └── sync_installed_skills.py
├── skills/
│   ├── agy-writer/
│   ├── bass-tab-from-photos/
│   ├── create-implementation-plan/
│   ├── ealps-moodle-operator/
│   ├── herdr-dev-loop/
│   ├── html-report-delivery/
│   ├── japanese-explanation/
│   ├── prepare-invoice-email/
│   ├── prepare-pr/
│   ├── semantic-commit-ja/
│   ├── shinshu-portal-auth/
│   │   └── env.example
│   ├── sync-teams-attendance/
│   ├── tex-course-report/
│   └── web-perf/
└── tests/
    └── test_skill_runtime.py
```

## ローカル環境への同期

インストール先の同期は `scripts/sync_installed_skills.py` で行います。既定では同期計画を表示するだけ（dry-run）で、`--apply` を付けたときだけ実配置と検証を実行します。

```bash
# 同期計画の確認（dry-run）
python3 scripts/sync_installed_skills.py

# 全対象 Skill を配置し、Claude 側を symlink に揃える
python3 scripts/sync_installed_skills.py --apply

# 特定の Skill だけを同期する
python3 scripts/sync_installed_skills.py --only agy-writer japanese-explanation --apply

# agy-writer の起動スクリプト・workspace も併せて同期する
python3 scripts/sync_installed_skills.py --only agy-writer --writer-runtime --apply

# RTK hook や agent-go-build などのホストツールも同期する
python3 scripts/sync_installed_skills.py --host-tools --apply

# 既存配置の上書き保護を解除して強制反映する
python3 scripts/sync_installed_skills.py --apply --force
```

- 通常の Skill は `~/.codex/skills`（`--codex-home` 指定時はその配下の `skills`）へ配置し、`~/.claude/skills` から正規化済みの実体パスへ symlink を張ります。
- `semantic-commit-ja` は共有ディレクトリ（`~/.agents/skills`）へ配置し、`html-report-delivery` は agy 向けディレクトリへも同期します。配置先は `--codex-home`、`--shared-skills`、`--claude-home` で変更できます。
- `herdr-dev-loop` はリリースとインストールを個別管理しているため、このスクリプトの対象には含まれません。

## 各 Skill の説明

### `agy-writer`
まとまった人間向け最終文書（設計書、調査レポート、授業レポート、非自明な PR 本文、計画書の主要説明）を、確認済みの事実をまとめた `packet.md` から Gemini に一段階で書かせます。多言語出力に対応し、依頼元が原文と意味を双方向照合して不一致箇所だけを修正させます。数行の軽微な PR 本文や短い報告・会話は呼び出し元が直接書きます。起動スクリプト（`agent-write-ja`）や workspace 用の `GEMINI.md` も同梱しており、詳細は [setup.md](skills/agy-writer/references/setup.md) にまとめています。

### `bass-tab-from-photos`
バンドスコアの写真やスキャン画像から、五線譜・TAB 譜の照合とコード文脈の確認を経て、反復記号を展開した MuseScore 用ベース TAB（`.mscz`）と PDF を作成します。補助スクリプト `scripts/score.py` で MusicXML 生成、音高検証、レイアウト調整を行います。

### `create-implementation-plan`
既存コードベースの読解と実行可能な事前調査を踏まえ、HTML 形式の実装計画書（`<topic>-plan.html`）と進捗台帳（`<topic>-todo.md`）を作成します。フロントエンド変更を含む場合は、ユーザー指定モデルで静的モック（`<topic>-assets/mock/`）を並行作成し、承認後に画面変更一覧の正本とします。

### `ealps-moodle-operator`
`shinshu-portal-auth` で eALPS にログインした後の Moodle 操作を扱います。課題・資料・小テストの確認、ファイル提出、回答の保存・送信、提出状態の検証に対応し、提出や送信などの副作用を伴う操作は明示的な指示があるときだけ実行します。保存証跡は `--verify` で検証できます。

### `herdr-dev-loop`
Herdr 上で Manager / Worker / Gap Auditor / Reviewer / Advisor の Codex・Claude エージェントを、git worktree、統合ブランチ、`.ai/herdr-dev-loop/loops/<namespace>` で協調させます。0.5.3 では Worker および各種レビューを native 既定とし、`scripts/hloop` で初期化、タスク投入、merge、検証、`pump`、`triage` を運用します。インストールは別管理です。

### `html-report-delivery`
ローカルの HTML レポート・実装計画・レビュー/QA レポートを作成・更新した際に、正本のローカル絶対パスと既存 Tailscale Serve 設定から導出した閲覧 URL を案内します。保存先未指定時は `~/reports` を使い、必要に応じて画像込みの閲覧バンドルを作成できます。

### `japanese-explanation`
技術的な相談への返答、調査結果の説明、文書更新、軽微な PR 本文を、対象・動作・比較・因果関係が具体的に伝わる日本語で書くための文体指針です。作業手順の弁明や体言止めの圧縮を避け、直接書く短い返答や PR 本文、文書執筆で共通の基準として使います。

### `prepare-invoice-email`
統合勤怠 Google Sheets の `請求書` タブで対象月を選び、A4 縦 1 ページの PDF を出力・視覚確認（`invoice_workflow.mjs --prepare` の確認後に `--draft --visual-checked`）したうえで、過去メールから件名・本文・宛先を復元して Gmail 下書きを作成します。主担当 1 名を To、その他を CC（BCC なし）に正規化し、自動送信は行いません。設定は `~/.config/sync-teams-attendance/config.json` を共用します。

### `prepare-pr`
実際のブランチ差分、コミット履歴、関連 Issue をもとに、スコープ整理、最小限の検証、レビュワー向けの PR タイトルと本文を準備します。背景やトレードオフの説明が必要な変更では `agy-writer` で執筆・照合し、数行で意図が自明な小規模修正は `japanese-explanation` に沿って直接簡潔に書きます。

### `semantic-commit-ja`
実際の Git 差分を確認し、日本語の件名・本文を持つ Conventional Commit（`feat(scope): ...` など）を作成・レビュー・分割します。別の言語や規約が指定されない限り、コミット関連作業の既定として使います。

### `shinshu-portal-auth`
信州大学 ACSU 認証が必要な eALPS、時間割ポータル、キャンパス情報システム、SharePoint を、秘匿値をログに出さずにブラウザ自動化で開きます。`skills/shinshu-portal-auth/env.example` を `~/.config/shinshu-portal-auth/env`（権限 `600`）へコピーして認証情報を設定します。

### `sync-teams-attendance`
Teams の本人による打刻メッセージや非定型メモを文脈から解釈し、統合勤怠 Google Sheets（`integrated-attendance-v1` の `勤怠明細` A:C）へ不足分だけ同期します。既定は dry-run で、`--apply --json` による単一パス実行と再取得検証に対応します。文脈判断が必要な箇所は `needs_review` を読んで `--decisions` で自律継続します。設定は `~/.config/sync-teams-attendance/config.json`（権限 `600`）に置きます。

### `tex-course-report`
大学の数値計算・技術系演習レポートを、既存の LaTeX テンプレートと再現計算の根拠データから作成・改訂します。`references/writing-profile.md` の常体・数値厳密性ルールに沿って `agy-writer` で執筆し、ビルドと PDF 全ページの視覚確認まで行います。

### `web-perf`
Chrome DevTools MCP または ChatGPT App ブラウザを使い、Core Web Vitals、ネットワーク依存、トレース、バンドルやコードベースを計測・診断して、影響度に基づく改善案を提示します。

## Skill を追加する方法

1. ディレクトリを作成する:
   ```bash
   mkdir -p skills/<new-skill>/{agents,scripts,references}
   ```
   最低限 `skills/<new-skill>/SKILL.md` を作成します。
2. `SKILL.md` 先頭に frontmatter（`name`, `description`）を書き、利用目的と手順を記述する。
3. 公開前に秘匿情報が含まれないことを確認し、frontmatter を検証する:
   ```bash
   python3 ~/.codex/skills/.system/skill-creator/scripts/quick_validate.py skills/<new-skill>
   ```
4. `scripts/sync_installed_skills.py` の対象に追加したうえでローカル環境へ反映する:
   ```bash
   python3 scripts/sync_installed_skills.py --only <new-skill> --apply
   ```

## 補助スクリプト

- `scripts/sync_installed_skills.py`: 個人 Skill、Claude 側 symlink、`agy-writer` ランタイム、ホストツールの同期スクリプト。
- `scripts/rtk_codex_hook.py`: Codex PreToolUse 向けの RTK アダプタ。
- `scripts/agent-go-build`: 指定した Go build を直列かつ低優先度で実行するローカル運用スクリプト。
