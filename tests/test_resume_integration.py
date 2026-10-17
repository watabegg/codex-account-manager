from __future__ import annotations

import json
import fcntl
import os
from pathlib import Path
import pty
import select
import sqlite3
import subprocess
import tempfile
import termios
import time
import unittest


WRAPPER = Path(__file__).resolve().parents[1] / "bin" / "codex"
SID = "11111111-1111-4111-8111-111111111111"
OTHER_SID = "22222222-2222-4222-8222-222222222222"


class ResumeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.homes = {name: self.root / name for name in ("watabegg", "fullerene", "ashitabo")}
        for home in self.homes.values():
            home.mkdir()
            with sqlite3.connect(home / "state_5.sqlite") as db:
                db.execute("""CREATE TABLE threads (
                    id TEXT PRIMARY KEY, rollout_path TEXT NOT NULL,
                    created_at INTEGER, updated_at INTEGER, updated_at_ms INTEGER,
                    source TEXT, cwd TEXT, title TEXT, name TEXT, archived INTEGER,
                    has_user_event INTEGER DEFAULT 0, history_mode TEXT DEFAULT 'paginated'
                )""")
        self.fake = self.root / "real-codex"
        self.fake.write_text(
            "#!/usr/bin/env python3\nimport json, os, sys\n"
            "print(json.dumps({'account':os.environ.get('CODEX_ACCOUNT_ACTIVE'),"
            "'home':os.environ.get('CODEX_HOME'),'args':sys.argv[1:]}))\n"
        )
        self.fake.chmod(0o755)
        config = self.root / "config.toml"
        config.write_text(
            'version = 1\ndefault_account = "watabegg"\nannounce = false\n'
            f'codex_binary = {json.dumps(str(self.fake))}\n'
            f'shared_home = {json.dumps(str(self.homes["watabegg"]))}\n'
            + "".join(f'[accounts.{name}]\nhome = {json.dumps(str(home))}\n'
                      for name, home in self.homes.items())
        )
        self.env = dict(os.environ, CODEX_ACCOUNTS_CONFIG=str(config))
        for name in ("CODEX_ACCOUNT", "CODEX_ACCOUNT_REAL_CODEX"):
            self.env.pop(name, None)

    def add_session(self, account, sid=SID, *, cwd=None, updated=1000, source="cli"):
        home = self.homes[account]
        rollout = home / (sid + ".jsonl")
        # The router must never read rollout contents while discovering sessions.
        rollout.write_text("not JSON; discovery must only inspect the database\n")
        with sqlite3.connect(home / "state_5.sqlite") as db:
            db.execute(
                "INSERT INTO threads(id,rollout_path,created_at,updated_at,updated_at_ms,"
                "source,cwd,title,name,archived) VALUES(?,?,?,?,?,?,?,?,?,0)",
                (sid, str(rollout), 1, updated // 1000, updated, source,
                 str(cwd or self.root), "session title", "session name"),
            )

    def run_wrapper(self, *args):
        return subprocess.run([str(WRAPPER), *args], cwd=self.root, env=self.env,
                              capture_output=True, text=True, timeout=5)

    def test_uuid_switches_to_owner_and_preserves_prompt_and_options(self):
        self.add_session("fullerene")
        result = self.run_wrapper("-m", "gpt-6-astra", "resume", SID, "continue --last literally")
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = json.loads(result.stdout)
        self.assertEqual(actual["account"], "fullerene")
        self.assertEqual(actual["home"], str(self.homes["fullerene"]))
        self.assertEqual(actual["args"][-5:], ["-m", "gpt-6-astra", "resume", SID, "continue --last literally"])

    def test_last_searches_all_accounts_and_excludes_exec_by_default(self):
        self.add_session("ashitabo", updated=2000)
        self.add_session("watabegg", OTHER_SID, updated=3000, source="exec")
        result = self.run_wrapper("resume", "--last")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["account"], "ashitabo")
        self.assertNotIn("--last", json.loads(result.stdout)["args"])

    def test_explicit_account_never_switches_to_another_owner(self):
        self.add_session("fullerene")
        result = self.run_wrapper("--account", "watabegg", "resume", SID)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")

    def test_relative_cd_is_resolved_once(self):
        project = self.root / "project"
        project.mkdir()
        self.add_session("fullerene", cwd=project)
        result = self.run_wrapper("-C", "project", "resume", "--last")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["account"], "fullerene")

    def test_ordinary_command_does_not_touch_session_databases(self):
        for home in self.homes.values():
            (home / "state_5.sqlite").write_bytes(b"corrupt database")
        result = self.run_wrapper("exec", "resume")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["args"][-2:], ["exec", "resume"])

    def test_picker_selection_reaches_owner_through_real_wrapper(self):
        self.add_session("watabegg", OTHER_SID)
        self.add_session("fullerene")
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        fzf = fake_bin / "fzf"
        fzf.write_text(
            "#!/usr/bin/env python3\nimport sys\n"
            "rows=sys.stdin.read().splitlines()\n"
            "print(next(row for row in rows if 'fullerene' in row))\n"
        )
        fzf.chmod(0o755)
        env = dict(self.env, PATH=str(fake_bin) + os.pathsep + self.env.get("PATH", ""))
        master, slave = pty.openpty()
        def acquire_terminal():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        process = subprocess.Popen([str(WRAPPER), "resume", "--all"], cwd=self.root,
                                   env=env, stdin=slave, stdout=slave, stderr=slave,
                                   preexec_fn=acquire_terminal)
        os.close(slave)
        output = bytearray()
        deadline = time.monotonic() + 5
        try:
            while time.monotonic() < deadline:
                if select.select([master], [], [], 0.1)[0]:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    output.extend(chunk)
            process.wait(timeout=1)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            os.close(master)
        text = output.decode()
        self.assertEqual(process.returncode, 0, text)
        actual = next(json.loads(line) for line in text.splitlines() if line.startswith('{"account"'))
        self.assertEqual(actual["account"], "fullerene")
        self.assertIn(SID, actual["args"])
