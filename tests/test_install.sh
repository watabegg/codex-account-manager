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

grep -F 'default_account = "default"' "${config_path}" >/dev/null
grep -F '# >>> codex-account-manager >>>' "${test_home}/.bashrc" >/dev/null
test ! -L "${install_prefix}/bin/codex"
test -f "${install_prefix}/bin/codex_resume.py"
backup_link="$(find "${install_prefix}/share/codex-account/backups" -type l -name 'codex.*' -print -quit)"
test -n "${backup_link}"
test "$(readlink -- "${backup_link}")" = "${fake_codex}"

output="$({
  env -u CODEX_ACCOUNT HOME="${test_home}" CODEX_ACCOUNTS_CONFIG="${config_path}" \
    "${install_prefix}/bin/codex" --version
} 2>/dev/null)"
grep -F "CODEX_HOME=${test_home}/.codex" <<<"${output}" >/dev/null
grep -Fx 'CODEX_ACCOUNT=' <<<"${output}" >/dev/null
grep -F 'CODEX_ACCOUNT_ACTIVE=default' <<<"${output}" >/dev/null
grep -F "CODEX_COMMAND=${install_prefix}/bin/codex" <<<"${output}" >/dev/null
grep -F 'ARGS=-c cli_auth_credentials_store="file" --version' <<<"${output}" >/dev/null

explicit_output="$({
  CODEX_ACCOUNT=ignored HOME="${test_home}" CODEX_ACCOUNTS_CONFIG="${config_path}" \
    "${install_prefix}/bin/codex" --account=default --version
} 2>/dev/null)"
grep -Fx 'CODEX_ACCOUNT=' <<<"${explicit_output}" >/dev/null
grep -F 'CODEX_ACCOUNT_ACTIVE=default' <<<"${explicit_output}" >/dev/null
grep -F 'ARGS=-c cli_auth_credentials_store="file" --version' <<<"${explicit_output}" >/dev/null

resume_help_output="$({
  env -u CODEX_ACCOUNT HOME="${test_home}" CODEX_ACCOUNTS_CONFIG="${config_path}" \
    "${install_prefix}/bin/codex" resume --help
} 2>/dev/null)"
grep -F 'ARGS=-c cli_auth_credentials_store="file" resume --help' <<<"${resume_help_output}" >/dev/null

shell_init_output="$(
  HOME="${test_home}" CODEX_ACCOUNTS_CONFIG="${config_path}" \
    "${install_prefix}/bin/codex-account" shell-init
)"
grep -F "${install_prefix}/bin/codex" <<<"${shell_init_output}" >/dev/null

printf '\n# keep-me\n' >>"${config_path}"
HOME="${test_home}" \
  "${repository_dir}/install.sh" \
  --prefix "${install_prefix}" \
  --config "${config_path}" \
  --codex-binary "${fake_codex}" >/dev/null
grep -F '# keep-me' "${config_path}" >/dev/null

echo "installer smoke test: ok"
