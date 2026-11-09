#!/usr/bin/env bash

set -euo pipefail

repository_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
test_root="$(mktemp -d)"
trap 'rm -rf -- "${test_root}"' EXIT

fake_codex="${test_root}/real-codex"
cat >"${fake_codex}" <<'EOF'
#!/usr/bin/env bash
printf 'CODEX_HOME=%s\n' "${CODEX_HOME-}"
printf 'CODEX_ACCOUNT=%s\n' "${CODEX_ACCOUNT-}"
printf 'CODEX_ACCOUNT_ACTIVE=%s\n' "${CODEX_ACCOUNT_ACTIVE-}"
printf 'CODEX_COMMAND=%s\n' "$(command -v codex || true)"
printf 'ARGS=%s\n' "$*"
if [[ "${GH_TOKEN-}" == test-gh-token && ! -v GITHUB_TOKEN ]]; then
  printf 'GITHUB_AUTH=preserved\n'
fi
EOF
chmod 0755 "${fake_codex}"

test_home="${test_root}/home"
install_prefix="${test_root}/prefix"
config_path="${test_root}/config/config.toml"
mkdir -p "${test_home}" "${install_prefix}/bin"
ln -s "${fake_codex}" "${install_prefix}/bin/codex"

HOME="${test_home}" SHELL=/bin/bash \
  "${repository_dir}/install.sh" \
  --prefix "${install_prefix}" \
  --config "${config_path}" \
  --codex-binary "${fake_codex}" \
  --shell-hook >/dev/null

router_dir="${install_prefix}/share/codex-account/bin"
grep -F 'default_account = "default"' "${config_path}" >/dev/null
grep -F '# >>> codex-account-manager >>>' "${test_home}/.bashrc" >/dev/null
# ~/.local/bin/codex はCodexのアップデーターのものなので触らない。
test -L "${install_prefix}/bin/codex"
test "$(readlink -- "${install_prefix}/bin/codex")" = "${fake_codex}"
test "$(readlink -- "${install_prefix}/bin/codex-account")" = "${router_dir}/codex-account"
test -x "${router_dir}/codex"
test -f "${router_dir}/codex_resume.py"
test ! -e "${install_prefix}/bin/codex_resume.py"

output="$({
  env -u CODEX_ACCOUNT HOME="${test_home}" CODEX_ACCOUNTS_CONFIG="${config_path}" \
    "${router_dir}/codex" --version
} 2>/dev/null)"
grep -F "CODEX_HOME=${test_home}/.codex" <<<"${output}" >/dev/null
grep -Fx 'CODEX_ACCOUNT=' <<<"${output}" >/dev/null
grep -F 'CODEX_ACCOUNT_ACTIVE=default' <<<"${output}" >/dev/null
# 子プロセスの codex もルーターに解決される。
grep -F "CODEX_COMMAND=${router_dir}/codex" <<<"${output}" >/dev/null
grep -F 'ARGS=-c cli_auth_credentials_store="file" --version' <<<"${output}" >/dev/null

explicit_output="$({
  CODEX_ACCOUNT=ignored HOME="${test_home}" CODEX_ACCOUNTS_CONFIG="${config_path}" \
    "${router_dir}/codex" --account=default --version
} 2>/dev/null)"
grep -Fx 'CODEX_ACCOUNT=' <<<"${explicit_output}" >/dev/null
grep -F 'CODEX_ACCOUNT_ACTIVE=default' <<<"${explicit_output}" >/dev/null
grep -F 'ARGS=-c cli_auth_credentials_store="file" --version' <<<"${explicit_output}" >/dev/null

resume_help_output="$({
  env -u CODEX_ACCOUNT HOME="${test_home}" CODEX_ACCOUNTS_CONFIG="${config_path}" \
    "${router_dir}/codex" resume --help
} 2>/dev/null)"
grep -F 'ARGS=-c cli_auth_credentials_store="file" resume --help' <<<"${resume_help_output}" >/dev/null

# shell-init 後は、bin/codex が本体を指していても codex がルーターを通る。
shell_output="$({
  env -u CODEX_ACCOUNT HOME="${test_home}" CODEX_ACCOUNTS_CONFIG="${config_path}" \
    PATH="${install_prefix}/bin:${router_dir}:/usr/bin:/bin" bash -c '
      eval "$("$1" shell-init)"
      bash -c "codex --version"
    ' _ "${install_prefix}/bin/codex-account"
} 2>/dev/null)"
grep -F 'CODEX_ACCOUNT_ACTIVE=default' <<<"${shell_output}" >/dev/null
grep -F "CODEX_COMMAND=${router_dir}/codex" <<<"${shell_output}" >/dev/null

# ルーターが PATH に連続して入っていても1つにまとめる。
dedup_path="$(
  HOME="${test_home}" CODEX_ACCOUNTS_CONFIG="${config_path}" \
    PATH="${router_dir}:${router_dir}:/usr/bin:${router_dir}:/bin" bash -c '
      eval "$("$1" shell-init)"; printf "%s" "${PATH}"
    ' _ "${install_prefix}/bin/codex-account"
)"
test "${dedup_path}" = "${router_dir}:/usr/bin:/bin"

# 独自関数は新しいルーターを直接呼び、GitHub認証を渡す。
# PATH-onlyへの切替・再インストール後も関数と子シェルのルーティングを維持する。
custom_home="${test_root}/custom-home"
custom_prefix="${custom_home}/.local"
custom_config="${custom_home}/.config/codex-accounts/config.toml"
mkdir -p "${custom_prefix}/bin"
cat >"${custom_prefix}/bin/gh" <<'EOF'
#!/usr/bin/env bash
printf 'test-gh-token\n'
EOF
chmod 0755 "${custom_prefix}/bin/gh"
cat >"${custom_home}/.bashrc" <<'EOF'
codex() {
  local token
  local codex_wrapper="$HOME/.local/share/codex-account/bin/codex"
  token="$(env -u GH_TOKEN -u GITHUB_TOKEN gh auth token)" || return
  env -u GITHUB_TOKEN GH_TOKEN="$token" "$codex_wrapper" "$@"
}
EOF
HOME="${custom_home}" SHELL=/bin/bash "${repository_dir}/install.sh" \
  --prefix "${custom_prefix}" --config "${custom_config}" \
  --codex-binary "${fake_codex}" --shell-hook >/dev/null
for attempt in 1 2; do
  HOME="${custom_home}" SHELL=/bin/bash "${repository_dir}/install.sh" \
    --prefix "${custom_prefix}" --config "${custom_config}" \
    --shell-hook=path-only >/dev/null
done
test "$(grep -cF '# >>> codex-account-manager >>>' "${custom_home}/.bashrc")" = 1
grep -F 'shell-init --path-only' "${custom_home}/.bashrc" >/dev/null
# アップデーターが従来のパスを本体へのリンクにしても迂回しない。
ln -s "${fake_codex}" "${custom_prefix}/bin/codex"
custom_output="$({
  env -u CODEX_ACCOUNT -u GH_TOKEN HOME="${custom_home}" GITHUB_TOKEN=stale-test-token \
    CODEX_ACCOUNTS_CONFIG="${custom_config}" PATH="${custom_prefix}/bin:/usr/bin:/bin" \
    bash --noprofile --norc -ec '
      source "$HOME/.bashrc"
      before=$(declare -f codex)
      eval "$("$HOME/.local/bin/codex-account" shell-init --path-only)"
      test "$(declare -f codex)" = "$before"
      codex --account=default --version
    '
} 2>/dev/null)"
grep -F 'GITHUB_AUTH=preserved' <<<"${custom_output}" >/dev/null
grep -F 'CODEX_ACCOUNT_ACTIVE=default' <<<"${custom_output}" >/dev/null
grep -F 'ARGS=-c cli_auth_credentials_store="file" --version' <<<"${custom_output}" >/dev/null
custom_child_output="$({
  env -u CODEX_ACCOUNT HOME="${custom_home}" CODEX_ACCOUNTS_CONFIG="${custom_config}" \
    PATH="${custom_prefix}/bin:/usr/bin:/bin" bash --noprofile --norc -ec '
      source "$HOME/.bashrc"
      bash --noprofile --norc -c "codex --version"
    '
} 2>/dev/null)"
grep -F 'CODEX_ACCOUNT_ACTIVE=default' <<<"${custom_child_output}" >/dev/null
grep -F "CODEX_COMMAND=${custom_prefix}/share/codex-account/bin/codex" <<<"${custom_child_output}" >/dev/null

# 相対 --prefix でも絶対パスのリンクになる。
(cd "${test_root}" && HOME="${test_home}" "${repository_dir}/install.sh" \
  --prefix relative --config "${config_path}" >/dev/null)
test "$(readlink -- "${test_root}/relative/bin/codex-account")" = "${test_root}/relative/share/codex-account/bin/codex-account"
"${test_root}/relative/bin/codex-account" --help >/dev/null

# 設定の新規作成時、PATH 上の shim や旧ラッパーは Codex 本体として採用しない。
detect_dir="${test_root}/detect"
mkdir -p "${detect_dir}/shim" "${detect_dir}/wrapper" "${detect_dir}/real"
printf '#!/usr/bin/env bash\n# codex-account shim: test\nexit 1\n' >"${detect_dir}/shim/codex"
install -m 0755 "${repository_dir}/bin/codex" "${detect_dir}/wrapper/codex"
chmod 0755 "${detect_dir}/shim/codex"
ln -s "${fake_codex}" "${detect_dir}/real/codex"
HOME="${test_home}" PATH="${detect_dir}/shim:${detect_dir}/wrapper:${detect_dir}/real:/usr/bin:/bin" \
  "${repository_dir}/install.sh" --prefix "${detect_dir}/prefix" \
  --config "${detect_dir}/config.toml" >/dev/null
grep -F "codex_binary = \"${detect_dir}/real/codex\"" "${detect_dir}/config.toml" >/dev/null

# 旧版の配置（bin/codex が旧ラッパー）からの更新でも旧ラッパーは残り、動作する。
legacy_prefix="${test_root}/legacy"
mkdir -p "${legacy_prefix}/bin"
install -m 0755 "${repository_dir}/bin/codex" "${legacy_prefix}/bin/codex"
install -m 0755 "${repository_dir}/bin/codex-account" "${legacy_prefix}/bin/codex-account"
install -m 0644 "${repository_dir}/bin/codex_resume.py" "${legacy_prefix}/bin/codex_resume.py"
HOME="${test_home}" "${repository_dir}/install.sh" \
  --prefix "${legacy_prefix}" --config "${config_path}" >/dev/null
test -f "${legacy_prefix}/bin/codex" && test ! -L "${legacy_prefix}/bin/codex"
test ! -e "${legacy_prefix}/bin/codex_resume.py"
legacy_output="$({
  env -u CODEX_ACCOUNT HOME="${test_home}" CODEX_ACCOUNTS_CONFIG="${config_path}" \
    "${legacy_prefix}/bin/codex" --version
} 2>/dev/null)"
grep -F 'CODEX_ACCOUNT_ACTIVE=default' <<<"${legacy_output}" >/dev/null
grep -F "CODEX_COMMAND=${legacy_prefix}/share/codex-account/bin/codex" <<<"${legacy_output}" >/dev/null

printf '\n# keep-me\n' >>"${config_path}"
# 設定ファイルがあれば Codex 本体の検出は不要。
HOME="${test_home}" PATH="/usr/bin:/bin" \
  "${repository_dir}/install.sh" \
  --prefix "${install_prefix}" \
  --config "${config_path}" >/dev/null
grep -F '# keep-me' "${config_path}" >/dev/null

echo "installer smoke test: ok"
