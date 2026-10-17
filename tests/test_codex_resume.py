from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY / "bin"))
import codex_resume as resume  # noqa: E402


CURRENT_ID = "10000000-0000-0000-0000-000000000001"
OTHER_ID = "20000000-0000-0000-0000-000000000002"


class ResumeEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.cwd = self.root / "project"
        self.cwd.mkdir()
        self.homes = {"personal": self.root / "personal", "work": self.root / "work"}
        for home in self.homes.values():
            home.mkdir()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def create_database(self, account: str, *, old_schema: bool = False) -> sqlite3.Connection:
        home = self.homes[account]
        database = home / resume.DATABASE_NAME
        connection = sqlite3.connect(database)
        if old_schema:
            connection.execute(
                "CREATE TABLE threads ("
                "id TEXT PRIMARY KEY, rollout_path TEXT, cwd TEXT, title TEXT, "
                "source TEXT, archived INTEGER, updated_at REAL)"
            )
        else:
            connection.execute(
                "CREATE TABLE threads ("
                "id TEXT PRIMARY KEY, rollout_path TEXT, cwd TEXT, title TEXT, name TEXT, "
                "source TEXT, archived INTEGER, updated_at REAL, updated_at_ms INTEGER)"
            )
        connection.commit()
        return connection

    def add_session(
        self,
        account: str,
        session_id: str,
        *,
        title: str = "session",
        name: str | None = None,
        cwd: Path | None = None,
        source: str = "cli",
        archived: int = 0,
        updated_at: float = 1.0,
        updated_at_ms: int | None = None,
        rollout_exists: bool = True,
        old_schema: bool = False,
    ) -> Path:
        database = self.homes[account] / resume.DATABASE_NAME
        rollout = self.root / account / f"{session_id}.jsonl"
        if rollout_exists:
            rollout.parent.mkdir(parents=True, exist_ok=True)
            rollout.write_text("{}\n", encoding="utf-8")
        connection = sqlite3.connect(database)
        if old_schema:
            connection.execute(
                "INSERT INTO threads(id, rollout_path, cwd, title, source, archived, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (session_id, str(rollout), str(cwd or self.cwd), title, source, archived, updated_at),
            )
        else:
            connection.execute(
                "INSERT INTO threads(id, rollout_path, cwd, title, name, source, archived, "
                "updated_at, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    str(rollout),
                    str(cwd or self.cwd),
                    title,
                    name,
                    source,
                    archived,
                    updated_at,
                    updated_at_ms,
                ),
            )
        connection.commit()
        connection.close()
        return rollout

    def route(self, args: list[str], *, account: str | None = None):
        return resume.route_resume(args, self.homes, self.cwd, explicit_account=account)

    def test_uuid_routes_across_accounts_without_list_filters(self) -> None:
        self.create_database("personal").close()
        self.create_database("work").close()
        self.add_session(
            "work",
            CURRENT_ID,
            cwd=self.root / "elsewhere",
            source="subagent",
            archived=1,
        )

        route = self.route(["resume", CURRENT_ID])

        self.assertEqual(route, ("work", ["resume", CURRENT_ID]))

    def test_duplicate_ids_require_account_restriction(self) -> None:
        self.create_database("personal").close()
        self.create_database("work").close()
        self.add_session("personal", CURRENT_ID)
        self.add_session("work", CURRENT_ID)

        with self.assertRaisesRegex(resume.ResumeError, "personal.*work|work.*personal") as caught:
            self.route(["resume", CURRENT_ID])
        self.assertIn("--account", str(caught.exception))
        self.assertEqual(self.route(["resume", CURRENT_ID], account="work")[0], "work")

    def test_uuid_selector_is_normalized_before_lookup(self) -> None:
        self.create_database("personal").close()
        self.add_session("personal", CURRENT_ID)

        account, forwarded = self.route(["resume", CURRENT_ID.upper()])

        self.assertEqual(account, "personal")
        self.assertEqual(forwarded, ["resume", CURRENT_ID])

    def test_picker_scope_all_and_noninteractive_filtering(self) -> None:
        self.create_database("personal").close()
        self.create_database("work").close()
        self.add_session("personal", CURRENT_ID, title="local")
        self.add_session("work", OTHER_ID, cwd=self.root / "elsewhere", title="other cwd")
        self.add_session("work", "30000000-0000-0000-0000-000000000003", source="exec")
        self.add_session("work", "40000000-0000-0000-0000-000000000004", source="unknown")
        self.add_session("work", "50000000-0000-0000-0000-000000000005", source="subagent")
        self.add_session("work", "60000000-0000-0000-0000-000000000006", archived=1)

        local = resume.list_sessions(self.homes, self.cwd)
        all_cwds = resume.list_sessions(self.homes, self.cwd, all_directories=True)
        inclusive = resume.list_sessions(
            self.homes,
            self.cwd,
            all_directories=True,
            include_non_interactive=True,
        )

        self.assertEqual({item.id for item in local}, {CURRENT_ID})
        self.assertEqual({item.id for item in all_cwds}, {CURRENT_ID, OTHER_ID})
        self.assertEqual(
            {item.source for item in inclusive}, {"cli", "exec", "unknown"}
        )
        self.assertNotIn("50000000-0000-0000-0000-000000000005", {item.id for item in inclusive})
        self.assertNotIn("60000000-0000-0000-0000-000000000006", {item.id for item in inclusive})

    def test_last_skips_missing_rollouts_and_replaces_selector(self) -> None:
        self.create_database("personal").close()
        self.create_database("work").close()
        self.add_session("personal", CURRENT_ID, updated_at_ms=1_700_000_000_001)
        self.add_session(
            "work",
            OTHER_ID,
            updated_at_ms=1_700_000_000_002,
            rollout_exists=False,
        )

        account, forwarded = self.route(["resume", "--last", "continue this", "--", "--last"])

        self.assertEqual(account, "personal")
        self.assertEqual(forwarded, ["resume", CURRENT_ID, "continue this", "--", "--last"])

    def test_last_uses_updated_at_fallback_for_old_schema(self) -> None:
        self.create_database("personal", old_schema=True).close()
        self.add_session(
            "personal",
            CURRENT_ID,
            updated_at=20.125,
            old_schema=True,
        )

        rows = resume.list_sessions(self.homes, self.cwd)

        self.assertEqual(rows[0].updated_at_ms, 20_125)

    def test_exact_name_search_is_global_and_ambiguity_lists_ids(self) -> None:
        self.create_database("personal").close()
        self.create_database("work").close()
        self.add_session("work", CURRENT_ID, name="Exact Name", cwd=self.root / "elsewhere")

        account, forwarded = self.route(["resume", "Exact Name"])

        self.assertEqual((account, forwarded), ("work", ["resume", CURRENT_ID]))
        self.add_session("personal", OTHER_ID, name="Exact Name")
        with self.assertRaisesRegex(resume.ResumeError, "Exact Name") as caught:
            self.route(["resume", "Exact Name"])
        self.assertIn(CURRENT_ID, str(caught.exception))
        self.assertIn(OTHER_ID, str(caught.exception))
        self.assertIn("--account", str(caught.exception))

    def test_title_is_exact_name_fallback_only_without_name_column(self) -> None:
        self.create_database("personal", old_schema=True).close()
        self.add_session("personal", CURRENT_ID, title="From title", old_schema=True)

        routed = self.route(["resume", "From title"])

        self.assertEqual(routed, ("personal", ["resume", CURRENT_ID]))

    def test_name_column_prevents_title_fallback(self) -> None:
        self.create_database("personal").close()
        self.add_session("personal", CURRENT_ID, title="From title", name=None)

        with self.assertRaisesRegex(resume.ResumeError, "exact ID or name"):
            self.route(["resume", "From title"])

    def test_options_and_prompts_are_preserved_while_relative_cd_is_resolved(self) -> None:
        self.create_database("personal").close()
        self.add_session("personal", CURRENT_ID, cwd=self.cwd / "relative-target")
        args = [
            "--profile",
            "default",
            "resume",
            "-Crelative-target",
            "--model=gpt-test",
            "--last",
            "continue with --last and resume",
            "--",
            "--last",
            "resume",
        ]

        account, forwarded = self.route(args)

        self.assertEqual(account, "personal")
        self.assertEqual(
            forwarded,
            [
                "--profile",
                "default",
                "resume",
                "-Crelative-target",
                "--model=gpt-test",
                CURRENT_ID,
                "continue with --last and resume",
                "--",
                "--last",
                "resume",
            ],
        )

    def test_relative_cd_before_resume_is_resolved_from_process_cwd(self) -> None:
        self.create_database("personal").close()
        self.add_session("personal", CURRENT_ID, cwd=self.cwd / "relative-target")

        account, forwarded = self.route(["-C", "relative-target", "resume", "--last"])

        self.assertEqual(account, "personal")
        self.assertEqual(forwarded, ["-C", "relative-target", "resume", CURRENT_ID])

    def test_incompatible_selector_and_last_is_rejected(self) -> None:
        with self.assertRaisesRegex(resume.ResumeError, "cannot be combined"):
            self.route(["resume", CURRENT_ID, "--last"])
        with self.assertRaisesRegex(resume.ResumeError, "cannot be combined"):
            self.route(["resume", "--last", CURRENT_ID])

    def test_unknown_selector_does_not_fall_through_to_a_new_session(self) -> None:
        self.create_database("personal").close()

        with self.assertRaisesRegex(resume.ResumeError, "no session with exact ID or name"):
            self.route(["resume", "missing-session"])

    def test_nonresume_help_remote_and_custom_storage_passthrough(self) -> None:
        # A malformed database proves pass-through cases return before querying.
        (self.homes["personal"] / resume.DATABASE_NAME).write_text("bad sqlite", encoding="utf-8")

        self.assertIsNone(self.route(["exec", "echo", "resume", "--last"]))
        self.assertIsNone(self.route(["-c", "resume", "exec", "hello"]))
        self.assertIsNone(self.route(["resume", "--help"]))
        self.assertIsNone(self.route(["resume", "--remote", "host"]))
        self.assertIsNone(self.route(["resume", "-c", "sqlite_home=/tmp/custom"]))
        self.assertIsNone(self.route(["resume", "-c", "sqlite_home = /tmp/custom"]))
        self.assertIsNone(self.route(["resume", "--ignore-user-config"]))

    def test_missing_database_is_empty_and_history_files_are_not_scanned(self) -> None:
        (self.homes["personal"] / "history.jsonl").write_text("{}\n", encoding="utf-8")
        rows = resume.list_sessions(self.homes, self.cwd)
        self.assertEqual(rows, [])
        with self.assertRaisesRegex(resume.ResumeError, "no resumable sessions"):
            self.route(["resume", "--last"])

    def test_malformed_database_fails_clearly(self) -> None:
        (self.homes["personal"] / resume.DATABASE_NAME).write_text("not sqlite", encoding="utf-8")

        with self.assertRaisesRegex(resume.ResumeError, "cannot read session database"):
            resume.list_sessions(self.homes, self.cwd)

    def test_locked_database_fails_after_short_busy_timeout(self) -> None:
        connection = self.create_database("personal")
        connection.execute("BEGIN EXCLUSIVE")
        connection.execute("INSERT INTO threads(id) VALUES ('blocked')")
        try:
            with self.assertRaisesRegex(resume.ResumeError, "locked|busy"):
                resume.list_sessions({"personal": self.homes["personal"]}, self.cwd)
        finally:
            connection.rollback()
            connection.close()

    def test_picker_uses_fake_fzf_and_clears_inherited_fzf_configuration(self) -> None:
        self.create_database("personal").close()
        self.add_session("personal", CURRENT_ID, title="line one\nline two\u001b[31m")
        fzf_bin = self.root / "fake-bin"
        fzf_bin.mkdir()
        capture = self.root / "fzf-capture.txt"
        executable = fzf_bin / "fzf"
        executable.write_text(
            "#!/usr/bin/env python3\n"
            "import os, pathlib, sys\n"
            "rows = sys.stdin.read().splitlines()\n"
            "pathlib.Path(os.environ['CAPTURE']).write_text('\\n'.join(("
            "os.environ.get('FZF_DEFAULT_OPTS', 'MISSING'), "
            "os.environ.get('FZF_DEFAULT_OPTS_FILE', 'MISSING'), "
            "os.environ.get('FZF_DEFAULT_COMMAND', 'MISSING'), "
            "rows[0])))\n"
            "print(rows[0])\n",
            encoding="utf-8",
        )
        executable.chmod(0o755)
        environment = {
            "PATH": str(fzf_bin) + os.pathsep + os.environ.get("PATH", ""),
            "FZF_DEFAULT_OPTS": "--bind 'enter:execute(evil)'",
            "FZF_DEFAULT_OPTS_FILE": "/tmp/evil",
            "FZF_DEFAULT_COMMAND": "touch /tmp/evil",
            "CAPTURE": str(capture),
        }
        with patch.dict(os.environ, environment), patch.object(resume, "_tty_available", return_value=True):
            routed = self.route(["resume"])

        self.assertEqual(routed, ("personal", ["resume", CURRENT_ID]))
        fields = capture.read_text(encoding="utf-8").splitlines()
        self.assertEqual(fields[:3], ["", "", ""])
        self.assertIn("line one line two", fields[3])
        self.assertNotIn("\x1b", fields[3])

    def test_missing_selected_rollout_is_reported(self) -> None:
        self.create_database("personal").close()
        self.add_session("personal", CURRENT_ID, rollout_exists=False)

        with self.assertRaisesRegex(resume.ResumeError, "no rollout file"):
            self.route(["resume", CURRENT_ID])


if __name__ == "__main__":
    unittest.main()
