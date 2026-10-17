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

- `~/.local/bin/codex-account`: 管理CLI
- `~/.local/bin/codex`: Codexを管理CLIへ渡すラッパー
- `~/.config/codex-accounts/config.toml`: ユーザー固有設定（初回のみ）

`--shell-hook`は`~/.bashrc`または`~/.zshrc`へ短い管理ブロックを追加します。
mise、asdf、npmなどがPATHの先頭を変更しても、ラッパーを確実に呼ぶためのものです。
設定ファイルがすでにある場合、インストーラーは上書きしません。既存の同名実行ファイルを
更新する場合は、`~/.local/share/codex-account/backups/`へ退避します。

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

## 開発

```bash
make test
```

テストは一時HOMEと偽のCodex CLIを使い、実際の認証情報やモデル呼び出しには触れません。
