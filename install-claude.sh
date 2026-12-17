#!/usr/bin/env bash
set -euo pipefail
repository_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
python3 - "${repository_dir}" "$@" <<'PY'
import argparse
import json
import os
import shlex
import shutil
import sys
import tempfile
import time
import tomllib
from pathlib import Path

repository = Path(sys.argv[1])
parser = argparse.ArgumentParser(description="Claude Code のアカウント切り替えをインストール")
parser.add_argument("--prefix", default=str(Path.home() / ".local"))
parser.add_argument("--config", default=os.environ.get("CLAUDE_ACCOUNTS_CONFIG", str(Path.home() / ".config/claude-accounts/config.toml")))
parser.add_argument("--claude-binary", default=os.environ.get("CLAUDE_ACCOUNT_REAL_CLAUDE"))
parser.add_argument("--shell-hook", action="store_true")
args = parser.parse_args(sys.argv[2:])
prefix = Path(args.prefix).expanduser().absolute()
config = Path(args.config).expanduser().absolute()
router = prefix / "share/claude-account/bin"
manager = prefix / "bin/claude-account"
binary = args.claude_binary
if not binary and config.is_file():
    binary = tomllib.loads(config.read_text()).get("claude_binary")
if not binary:
    # Native installer の ~/.local/bin/claude は残し、更新後のリンクも使う。
    for entry in os.get_exec_path():
        candidate = Path(entry) / "claude"
        if candidate.is_file() and os.access(candidate, os.X_OK) and candidate.resolve() != (router / "claude").resolve():
            binary = str(candidate)
            break
if not binary:
    parser.error("Claude CLI本体を検出できません。--claude-binary を指定してください")
binary = Path(os.path.expandvars(binary)).expanduser().absolute()
if not binary.is_file() or not os.access(binary, os.X_OK):
    parser.error("--claude-binary に実行可能なClaude CLI本体を指定してください")
if binary.resolve() in ((router / "claude").resolve(), manager.resolve(), (repository / "bin/claude").resolve()):
    parser.error("--claude-binary にルーター自身は指定できません")

backup = prefix / "share/claude-account/backups"
stamp = f"{time.time_ns()}"

def backup_existing(path):
    if path.exists() or path.is_symlink():
        backup.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copy2(path, backup / f"{path.name}.{stamp}", follow_symlinks=False)

router.mkdir(parents=True, exist_ok=True)
manager.parent.mkdir(parents=True, exist_ok=True)
for name in ("resume_picker.py", "claude_resume.py", "claude-account", "claude"):
    target = router / name
    source = repository / "bin" / name
    if target.is_symlink() or (target.exists() and target.read_bytes() != source.read_bytes()):
        backup_existing(target)
    descriptor, temporary_name = tempfile.mkstemp(dir=router, prefix=f".{name}.")
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(source.read_bytes())
    Path(temporary_name).chmod(0o644 if name.endswith(".py") else 0o755)
    os.replace(temporary_name, target)
if not manager.is_symlink() or manager.resolve() != (router / "claude-account").resolve():
    backup_existing(manager)
    temporary = manager.with_name(f".claude-account.{stamp}")
    temporary.symlink_to(router / "claude-account")
    os.replace(temporary, manager)
if not config.exists():
    config.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    current = os.environ.get("CLAUDE_CONFIG_DIR")
    home = str(Path(current).expanduser().resolve()) if current else str(Path.home() / ".claude")
    content = (
        f'version = 1\ndefault_account = "default"\nannounce = true\n'
        f'claude_binary = {json.dumps(str(binary))}\nshared_home = {json.dumps(home)}\n\n'
        f'[accounts.default]\nlabel = "Default"\nhome = {json.dumps(home)}\n'
        f'native = {"false" if current else "true"}\n\n[paths]\n'
    )
    descriptor, temporary_name = tempfile.mkstemp(dir=config.parent, prefix=".config.")
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(content)
    os.replace(temporary_name, config)
if args.shell_hook:
    rc = Path.home() / (".zshrc" if Path(os.environ.get("SHELL", "bash")).name == "zsh" else ".bashrc")
    begin = "# >>> claude-account-manager >>>"
    end = "# <<< claude-account-manager <<<"
    block = f'{begin}\nexport CLAUDE_ACCOUNTS_CONFIG={shlex.quote(str(config))}\neval "$(%s shell-init)"\n{end}' % shlex.quote(str(manager))
    current = rc.read_text(encoding="utf-8") if rc.exists() else ""
    start = current.find(begin)
    finish = current.find(end, start) if start >= 0 else -1
    if start >= 0 and finish >= 0:
        updated = current[:start] + block + current[finish + len(end):]
    else:
        updated = current.rstrip() + "\n\n" + block + "\n"
    rc.write_text(updated, encoding="utf-8")
    print(f"shell hook: {rc}")
print(f"installed: {manager}")
print(f"config: {config}")
print(f'eval "$(%s shell-init)"' % shlex.quote(str(manager)))
PY
