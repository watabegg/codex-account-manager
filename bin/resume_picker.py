"""Shared fzf picker for local Codex and Claude Code sessions."""

import os
import shutil
import subprocess
import unicodedata
from datetime import datetime


class ResumeError(ValueError):
    """A resume request could not be safely routed."""


class ResumeCancelled(Exception):
    """The user cancelled the interactive session picker."""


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


def pick_session(sessions, *, hint: str, query: str = ""):
    """Return the original session selected from the supplied display order."""
    executable = shutil.which("fzf")
    if executable is None:
        raise ResumeError(f"fzf is required for interactive resume; {hint}")
    if not _tty_available():
        raise ResumeError(f"interactive resume needs a terminal; {hint}")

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
    command = [executable, "--no-sort", "--delimiter=\t", "--with-nth=2.."]
    if query:
        command.append("--query=" + _sanitize_display(query))
    try:
        result = subprocess.run(
            command,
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
