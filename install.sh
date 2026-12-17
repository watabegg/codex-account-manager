#!/usr/bin/env bash

set -euo pipefail

repository_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
install_prefix="${PREFIX:-${HOME}/.local}"
config_path="${CODEX_ACCOUNTS_CONFIG:-${HOME}/.config/codex-accounts/config.toml}"
codex_binary="${CODEX_ACCOUNT_REAL_CODEX:-}"
install_shell_hook=false
shell_hook_path_only=false

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

Options:
  --prefix DIR          インストール先（既定: ~/.local）
  --config FILE         設定ファイル（既定: ~/.config/codex-accounts/config.toml）
  --codex-binary FILE   Codex CLI本体のパス（通常は自動検出）
  --shell-hook          ~/.bashrc または ~/.zshrc にルーターを有効化する行を追加
  --shell-hook=path-only 既存のcodex関数やaliasを残し、PATHだけを設定
  -h, --help            このヘルプを表示
EOF
}

while (($#)); do
  case "$1" in
    --prefix)
      [[ $# -ge 2 ]] || { echo "install: --prefix requires a value" >&2; exit 2; }
      install_prefix="$2"
      shift 2
      ;;
    --config)
      [[ $# -ge 2 ]] || { echo "install: --config requires a value" >&2; exit 2; }
      config_path="$2"
      shift 2
      ;;
    --codex-binary)
      [[ $# -ge 2 ]] || { echo "install: --codex-binary requires a value" >&2; exit 2; }
      codex_binary="$2"
      shift 2
      ;;
    --shell-hook)
      install_shell_hook=true
      shell_hook_path_only=false
      shift
      ;;
    --shell-hook=path-only)
      install_shell_hook=true
      shell_hook_path_only=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "install: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if ! command -v python3 >/dev/null 2>&1; then
  echo "install: Python 3.11以降が必要です" >&2
  exit 1
fi

if ! python3 -c 'import sys, tomllib; raise SystemExit(sys.version_info < (3, 11))'; then
  echo "install: Python 3.11以降が必要です" >&2
  exit 1
fi

if [[ "${install_prefix}" != /* ]]; then
  install_prefix="${PWD}/${install_prefix}"
fi
bin_dir="${install_prefix}/bin"
router_dir="${install_prefix}/share/codex-account/bin"
manager_link="${bin_dir}/codex-account"
wrapper_target="${router_dir}/codex"
legacy_resume="${bin_dir}/codex_resume.py"

is_router_wrapper() {
  # ラッパー本体と install-shim が置く shim のどちらも Codex 本体ではない。
  [[ -f "$1" ]] && grep -qE 'codex wrapper: missing account manager|# codex-account shim' "$1" 2>/dev/null
}

# codex_binary は設定ファイルを新規作成するときだけ使う。
if [[ ! -e "${config_path}" ]]; then
  if [[ -z "${codex_binary}" ]]; then
    while IFS= read -r candidate; do
      if ! is_router_wrapper "${candidate}"; then
        codex_binary="${candidate}"
        break
      fi
    done < <(type -aP codex || true)
  fi
  if [[ -z "${codex_binary}" || ! -x "${codex_binary}" ]]; then
    echo "install: Codex CLI本体を検出できません" >&2
    echo "install: --codex-binary /path/to/codex を指定してください" >&2
    exit 1
  fi
  if is_router_wrapper "${codex_binary}"; then
    echo "install: --codex-binary にルーターのラッパーは指定できません" >&2
    exit 1
  fi
fi

config_dir="$(dirname -- "${config_path}")"
mkdir -p "${bin_dir}" "${router_dir}"
if [[ ! -d "${config_dir}" ]]; then
  mkdir -p "${config_dir}"
  chmod 0700 "${config_dir}"
fi

backup_dir="${install_prefix}/share/codex-account/backups"
timestamp="$(date -u +%Y%m%dT%H%M%SZ)-$$"
backup() {
  mkdir -p "${backup_dir}"
  chmod 0700 "${backup_dir}"
  cp -pP -- "$1" "${backup_dir}/$(basename -- "$1").${timestamp}"
  echo "backup: $1"
}

# ルーター実体は ~/.local/bin の外に置く。~/.local/bin/codex は
# Codex standalone版のアップデーターが自分のリンクで上書きするため。
for name in resume_picker.py codex_resume.py codex-account codex; do
  source_file="${repository_dir}/bin/${name}"
  target="${router_dir}/${name}"
  if [[ -L "${target}" ]] || { [[ -e "${target}" ]] && ! cmp -s "${source_file}" "${target}"; }; then
    backup "${target}"
  fi
  mode=0755
  [[ "${name}" == *.py ]] && mode=0644
  temporary="${router_dir}/.${name}.tmp-$$"
  install -m "${mode}" "${source_file}" "${temporary}"
  mv -f -- "${temporary}" "${target}"
done

if [[ "$(readlink -- "${manager_link}" 2>/dev/null || true)" != "${router_dir}/codex-account" ]]; then
  if [[ -e "${manager_link}" || -L "${manager_link}" ]]; then
    backup "${manager_link}"
  fi
  ln -sfn -- "${router_dir}/codex-account" "${manager_link}.tmp-$$"
  mv -fT -- "${manager_link}.tmp-$$" "${manager_link}"
fi

# 旧版が ~/.local/bin に置いた codex_resume.py は使われなくなるので片付ける。
# ~/.local/bin/codex は触らない。旧ラッパーなら codex-account のリンク経由で
# 引き続き動き、Codexのアップデーターに置き換えられても問題ない。
if [[ -f "${legacy_resume}" && ! -L "${legacy_resume}" ]]; then
  backup "${legacy_resume}"
  rm -f -- "${legacy_resume}"
fi

if [[ ! -e "${config_path}" ]]; then
  python3 - "${repository_dir}/config/config.example.toml" "${config_path}" "${codex_binary}" <<'PY'
import json
import os
import pathlib
import sys

template_path = pathlib.Path(sys.argv[1])
destination = pathlib.Path(sys.argv[2])
codex_binary = str(pathlib.Path(sys.argv[3]).expanduser().absolute())
text = template_path.read_text(encoding="utf-8")
text = text.replace('"@CODEX_BINARY@"', json.dumps(codex_binary, ensure_ascii=False))
temporary = destination.with_name(f".{destination.name}.tmp-{os.getpid()}")
temporary.write_text(text, encoding="utf-8")
temporary.chmod(0o600)
os.replace(temporary, destination)
PY
  echo "created: ${config_path}"
else
  echo "kept: ${config_path}"
fi

if [[ "${install_shell_hook}" == true ]]; then
  shell_name="$(basename -- "${SHELL:-bash}")"
  if [[ "${shell_name}" == "zsh" ]]; then
    shell_rc="${HOME}/.zshrc"
  else
    shell_rc="${HOME}/.bashrc"
  fi
  python3 - "${shell_rc}" "${manager_link}" "${shell_hook_path_only}" <<'PY'
import pathlib
import shlex
import sys

rc_path = pathlib.Path(sys.argv[1])
manager = shlex.quote(sys.argv[2])
begin = "# >>> codex-account-manager >>>"
end = "# <<< codex-account-manager <<<"
options = " --path-only" if sys.argv[3] == "true" else ""
block = f'{begin}\neval "$({manager} shell-init{options})"\n{end}'
current = rc_path.read_text(encoding="utf-8") if rc_path.exists() else ""
start = current.find(begin)
finish = current.find(end, start + len(begin)) if start >= 0 else -1
if start >= 0 and finish >= 0:
    finish += len(end)
    suffix = current[finish:].lstrip("\n")
    updated = current[:start].rstrip() + "\n\n" + block + "\n"
    if suffix:
        updated += suffix
else:
    updated = current.rstrip() + "\n\n" + block + "\n"
rc_path.write_text(updated, encoding="utf-8")
PY
  echo "shell hook: ${shell_rc}"
fi

echo
echo "installed: ${manager_link} -> ${router_dir}/codex-account"
echo "wrapper:   ${wrapper_target}"
echo "config:    ${config_path}"
echo
echo "次の確認コマンド:"
echo "  ${manager_link} list"
echo "  ${manager_link} add work --path \"${HOME}/src/work\""
if [[ "${install_shell_hook}" == false ]] \
  && ! grep -qsF '# >>> codex-account-manager >>>' "${HOME}/.bashrc" "${HOME}/.zshrc"; then
  echo
  echo "ラッパーをPATHの先頭に置くため、次をシェル設定へ追加してください:"
  printf '  eval "$(%q shell-init)"\n' "${manager_link}"
fi
