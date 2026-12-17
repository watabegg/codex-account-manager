"""Route local Claude Code sessions without sharing transcripts or credentials."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from resume_picker import ResumeError, pick_session


UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)
WINDOW = 64 * 1024
# A required option value can itself be the literal string "--resume".
VALUE_OPTIONS = {
    "--agent", "--agents", "--append-system-prompt", "--autocompact", "--debug-file",
    "--effort", "--environment", "--fallback-model", "--input-format", "--json-schema",
    "--max-budget-usd", "--model", "-n", "--name", "--output-format", "--permission-mode",
    "--permission-prompts", "--plugin-dir", "--plugin-url", "--remote-control-session-name-prefix",
    "--session-id", "--setting-sources", "--settings", "--system-prompt", "--system-prompt-snapshot",
}


@dataclass(frozen=True)
class Session:
    account: str
    path: Path
    cwd: str
    updated_at_ms: int
    title: str
    prompt: str

    @property
    def id(self) -> str:
        return self.path.stem

    @property
    def display_name(self) -> str:
        return self.title or self.prompt or "(untitled)"


def _records(path: Path, size: int):
    # Claude repeats title and last-prompt records near the end of the file.
    # Read small files once, and never decode a partial line across a gap.
    with path.open("rb") as stream:
        chunks = [stream.read(WINDOW * 2 if size <= WINDOW * 2 else WINDOW)]
        if size > WINDOW * 2:
            stream.seek(size - WINDOW)
            chunks.append(stream.read(WINDOW))
    for chunk in chunks:
        for line in chunk.splitlines():
            if not line.startswith(b"{"):
                continue
            try:
                record = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(record, dict) and record.get("sessionId", path.stem) == path.stem:
                yield record


def _session(account: str, path: Path) -> Session | None:
    stat = path.stat()
    cwd = title = generated = first = last = ""
    for record in _records(path, stat.st_size):
        if record.get("isSidechain"):
            return None
        if not cwd and isinstance(record.get("cwd"), str):
            cwd = record["cwd"]
        kind = record.get("type")
        if kind == "custom-title" and isinstance(record.get("customTitle"), str):
            title = record["customTitle"]
        elif kind == "ai-title" and isinstance(record.get("aiTitle"), str):
            generated = record["aiTitle"]
        elif kind == "last-prompt" and isinstance(record.get("lastPrompt"), str):
            last = record["lastPrompt"]
        elif kind == "user" and not first and not record.get("isMeta"):
            message = record.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                content = next((part.get("text") for part in content
                                if isinstance(part, dict) and part.get("type") == "text"), None)
            if isinstance(content, str):
                first = content
    if not cwd or not (title or generated or first or last):
        return None
    return Session(account, path, cwd, stat.st_mtime_ns // 1_000_000, title or generated, (first or last)[:240])


def _paths(accounts: dict[str, Path], cwd: Path | None, session_id: str | None):
    project = os.environ.get("CLAUDE_CODE_PROJECT_DIR_NAME") or re.sub("[^a-zA-Z0-9]", "-", str(cwd or ""))
    for account, home in accounts.items():
        try:
            directories = list((home / "projects").iterdir())
        except FileNotFoundError:
            continue
        for directory in directories:
            if cwd and directory.name != project and not (
                len(project) > 200 and directory.name.startswith(project[:200])
            ):
                continue
            if not directory.is_dir():
                continue
            # Only top-level transcripts, never nested subagents or tool results.
            if session_id:
                path = directory / (session_id + ".jsonl")
                if path.is_file() and path.stat().st_size:
                    yield account, path
            else:
                for path in directory.iterdir():
                    if path.suffix == ".jsonl" and UUID.fullmatch(path.stem) and path.is_file():
                        yield account, path


def _select(accounts: dict[str, Path], cwd: Path, selector: str, latest: bool,
            all_dirs: bool, printing: bool) -> tuple[str, str]:
    if UUID.fullmatch(selector):
        session_id = selector.lower()
        owners = {account for account, _ in _paths(accounts, None, session_id)}
        if len(owners) > 1:
            raise ResumeError("複数アカウントに同じIDがあります。--account で指定してください")
        if not owners:
            raise ResumeError(f"セッションIDが見つかりません: {session_id}")
        return owners.pop(), session_id

    scope = None if all_dirs or selector else cwd
    candidates = []
    for account, path in _paths(accounts, scope, None):
        try:
            session = _session(account, path)
        except FileNotFoundError:
            continue
        if session and (scope is None or session.cwd == str(scope)):
            candidates.append(session)
    if selector:
        exact = [s for s in candidates if s.title == selector]
        if len(exact) > 1:
            raise ResumeError("同名のセッションが複数あります。ID または --account で指定してください")
        if exact:
            return exact[0].account, exact[0].id
        if printing:
            raise ResumeError("指定した名前のセッションが見つかりません")
        if not all_dirs:
            candidates = [s for s in candidates if s.cwd == str(cwd)]
    if not candidates:
        raise ResumeError("再開できる会話がありません。claude --resume --all で全ディレクトリを検索できます")
    candidates.sort(key=lambda s: (s.updated_at_ms, s.id), reverse=True)
    selected = candidates[0] if latest else pick_session(
        candidates, hint="use --resume ID or --continue", query=selector,
    )
    if not selected.path.is_file():
        raise ResumeError("選んだセッションのファイルがなくなりました")
    return selected.account, selected.id


def route_resume(args: list[str], accounts: dict[str, Path], cwd: Path) -> tuple[str, list[str]] | None:
    """Replace the selected local resume option with --resume UUID, preserving the prompt."""
    start = None
    all_dirs = False
    forwarded = []
    selector = ""
    latest = printing = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            forwarded.extend(args[i:])
            break
        if arg in VALUE_OPTIONS:
            forwarded.extend(args[i:i + 2])
            i += 2
            continue
        if arg in ("-h", "--help", "-v", "--version", "--from-pr", "--teleport", "--cloud"):
            return None
        if i == 0 and arg in ("mcp", "auth", "plugin", "plugins", "agents", "update", "install",
                             "attach", "logs", "respawn", "rm", "stop", "kill", "remote-control"):
            return None
        if arg in ("-r", "--resume", "-c", "--continue") or arg.startswith("--resume="):
            if start is not None:
                return None
            start = len(forwarded)
            latest = arg in ("-c", "--continue")
            if arg.startswith("--resume="):
                selector = arg.partition("=")[2]
            elif not latest and i + 1 < len(args) and not args[i + 1].startswith("-"):
                i += 1
                selector = args[i]
        elif arg == "--all":
            all_dirs = True
        else:
            if arg in ("-p", "--print"):
                printing = True
            forwarded.append(arg)
        i += 1
    if start is None or (printing and not latest and not selector):
        return None
    if selector.startswith(("https://", "http://", "session_")) or selector.endswith(".jsonl"):
        return None
    account, session_id = _select(accounts, cwd, selector, latest, all_dirs, printing)
    forwarded[start:start] = ["--resume", session_id]
    return account, forwarded
