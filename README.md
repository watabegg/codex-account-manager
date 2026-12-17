# codex-account-manager

Codex CLIを複数アカウントで使い分けるための、小さなローカルルーターです。
アカウントごとに`CODEX_HOME`を分け、カレントディレクトリまたは明示指定から
使用する認証を選びます。

認証ファイルをコピーして差し替える方式ではありません。各アカウントの
`auth.json`、セッション履歴、状態DBは、それぞれの`CODEX_HOME`内に独立して保存されます。
一方、`config.toml`、`AGENTS.md`、skills、pluginsなどは既定アカウントのホームから
シンボリックリンクで共有できます。

## 必要なもの

- インストール済みのCodex CLI
- Python 3.11以降
- Bash（インストーラーとラッパーに使用）

Codexは、file credential storeを使う場合に認証情報を`$CODEX_HOME/auth.json`へ保存します。
詳しくは[Codexの認証ドキュメント](https://learn.chatgpt.com/docs/auth)と
[設定リファレンス](https://learn.chatgpt.com/docs/config-file/config-reference)を参照してください。

## インストール

```bash
git clone <repository-url> codex-account-manager
cd codex-account-manager
./install.sh --shell-hook
exec "$SHELL" -l
```

既定では、次のファイルを作成します。

- `~/.local/share/codex-account/bin/`: ルーター本体（`codex-account`、ラッパーの`codex`、`codex_resume.py`、`resume_picker.py`）
- `~/.local/bin/codex-account`: 上記`codex-account`へのシンボリックリンク
- `~/.config/codex-accounts/config.toml`: ユーザー固有設定（初回のみ）

`~/.local/bin/codex`は変更しません。Codexのstandalone版はアップデートのたびに
このパスを自身へのリンクで置き換えるため、ラッパーはその外に置き、PATHの先頭から呼びます。
旧版が置いたラッパーが残っている場合も、そのまま動作します。

`--shell-hook`は`~/.bashrc`または`~/.zshrc`へ短い管理ブロックを追加します。
このブロックはルーターのディレクトリをPATHの先頭に入れ、`codex`関数を定義します。
PATHはexportされるため、そのシェルから起動した非対話シェルやエージェントでもラッパーを通ります。
mise、asdf、npmなどが後からPATHの先頭を変更しても、対話シェルでは関数でラッパーを呼びます。
設定ファイルがすでにある場合、インストーラーは上書きせず、Codex本体の検出も行いません。
既存の同名実行ファイルを更新する場合は、`~/.local/share/codex-account/backups/`へ退避します。

Codex本体を自動検出できない場合や、複数のインストールがある場合は明示できます。

```bash
./install.sh --codex-binary /absolute/path/to/codex --shell-hook
```

カスタムインストール先も指定できます。

```bash
./install.sh \
  --prefix "$HOME/.local" \
  --config "$HOME/.config/codex-accounts/config.toml"
```

### 独自の codex 関数を利用している場合

シェル設定で `GH_TOKEN` の受け渡しなどを行う独自の `codex` 関数を定義している場合は、関数を上書きしない設定と呼び出し先の更新が必要です。

通常の `--shell-hook` や `shell-init` はシェル内で `codex` 関数を再定義するため、自作関数の独自処理が消去されます（通常モードの動作自体は変更していません）。自作関数を保持したままルーターの PATH のみを通す場合は、追加オプション `./install.sh --shell-hook=path-only` を使用します。このオプションは既存の管理ブロックを `eval "$(... shell-init --path-only)"` に更新し、PATH の export のみを行って関数や alias は変更しません。なお、自作関数そのものの書き換えは自動では行われません。

自作関数の呼び出し先が旧パス（`~/.local/bin/codex`）のままでは、Codex の自動更新後にルーターが迂回されます。また、PATH-only モードは後から別ツールが PATH を並べ替えた場合や alias の参照先までは変更しません。そのため、自作関数内の呼び出し先は新しい配置先（`~/.local/share/codex-account/bin/codex`）へ手動で変更してください。絶対パスで呼び出す構成にすることで、PATH の順序に依存せずルーターを経由できます。

手動で管理ブロックを記述する場合の API は `eval "$("$HOME/.local/bin/codex-account" shell-init --path-only)"` です（インストーラーの管理ブロックと重複して記述する必要はありません）。

**移行手順例 (bash)**

`./install.sh --shell-hook=path-only` を実行し、既存の `codex` 関数を次のように置き換えてから新しいシェルを開きます。

```bash
./install.sh --shell-hook=path-only
```

```bash
codex() {
  local token
  token=$(env -u GH_TOKEN -u GITHUB_TOKEN gh auth token) || return
  env -u GITHUB_TOKEN GH_TOKEN="$token" "$HOME/.local/share/codex-account/bin/codex" "$@"
}
```

※ `--prefix` を変更した場合は、呼び出し先を `<prefix>/share/codex-account/bin/codex` に合わせて変更してください。

## 最初の設定

初期設定には`default`アカウントだけがあり、通常の`~/.codex`を使います。
追加アカウントはコマンドで作成できます。

```bash
codex-account add work --label "Work" --path "$HOME/src/work"
codex-account login work
```

まとめて追加・ログインする場合はこちらです。

```bash
codex-account login work --label "Work" --path "$HOME/src/work"
```

以後はディレクトリに応じて自動選択されます。

```bash
cd "$HOME/src/work/project-a"
codex
```

一時的にアカウントを指定することもできます。

```bash
codex --account work
codex --account=work exec "テストを実行して"
CODEX_ACCOUNT=work codex
```

`codex -C DIR`と`codex exec -C DIR`の`DIR`も選択対象になります。

アカウント選択はCodexプロセスの起動時に行います。起動後に別ディレクトリへ移動しても、
そのセッションの認証は切り替わりません。対象ディレクトリで起動するか、`-C DIR`または
`--account NAME`を指定してください。

ルーターから起動したCodexでは、子プロセスがさらに`codex`を起動した場合もルーターを
経由します。レビューランチャーなどが独自に`CODEX_HOME`を設定しても、子Codexは
カレントディレクトリまたは明示指定に基づいて改めてアカウントを選択します。

## 設定ファイル

`~/.config/codex-accounts/config.toml`を直接編集しても構いません。

```toml
version = 1
default_account = "personal"
announce = true
codex_binary = "/absolute/path/to/codex"
shared_home = "$HOME/.codex"

[accounts.personal]
label = "Personal"
home = "$HOME/.codex"

[accounts.work]
label = "Work"
home = "$HOME/.codex/auth-work"

[accounts.client_a]
label = "Client A"
home = "$HOME/.codex/auth-client-a"

[paths]
"$HOME/src/company" = "work"
"$HOME/src/company/client-a" = "client_a"
```

パス規則は最長一致です。この例では`~/src/company/client-a`配下だけ`client_a`、
その他の`~/src/company`配下は`work`が選ばれます。どの規則にも一致しなければ
`default_account`を使います。

環境変数でも一時的に変更できます。

- `CODEX_ACCOUNT`: 起動するアカウント名。この1回の選択で消費され、子プロセスへは引き継ぎません
- `CODEX_ACCOUNT_ACTIVE`: ルーターが選択したアカウント名（読み取り用）
- `CODEX_ACCOUNTS_CONFIG`: 設定ファイルの場所
- `CODEX_ACCOUNT_REAL_CODEX`: Codex本体の場所

## 管理コマンド

```bash
codex-account list
codex-account which "$PWD"
codex-account status --all
codex-account prepare
codex-account add NAME [--label LABEL] [--home DIR] [--path DIR]
codex-account map NAME DIR
codex-account login [NAME] [--device-auth]
codex-account logout [NAME] --yes
codex-account doctor [NAME]
codex-account probe [NAME] --yes
```

`status`はtokenそのものを表示せず、有効期限とrefresh tokenの有無だけを読み取ります。
`probe --yes`だけはモデル呼び出しを1回行い、自動refreshを含む実通信経路を確認します。
`logout`は認証を削除するため、`--yes`を必須にしています。

## 非対話シェルでの切り替え（install-shim）

`shell-init` の関数は対話シェルでしか効かない。`nohup bash -c "codex exec …"` や各種エージェントが起動する非対話シェルでは、mise が PATH の先頭に node を入れていると `codex` が npm の実体に直接解決され、アカウント切り替えを通らずに既定の `~/.codex` で動いてしまう。

```sh
codex-account install-shim          # npm の codex 実行ファイルを wrapper 経由の shim に置換
codex-account install-shim --check  # 置換済みかだけ確認（未置換なら exit 1）
codex-account doctor                # shim の状態も表示する
```

shim は `~/.local/share/codex-account/bin/codex`（wrapper）を exec するだけで、wrapper は `codex_binary`（既定は `codex-raw` = node + codex.js 直叩き）で実体を起動するため再帰しない。`npm i -g @openai/codex` で更新すると symlink に戻るので、更新後に `install-shim` を再実行する。

## セッションについて

`codex resume` は登録済みの全アカウントから、現在の作業ディレクトリのセッションを
検索します。`fzf` の一覧で選ぶと、保存元のアカウントで再開します。

- `codex resume --all`: 全ディレクトリから選択
- `codex resume <IDまたは名前>`: セッションを指定して再開
- `codex resume --last`: 現在のディレクトリの最新セッションを再開。`--all` と併用可能
- `codex --account fullerene resume`: 検索するアカウントを限定

既定では対話セッションを表示します。`--include-non-interactive` でexec等も対象にします。
選択画面には `fzf` が必要です。ID指定と `--last` には不要です。
検索は各アカウントのSQLite索引を読み取り専用で参照し、履歴本文の走査・コピー・DB統合は行いません。
DBの読み取り失敗や同名・同IDの曖昧さはエラーにし、別のセッションへ自動的に切り替えません。

## プラグインの同期

ローカルの設定とファイルは共有しますが、リモートプラグインのインストール状態はアカウント別です。
`codex-account plugins-sync` で不足分を確認し、`codex-account plugins-sync --apply` で登録済みアカウント間の不足分を追加できます。
いずれかのアカウントにインストール済みのリモートプラグインを対象にし、削除や認証情報のコピーは行いません。
外部サービスへの接続が必要な場合は対象を表示します。通常のCodex起動時には自動同期しません。

## Claude Code のアカウント切り替え

本機能は、Claude Code 向けのアカウント切り替えを行う独立したルーターを提供します。
動作にはインストール済みの Claude Code、Bash、Python 3.11 以上が必要です。
インストールは `./install-claude.sh --shell-hook` を実行し、`exec "$SHELL" -l` でシェルを再読み込みします（現在のシェルのみで有効化する場合は `eval "$(claude-account shell-init)"`）。
インストーラーは `--prefix`、`--config`、`--claude-binary` オプションに対応します。
ルーター本体は `~/.local/share/claude-account/bin` に配置され、`~/.local/bin/claude-account` へシンボリックリンクされます。
ネイティブの `~/.local/bin/claude` は変更されないため、公式アップデータによる新しいリンク先が起動ごとにそのまま反映されます。
起動には `claude` のリンクパスを使い、Herdrなどがプロセス名からClaudeを識別できるようにします。

アカウントの認証対象は Claude サブスクリプションの OAuth ログインです（[公式ドキュメント](https://code.claude.com/docs/en/authentication#log-in-with-multiple-accounts)）。
`claude-account login work --label "Work" --path "$HOME/src/work"` を実行すると、必要に応じて追加アカウントを作成し、公式ブラウザログイン（`auth login --claudeai`）を開始します（`--email` や `--sso` にも対応）。
既存のログインはデフォルトとして保持され、ネイティブの `~/.claude` では `CLAUDE_CONFIG_DIR` が未設定（UNSET）のまま維持されます（明示的に設定するとグローバルメタデータの保存場所が変わるため）。
これにより既存の `~/.claude.json` がそのまま使われます（元々明示的な `CLAUDE_CONFIG_DIR` が設定されていた場合はそのモードが維持されます）。
設定ファイルは `~/.config/claude-accounts/config.toml`（バージョン 1）で管理され、環境変数 `CLAUDE_ACCOUNTS_CONFIG` や `CLAUDE_ACCOUNT_REAL_CLAUDE` で上書き可能です。

アカウントの指定には `claude --account work`、`claude --account=work -p "..."`、または `CLAUDE_ACCOUNT=work claude` を使用します（`--account` は必ず先頭に指定する必要があります）。
アカウント解決の優先順位は、明示的引数 > 環境変数 `CLAUDE_ACCOUNT` > `exact_paths` > ディレクトリパスの最長一致 > `default_account` です。
アカウントはプロセス起動時に決定され、ネストして起動された子プロセスの Claude はカレントディレクトリに基づいて再選択を行い、親プロセスの一度限りの `CLAUDE_ACCOUNT` 指定は継承しません。

主なコマンド操作:

- アカウント追加とパスマッピング: `claude-account add work --path "$HOME/src/work"`、`claude-account map work DIR`
- 一覧表示と判定: `claude-account list`、`claude-account which "$PWD"`
- 状態確認とログアウト: `claude-account status --all`、`claude-account status work --json`、`claude-account logout work --yes`
- 共有項目の同期: `claude-account prepare`

追加アカウント `work` の設定は `~/.claude-work` に保存されます。
元ファイルが存在する場合、`settings.json`、`CLAUDE.md`、`skills`、`commands`、`agents`、`plugins`、`hooks`、`keybindings.json`、`output-styles` がシンボリックリンクで共有されます（既存ファイルは上書きされません）。
`prepare` コマンドで新規共有項目をリンクできるほか、起動時にも選択アカウントに対して prepare が行われます。
一方、認証情報（`.credentials.json`）、グローバルメタデータ（`.claude.json`）、会話履歴やプロジェクト情報はアカウントごとに分離され、リンクや複製は行われません。
そのため、`.claude.json` 内のユーザー範囲 MCP 定義はアカウントごとに追加設定が必要です。

環境変数に設定された API キー、トークン、プロバイダ指定や `settings.json` の `apiKeyHelper` は、保存されたブラウザログインより優先される場合があります。
ルーターは競合する環境変数の変数名のみを警告し（値は非表示）、外部認証情報を削除しません。
外部認証情報で上書きされている場合、アカウント間の完全な隔離は保証されません。
現在アクティブな認証情報は公式の `auth status` に委譲する `status` サブコマンドで確認できます。

### Claude Code の会話を再開する

`claude --resume`（`-r`）は、現在のディレクトリで始めた会話を全アカウントから集め、更新順に `fzf` で表示します。
選ぶと、その会話を保存したアカウントで Claude Code が起動します。

- `claude --resume --all` で全ディレクトリの会話を表示します。
- `claude --resume <IDまたは名前>` は全ディレクトリから完全一致で検索します。名前が一致しない場合は、対話時にその文字列で一覧を絞り込みます。
- `claude --continue`（`-c`）は現在のディレクトリで最後に更新された会話を開きます。
- `claude --account work --resume` や `CLAUDE_ACCOUNT=work claude -c` で検索先を限定できます。

一覧と名前の検索には、各アカウントの `projects` 配下にある JSONL の先頭と末尾を最大 64 KiB ずつ読みます。
同名の会話が複数ある場合は ID を、同じ ID が複数のアカウントにある場合は `--account` を指定してください。

## 開発

```bash
make test
```

テストは一時HOMEと偽のCodex CLIとClaude Codeを使い、実際の認証情報やモデル呼び出しには触れません。
