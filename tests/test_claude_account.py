from __future__ import annotations

import json
import os
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path


REPOSITORY = Path(__file__).resolve().parents[1]
AUTH_VARS = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
    "ANTHROPIC_PROFILE", "CLAUDE_SECURESTORAGE_CONFIG_DIR",
)
FAKE_CLAUDE = '''#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True}) if "--json" in args else "Logged in")
    sys.exit(0)
if args == ["--spawn-child"]:
    os.chdir(os.environ["CHILD_CWD"])
    subprocess.run(["claude", "--version"], check=True)
    sys.exit(0)
print(json.dumps({"args": args, "executable": sys.argv[0], "config_dir": os.environ.get("CLAUDE_CONFIG_DIR"),
                  "active": os.environ.get("CLAUDE_ACCOUNT_ACTIVE"),
                  "hint": os.environ.get("CLAUDE_ACCOUNT")}))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
'''


class ClaudeAccountIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="claude-account-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.prefix = self.root / "prefix with space"
        self.config = self.root / "config/config.toml"
        self.binary = self.root / "real-claude"
        self.binary.write_text(FAKE_CLAUDE)
        self.binary.chmod(0o755)
        self.native = self.home / ".local/bin/claude"
        self.native.parent.mkdir(parents=True)
        self.native.symlink_to(self.binary)
        self.env = {k: v for k, v in os.environ.items() if k not in (
            *AUTH_VARS, "CLAUDE_ACCOUNT", "CLAUDE_ACCOUNT_ACTIVE",
            "CLAUDE_CONFIG_DIR", "CLAUDE_ACCOUNT_REAL_CLAUDE", "CLAUDE_ACCOUNTS_CONFIG",
        )}
        self.env.update(HOME=str(self.home), SHELL="/bin/bash", CLAUDE_ACCOUNTS_CONFIG=str(self.config))
        self.install()
        self.manager = self.prefix / "bin/claude-account"
        self.wrapper = self.prefix / "share/claude-account/bin/claude"

    def install(self, *extra):
        return self.invoke([str(REPOSITORY / "install-claude.sh"), "--prefix", str(self.prefix),
                            "--config", str(self.config), "--claude-binary", str(self.native),
                            "--shell-hook", *extra])

    def invoke(self, args, *, extra_env=None, cwd=None, expected=0):
        result = subprocess.run(args, env=self.env | (extra_env or {}), cwd=cwd or self.home,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def manage(self, *args, **kwargs):
        return self.invoke([str(self.manager), *args], **kwargs)

    def run_claude(self, *args, **kwargs):
        return json.loads(self.invoke([str(self.wrapper), *args], **kwargs).stdout)

    def test_default_preserves_native_config_location(self):
        marker = self.home / ".claude.json"
        marker.write_text('{"accountMarker": "existing"}')
        result = self.run_claude("--version", extra_env={"CLAUDE_CONFIG_DIR": "/inherited-wrong-home"})
        self.assertIsNone(result["config_dir"])
        self.assertEqual(result["active"], "default")
        self.assertEqual(result["args"], ["--version"])
        self.assertEqual(marker.read_text(), '{"accountMarker": "existing"}')

    def test_launch_preserves_claude_symlink_name_for_process_detection(self):
        result = self.run_claude("--version")
        self.assertEqual(result["executable"], str(self.native))
        self.assertNotEqual(result["executable"], str(self.binary))

    def test_explicit_account_precedes_environment_and_consumes_hint(self):
        self.manage("add", "work")
        for args in (("--account", "work"), ("--account=work",)):
            result = self.run_claude(*args, "-p", "literal --account text",
                                     extra_env={"CLAUDE_ACCOUNT": "undefined"})
            self.assertEqual(result["active"], "work")
            self.assertEqual(result["config_dir"], str(self.home / ".claude-work"))
            self.assertIsNone(result["hint"])
            self.assertEqual(result["args"], ["-p", "literal --account text"])
        self.assertEqual(self.run_claude(extra_env={"CLAUDE_ACCOUNT": "work"})["active"], "work")

    def test_path_longest_match_and_directory_boundary(self):
        work = self.home / "company"
        nested = work / "client"
        self.manage("add", "work", "--path", str(work))
        self.manage("add", "client", "--path", str(nested))
        for path, expected in ((work / "repo", "work"), (nested / "repo", "client"),
                               (self.home / "company-other", "default")):
            self.assertEqual(self.manage("which", str(path)).stdout.strip(), expected)
        alias = self.home / "linked"
        work.mkdir()
        alias.symlink_to(work, target_is_directory=True)
        self.assertEqual(self.manage("which", str(alias)).stdout.strip(), "work")
        self.manage("map", "work", str(work))  # idempotent
        self.manage("map", "client", str(work), expected=1)

    def test_child_launch_selects_again_from_its_directory(self):
        work = self.home / "company"
        work.mkdir()
        self.manage("add", "work", "--path", str(work))
        result = self.run_claude("--account", "work", "--spawn-child", cwd=work,
                                 extra_env={"CLAUDE_ACCOUNT": "work", "CHILD_CWD": str(self.home)})
        self.assertEqual(result["active"], "default")
        self.assertIsNone(result["config_dir"])

    def test_shared_settings_exclude_credentials_account_metadata_and_history(self):
        shared = self.home / ".claude"
        shared.mkdir()
        (shared / "skills").mkdir()
        (shared / "settings.json").write_text("{}")
        (shared / ".credentials.json").write_text("private-token")
        (shared / ".claude.json").write_text("private-account")
        (shared / "projects").mkdir()
        self.manage("add", "work")
        work = self.home / ".claude-work"
        self.assertEqual((work / "settings.json").resolve(), shared / "settings.json")
        self.assertTrue((work / "skills").is_symlink())
        for name in (".credentials.json", ".claude.json", "projects"):
            self.assertFalse((work / name).exists())
        self.assertEqual(work.stat().st_mode & 0o777, 0o700)
        (work / "settings.json").unlink()
        (work / "settings.json").write_text('{"keep": true}')
        self.manage("prepare")
        self.assertEqual((work / "settings.json").read_text(), '{"keep": true}')

    def test_login_creates_account_and_delegates_native_auth(self):
        result = json.loads(self.manage("login", "work", "--label", "Work", "--path", str(self.home / "work"),
                                        "--email", "test@example.invalid", "--sso").stdout)
        self.assertEqual(result["args"], ["auth", "login", "--claudeai", "--email", "test@example.invalid", "--sso"])
        self.assertEqual(result["config_dir"], str(self.home / ".claude-work"))
        self.assertEqual(self.manage("which", str(self.home / "work")).stdout.strip(), "work")
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        result = json.loads(self.manage("logout", "work", "--yes").stdout)
        self.assertEqual(result["args"], ["auth", "logout"])
        self.manage("logout", "work", expected=2)

    def test_unknown_account_and_missing_flag_values_do_not_launch(self):
        self.invoke([str(self.wrapper), "--account", "missing"], expected=1)
        for args in (("--account",), ("--account=",)):
            self.invoke([str(self.wrapper), *args], expected=2)
        self.manage("add", "../bad", expected=1)
        self.manage("add", "duplicate", "--home", str(self.home / ".claude"), expected=1)

    def test_real_cli_exit_code_is_preserved(self):
        self.invoke([str(self.wrapper), "--version"], extra_env={"FAKE_EXIT": "42"}, expected=42)

    def test_reinstall_preserves_config_native_symlink_and_single_hook(self):
        self.manage("add", "work")
        original = self.config.read_text()
        self.install()
        self.assertEqual(self.config.read_text(), original)
        self.assertTrue(self.native.is_symlink())
        self.assertEqual(self.native.resolve(), self.binary)
        self.assertEqual((self.home / ".bashrc").read_text().count("# >>> claude-account-manager >>>"), 1)
        self.assertEqual(self.run_claude("--account", "work")["active"], "work")

    def test_shell_hook_overrides_path_and_alias(self):
        script = 'alias claude="false"\nsource "$HOME/.bashrc"\nclaude --account work --version'
        self.manage("add", "work")
        # Use only the generated block: a clean temporary HOME has no unrelated shell config.
        result = self.invoke(["bash", "-c", script])
        self.assertEqual(json.loads(result.stdout)["active"], "work")

    def test_native_update_is_picked_up_without_reinstall(self):
        updated = self.root / "updated-claude"
        updated.write_text(FAKE_CLAUDE.replace('"hint":', '"updated": True, "hint":'))
        updated.chmod(0o755)
        self.native.unlink()
        self.native.symlink_to(updated)
        self.assertTrue(self.run_claude("--version")["updated"])

    def test_status_uses_official_cli_and_override_warning_hides_values(self):
        self.manage("add", "work")
        result = self.manage("status", "work", "--json", extra_env={"ANTHROPIC_API_KEY": "do-not-print"})
        self.assertTrue(json.loads(result.stdout)["loggedIn"])
        self.assertIn("ANTHROPIC_API_KEY", result.stderr)
        self.assertNotIn("do-not-print", result.stdout + result.stderr)

    def test_router_binary_recursion_is_rejected(self):
        self.invoke([str(self.wrapper), "--version"],
                    extra_env={"CLAUDE_ACCOUNT_REAL_CLAUDE": str(self.wrapper)}, expected=1)
        alias = self.root / "router-alias"
        alias.symlink_to(self.wrapper)
        self.invoke([str(self.wrapper), "--version"],
                    extra_env={"CLAUDE_ACCOUNT_REAL_CLAUDE": str(alias)}, expected=1)

    def test_status_all_json_identifies_each_account(self):
        self.manage("add", "work")
        statuses = json.loads(self.manage("status", "--all", "--json").stdout)
        self.assertEqual([row["account"] for row in statuses], ["default", "work"])
        self.assertTrue(all(row["status"]["loggedIn"] for row in statuses))

    def test_installer_preserves_explicit_config_directory_mode(self):
        separate = self.root / "custom-config.toml"
        self.invoke([str(REPOSITORY / "install-claude.sh"), "--prefix", str(self.prefix),
                     "--config", str(separate), "--claude-binary", str(self.native)],
                    extra_env={"CLAUDE_CONFIG_DIR": str(self.home / "existing-claude")})
        result = self.run_claude("--version", extra_env={"CLAUDE_ACCOUNTS_CONFIG": str(separate)})
        self.assertEqual(result["config_dir"], str(self.home / "existing-claude"))

    def test_mapping_without_trailing_newline_and_exact_path(self):
        self.manage("add", "work")
        with self.config.open("a") as handle:
            handle.write('\n[exact_paths]\n' + json.dumps(str(self.home)) + ' = "work"')
        self.manage("map", "work", str(self.home / "company"))
        self.assertEqual(self.manage("which", str(self.home)).stdout.strip(), "work")
        self.assertEqual(self.manage("which", str(self.home / "unmapped")).stdout.strip(), "default")
        with self.config.open("rb") as handle:
            self.assertIn(str(self.home / "company"), tomllib.load(handle)["paths"])


if __name__ == "__main__":
    unittest.main()
