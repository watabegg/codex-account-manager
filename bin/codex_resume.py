#!/usr/bin/env python3
"""Read-only cross-account routing for ``codex resume``.

This module deliberately does not start Codex or modify session state. It only
looks up session metadata in each account's SQLite database and returns the
account plus arguments for the caller to launch.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import time
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DATABASE_NAME = "state_5.sqlite"
TABLE_NAME = "threads"
BUSY_TIMEOUT_SECONDS = 0.2
QUERY_TIMEOUT_SECONDS = 1.0
TITLE_SQL_LIMIT = 160


class ResumeError(ValueError):
    """A resume request could not be safely routed."""


class ResumeCancelled(Exception):
    """The user cancelled the interactive session picker."""


@dataclass(frozen=True)
class Session:
    account: str
    id: str
    rollout_path: str
    cwd: str
    title: str | None
    name: str | None
    source: str | None
    archived: bool
    updated_at_ms: int

    @property
    def display_name(self) -> str:
        return self.name or self.title or "(untitled)"


@dataclass(frozen=True)
class _Schema:
    columns: frozenset[str]

    @property
    def has_name(self) -> bool:
        return "name" in self.columns


@dataclass(frozen=True)
class _ResumeOptions:
    command_index: int
    selector_index: int | None
    selector: str | None
    last_index: int | None
    all_directories: bool
    include_non_interactive: bool
    cwd: Path


# These options consume one argument in Codex's top-level or resume parser.
_VALUE_OPTIONS: dict[str, str] = {
    "-c": "config",
    "--config": "config",
    "-m": "model",
    "--model": "model",
    "-p": "profile",
    "--profile": "profile",
    "-s": "sandbox",
    "--sandbox": "sandbox",
    "-a": "ask-for-approval",
    "--ask-for-approval": "ask-for-approval",
    "-C": "cd",
    "--cd": "cd",
    "--enable": "enable",
    "--disable": "disable",
    "--add-dir": "add-dir",
    "--remote": "remote",
    "--remote-auth-token-env": "remote-auth-token-env",
    "--local-provider": "local-provider",
    "-i": "image",
    "--image": "image",
}
_SHORT_VALUE_OPTIONS = frozenset(key for key in _VALUE_OPTIONS if key.startswith("-") and not key.startswith("--"))
_BOOLEAN_OPTIONS = frozenset(
    {
        "--yolo",
        "--dangerously-bypass-approvals-and-sandbox",
        "--no-alt-screen",
        "--search",
        "--no-daemon",
        "--oss",
        "--approve-for-me",
        "--full-auto",
    }
)
def _option_value(args: list[str], index: int, *, command: str) -> tuple[str, int, str]:
    """Return (option name, value, next index), accepting documented forms."""
    token = args[index]
    key = token.split("=", 1)[0]
    if key in _VALUE_OPTIONS:
        if "=" in token:
            value = token.split("=", 1)[1]
            if not value:
                raise ResumeError(f"{command}: {key} requires a value")
            return _VALUE_OPTIONS[key], index + 1, value
        if index + 1 >= len(args) or args[index + 1] == "--":
            raise ResumeError(f"{command}: {key} requires a value")
        value = args[index + 1]
        if value.startswith("-"):
            raise ResumeError(f"{command}: {key} requires a value before {value}")
        return _VALUE_OPTIONS[key], index + 2, value

    # Codex accepts compact short-option values such as -C/path and -mmodel.
    if len(token) > 2 and token[:2] in _SHORT_VALUE_OPTIONS:
        return _VALUE_OPTIONS[token[:2]], index + 1, token[2:]

    raise ResumeError(f"{command}: cannot safely parse option {token!r}")


def _find_command(args: list[str]) -> tuple[int, bool] | None:
    """Find a top-level resume command without scanning command arguments."""
    index = 0
    while index < len(args):
        token = args[index]
        if token == "--":
            return None
        if token in {"-h", "--help"}:
            return None
        if token == "--remote" or token.startswith("--remote="):
            return None
        if token in _BOOLEAN_OPTIONS:
            index += 1
            continue
        if token.startswith("-"):
            try:
                option, next_index, value = _option_value(args, index, command="codex")
            except ResumeError:
                # An unrecognized top-level option means we cannot establish
                # where the command starts, so leave it to the native CLI.
                return None
            if option == "remote":
                return None
            if option == "config" and _is_sqlite_home_override(value):
                return None
            index = next_index
            continue
        return (index, token == "resume")
    return None


def _is_sqlite_home_override(value: str) -> bool:
    key, separator, _ = value.partition("=")
    return bool(separator) and key.strip() == "sqlite_home"


def _prefix_cwd(args: list[str], command_index: int) -> str | None:
    selected: str | None = None
    index = 0
    while index < command_index:
        token = args[index]
        if token in _BOOLEAN_OPTIONS:
            index += 1
            continue
        if token.startswith("-"):
            option, next_index, value = _option_value(args, index, command="codex")
            if option == "cd":
                selected = value
            index = next_index
            continue
        index += 1
    return selected


def _parse_resume_args(args: list[str], command_index: int, base_cwd: Path) -> _ResumeOptions | None:
    selector_index: int | None = None
    selector: str | None = None
    last_index: int | None = None
    all_directories = False
    include_non_interactive = False
    selected_cwd: str | None = _prefix_cwd(args, command_index)
    index = command_index + 1
    after_separator = False

    while index < len(args):
        token = args[index]
        if token == "--" and not after_separator:
            after_separator = True
            index += 1
            continue
        if after_separator:
            if last_index is None and selector_index is None:
                selector_index = index
                selector = token
            index += 1
            continue
        if token in {"-h", "--help"}:
            return None
        if token == "--remote" or token.startswith("--remote="):
            return None
        if token == "--ignore-user-config":
            return None
        if token in _BOOLEAN_OPTIONS:
            index += 1
            continue
        if token.startswith("-"):
            if token in {"--last", "--all", "--include-non-interactive"}:
                if token == "--last":
                    if last_index is not None:
                        raise ResumeError("codex resume: --last may be specified only once")
                    last_index = index
                elif token == "--all":
                    all_directories = True
                else:
                    include_non_interactive = True
                index += 1
                continue

            option_name, next_index, value = _option_value(args, index, command="codex resume")
            if option_name == "cd":
                selected_cwd = value
            if option_name == "config" and _is_sqlite_home_override(value):
                return None
            index = next_index
            continue

        if selector_index is None:
            selector_index = index
            selector = token
        index += 1

    if last_index is not None and selector_index is not None:
        if selector_index < last_index:
            raise ResumeError("codex resume: a session selector cannot be combined with --last")
        if selector is not None and _normalize_uuid(selector) is not None:
            raise ResumeError("codex resume: a session UUID cannot be combined with --last")
        # Positional arguments after --last are continuation prompts.
        selector_index = None
        selector = None

    resolved_cwd = base_cwd.expanduser().resolve(strict=False)
    if selected_cwd is not None:
        selected_path = Path(os.path.expandvars(os.path.expanduser(selected_cwd)))
        if not selected_path.is_absolute():
            selected_path = resolved_cwd / selected_path
        resolved_cwd = selected_path.resolve(strict=False)

    return _ResumeOptions(
        command_index=command_index,
        selector_index=selector_index,
        selector=selector,
        last_index=last_index,
        all_directories=all_directories,
        include_non_interactive=include_non_interactive,
        cwd=resolved_cwd,
    )


def _account_names(accounts: dict[str, Path], explicit_account: str | None) -> list[str]:
    if explicit_account is None:
        return list(accounts)
    if explicit_account not in accounts:
        raise ResumeError(f"unknown account {explicit_account!r}; check --account")
    return [explicit_account]


def _database_path(home: Path) -> Path:
    return Path(home) / DATABASE_NAME


def _column_expr(columns: frozenset[str], name: str, fallback: str = "NULL") -> str:
    return name if name in columns else fallback


def _open_database(account: str, home: Path) -> tuple[sqlite3.Connection, _Schema] | None:
    database = _database_path(home)
    try:
        database.stat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ResumeError(f"cannot inspect session database for account {account!r}: {exc}") from exc

    deadline = time.monotonic() + QUERY_TIMEOUT_SECONDS
    connection: sqlite3.Connection | None = None
    try:
        uri = database.resolve(strict=False).as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_SECONDS)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute(f"PRAGMA busy_timeout = {int(BUSY_TIMEOUT_SECONDS * 1000)}")
        connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        rows = connection.execute(f"PRAGMA table_info({TABLE_NAME})").fetchall()
        columns = frozenset(str(row["name"]) for row in rows)
        required = {"id", "rollout_path", "cwd", "title", "source", "archived"}
        missing = sorted(required - columns)
        if missing:
            raise ResumeError(
                f"invalid session database for account {account!r}: missing columns "
                + ", ".join(missing)
            )
        if not ({"updated_at", "updated_at_ms"} & columns):
            raise ResumeError(
                f"invalid session database for account {account!r}: missing update time column"
            )
        return connection, _Schema(columns)
    except ResumeError:
        if connection is not None:
            connection.close()  # type: ignore[possibly-undefined]
        raise
    except sqlite3.Error as exc:
        if connection is not None:
            connection.close()  # type: ignore[possibly-undefined]
        # The file may have disappeared between stat and connect.
        if isinstance(exc, sqlite3.OperationalError) and not database.exists():
            return None
        raise ResumeError(
            f"cannot read session database for account {account!r} ({database}): {exc}"
        ) from exc


def _updated_at_ms(updated_at: Any, updated_at_ms: Any) -> int:
    if updated_at_ms is not None:
        try:
            return int(updated_at_ms)
        except (TypeError, ValueError, OverflowError):
            return 0
    if updated_at is None:
        return 0
    try:
        return int(float(updated_at) * 1000)
    except (TypeError, ValueError, OverflowError):
        if isinstance(updated_at, str):
            try:
                parsed = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return int(parsed.timestamp() * 1000)
            except ValueError:
                pass
        return 0


def _normalize_uuid(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError):
        return None


def _to_session(account: str, row: sqlite3.Row) -> Session:
    source = row["source"]
    return Session(
        account=account,
        id=str(row["id"]),
        rollout_path=str(row["rollout_path"] or ""),
        cwd=str(row["cwd"] or ""),
        title=str(row["title"]) if row["title"] is not None else None,
        name=str(row["name"]) if row["name"] is not None else None,
        source=str(source) if source is not None else None,
        archived=bool(row["archived"]),
        updated_at_ms=_updated_at_ms(row["updated_at"], row["updated_at_ms"]),
    )


def _select_sql(columns: frozenset[str]) -> str:
    # Only metadata needed for display, filtering, sorting, and selection is read.
    title_expr = f"substr(title, 1, {TITLE_SQL_LIMIT})" if "title" in columns else "NULL"
    return ", ".join(
        (
            "id",
            "rollout_path",
            "cwd",
            f"{title_expr} AS title",
            (f"substr(name, 1, {TITLE_SQL_LIMIT})" if "name" in columns else "NULL") + " AS name",
            _column_expr(columns, "source") + " AS source",
            _column_expr(columns, "archived", "0") + " AS archived",
            _column_expr(columns, "updated_at") + " AS updated_at",
            _column_expr(columns, "updated_at_ms") + " AS updated_at_ms",
        )
    )


def _filters(
    columns: frozenset[str],
    *,
    cwd: Path | None,
    include_non_interactive: bool,
) -> tuple[list[str], list[Any]]:
    where: list[str] = []
    values: list[Any] = []
    if cwd is not None:
        where.append("cwd = ?")
        values.append(str(cwd))
    if "archived" in columns:
        where.append("archived = 0")
    if "source" in columns and not include_non_interactive:
        where.append("source IN ('cli', 'vscode', 'appServer', 'appserver')")
    elif "source" not in columns and not include_non_interactive:
        # Without provenance, a row cannot be established as interactive.
        where.append("0")
    return where, values


def _ordered(rows: list[Session]) -> list[Session]:
    return sorted(rows, key=lambda row: (row.updated_at_ms, row.account, row.id), reverse=True)


def list_sessions(
    accounts: dict[str, Path],
    cwd: Path,
    *,
    all_directories: bool = False,
    include_non_interactive: bool = False,
    explicit_account: str | None = None,
) -> list[Session]:
    """Return picker candidates in descending update order.

    The database is opened read-only for each account. Missing databases count
    as empty; an existing unreadable or malformed database is an error.
    """
    selected_cwd = cwd.expanduser().resolve(strict=False)
    candidates: list[Session] = []
    for account in _account_names(accounts, explicit_account):
        opened = _open_database(account, accounts[account])
        if opened is None:
            continue
        connection, schema = opened
        try:
            where, values = _filters(
                schema.columns,
                cwd=None if all_directories else selected_cwd,
                include_non_interactive=include_non_interactive,
            )
            sql = f"SELECT {_select_sql(schema.columns)} FROM {TABLE_NAME}"
            if where:
                sql += " WHERE " + " AND ".join(where)
            if "updated_at_ms" in schema.columns:
                sql += " ORDER BY updated_at_ms DESC"
            elif "updated_at" in schema.columns:
                sql += " ORDER BY updated_at DESC"
            rows = connection.execute(sql, values).fetchall()
            account_sessions = (_to_session(account, row) for row in rows)
            candidates.extend(
                session
                for session in account_sessions
                if not (include_non_interactive and _is_spawned_source(session.source))
            )
        except sqlite3.Error as exc:
            if str(exc).lower() == "interrupted":
                reason = "query exceeded the 1 second per-account limit"
            else:
                reason = str(exc)
            raise ResumeError(
                f"cannot query session database for account {account!r}: {reason}"
            ) from exc
        finally:
            connection.close()
    return _ordered(candidates)


def _query_exact(
    accounts: dict[str, Path],
    value: str,
    *,
    by_id: bool,
    explicit_account: str | None,
) -> list[Session]:
    matches: list[Session] = []
    for account in _account_names(accounts, explicit_account):
        opened = _open_database(account, accounts[account])
        if opened is None:
            continue
        connection, schema = opened
        try:
            if by_id:
                where, values = ["id = ?"], [value]
            else:
                name_column = "name" if schema.has_name else "title"
                if name_column not in schema.columns:
                    continue
                # Exact names, like UUIDs, are explicit selectors and search
                # all account history. The native CLI handles archive rules.
                where, values = [f"{name_column} = ?"], [value]
            sql = f"SELECT {_select_sql(schema.columns)} FROM {TABLE_NAME} WHERE " + " AND ".join(where)
            rows = connection.execute(sql, values).fetchall()
            matches.extend(_to_session(account, row) for row in rows)
        except sqlite3.Error as exc:
            raise ResumeError(
                f"cannot query session database for account {account!r}: {exc}"
            ) from exc
        finally:
            connection.close()
    return _ordered(matches)


def query_session_id(
    accounts: dict[str, Path], session_id: str, *, explicit_account: str | None = None
) -> list[Session]:
    """Query a primary key across accounts without list filters."""
    session_id = _normalize_uuid(session_id) or session_id
    return _query_exact(
        accounts,
        session_id,
        by_id=True,
        explicit_account=explicit_account,
    )


def _query_name(
    accounts: dict[str, Path],
    name: str,
    *,
    explicit_account: str | None,
) -> list[Session]:
    return _query_exact(
        accounts,
        name,
        by_id=False,
        explicit_account=explicit_account,
    )


def _path_exists(session: Session) -> bool:
    if not session.rollout_path:
        return False
    try:
        return Path(session.rollout_path).is_file()
    except OSError:
        return False


def _require_rollout(session: Session) -> None:
    if not _path_exists(session):
        raise ResumeError(
            f"session {session.id} in account {session.account!r} has no rollout file at "
            f"the stored path: {session.rollout_path or '(empty path)'}"
        )


def _ambiguity_message(kind: str, value: str, matches: list[Session]) -> str:
    entries = ", ".join(f"{item.account} ({item.id})" for item in matches)
    action = (
        "use --account NAME to restrict the search"
        if kind == "session ID"
        else "use --account NAME to restrict the search or resume a UUID"
    )
    return (
        f"ambiguous {kind} {value!r}: {entries}; {action}"
    )


def _is_spawned_source(source: str | None) -> bool:
    normalized = (source or "").strip().lower().replace("_", "-")
    return "subagent" in normalized or "sub-agent" in normalized or "spawn" in normalized


def _sanitize_display(value: str, limit: int = 240) -> str:
    safe = "".join(" " if unicodedata.category(char) in {"Cc", "Cf"} else char for char in value)
    return " ".join(safe.split())[:limit]


def _display_date(updated_at_ms: int) -> str:
    if updated_at_ms <= 0:
        return "unknown date"
    try:
        return datetime.fromtimestamp(updated_at_ms / 1000).astimezone().strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return "unknown date"


def _tty_available() -> bool:
    try:
        descriptor = os.open("/dev/tty", os.O_RDWR)
    except OSError:
        return False
    os.close(descriptor)
    return True


def _pick_session(sessions: list[Session]) -> Session:
    executable = shutil.which("fzf")
    if executable is None:
        raise ResumeError("fzf is required for interactive codex resume; use a UUID or --last")
    if not _tty_available():
        raise ResumeError("interactive resume needs a terminal; use a UUID or --last")

    rows: list[str] = []
    for index, session in enumerate(sessions):
        label = _sanitize_display(session.display_name, 160)
        row = "\t".join(
            (
                str(index),
                _sanitize_display(session.account, 64),
                _display_date(session.updated_at_ms),
                label,
                _sanitize_display(session.cwd, 240),
                _sanitize_display(session.id, 80),
            )
        )
        rows.append(row)

    environment = os.environ.copy()
    # Do not let inherited options, command sources, or output bindings alter
    # the picker protocol or execute a callback from user configuration.
    environment["FZF_DEFAULT_OPTS"] = ""
    environment["FZF_DEFAULT_OPTS_FILE"] = ""
    environment["FZF_DEFAULT_COMMAND"] = ""
    try:
        result = subprocess.run(
            [executable, "--no-sort", "--delimiter=\t", "--with-nth=2.."],
            input="\n".join(rows) + "\n",
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environment,
            check=False,
        )
    except OSError as exc:
        raise ResumeError(f"could not start fzf: {exc}") from exc

    if result.returncode in {1, 130}:
        raise ResumeCancelled()
    if result.returncode != 0:
        raise ResumeError(f"fzf failed with exit status {result.returncode}")
    selected = result.stdout.splitlines()
    if len(selected) != 1:
        raise ResumeError("fzf returned an invalid selection")
    try:
        row_index = int(selected[0].split("\t", 1)[0])
    except (ValueError, IndexError) as exc:
        raise ResumeError("fzf returned an invalid selection") from exc
    if not 0 <= row_index < len(sessions):
        raise ResumeError("fzf returned an unknown selection")
    return sessions[row_index]


def _replace_selector(args: list[str], options: _ResumeOptions, session_id: str) -> list[str]:
    forwarded = list(args)
    if options.selector_index is not None:
        forwarded[options.selector_index] = session_id
    elif options.last_index is not None:
        forwarded[options.last_index] = session_id
    else:
        forwarded.insert(options.command_index + 1, session_id)
    return forwarded


def route_resume(
    args: list[str],
    accounts: dict[str, Path],
    cwd: Path,
    explicit_account: str | None = None,
) -> tuple[str, list[str]] | None:
    """Route an applicable top-level resume invocation to its owning account.

    ``cwd`` is the caller process's current directory. This function resolves
    any resume ``-C``/``--cd`` option against that base exactly once.
    """
    found = _find_command(args)
    if found is None:
        return None
    command_index, is_resume = found
    if not is_resume:
        return None
    options = _parse_resume_args(args, command_index, cwd)
    if options is None:
        return None
    account_names = _account_names(accounts, explicit_account)

    if options.selector is not None:
        id_selector = _normalize_uuid(options.selector) or options.selector
        by_id = _query_exact(
            accounts,
            id_selector,
            by_id=True,
            explicit_account=explicit_account,
        )
        if len(by_id) > 1:
            raise ResumeError(_ambiguity_message("session ID", options.selector, by_id))
        matches = by_id or _query_name(
            accounts,
            options.selector,
            explicit_account=explicit_account,
        )
        if not matches:
            scope = " in the selected account" if explicit_account else " across registered accounts"
            raise ResumeError(
                f"no session with exact ID or name {options.selector!r}{scope}; "
                "check the UUID/name or use --account NAME"
            )
        if len(matches) > 1:
            raise ResumeError(_ambiguity_message("session name", options.selector, matches))
        selected = matches[0]
        _require_rollout(selected)
    elif options.last_index is not None:
        candidates = list_sessions(
            accounts,
            options.cwd,
            all_directories=options.all_directories,
            include_non_interactive=options.include_non_interactive,
            explicit_account=explicit_account,
        )
        selected = next((session for session in candidates if _path_exists(session)), None)
        if selected is None:
            if candidates:
                raise ResumeError("no session with an existing rollout file was found for --last")
            raise ResumeError("no resumable sessions were found for --last")
    else:
        candidates = list_sessions(
            accounts,
            options.cwd,
            all_directories=options.all_directories,
            include_non_interactive=options.include_non_interactive,
            explicit_account=explicit_account,
        )
        if not candidates:
            raise ResumeError("no resumable sessions were found in the selected scope")
        selected = _pick_session(candidates)
        _require_rollout(selected)

    # Validate that the selected account still exists in the caller's map.
    if selected.account not in account_names:
        raise ResumeError(f"selected account is unavailable: {selected.account}")
    return selected.account, _replace_selector(args, options, selected.id)


__all__ = [
    "ResumeCancelled",
    "ResumeError",
    "Session",
    "list_sessions",
    "query_session_id",
    "route_resume",
]
