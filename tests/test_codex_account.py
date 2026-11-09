from __future__ import annotations

import base64
import io
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "codex-account"
loader = importlib.machinery.SourceFileLoader("codex_account", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
assert spec is not None
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
loader.exec_module(module)


def fake_jwt(payload: dict[str, object]) -> str:
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"header.{encoded}.signature"


class FakePluginWorld:
    def __init__(
        self,
        plugins: dict[str, set[tuple[str, str]]],
        *,
        failed_snapshot_account: str | None = None,
        apps_needing_auth: dict[tuple[str, str, str], list[str]] | None = None,
    ):
        self.plugins = {name: set(installed) for name, installed in plugins.items()}
        self.failed_snapshot_account = failed_snapshot_account
        self.apps_needing_auth = apps_needing_auth or {}
        self.install_calls: list[tuple[str, str, str, dict[str, object]]] = []
        self.mutation_started = False

    @staticmethod
    def remote_plugin_id(identity: tuple[str, str]) -> str:
        return f"remote-id:{identity[0]}:{identity[1]}"

    def client(self, config: module.Config, account: module.Account) -> FakePluginClient:
        return FakePluginClient(self, account)


class FakePluginClient:
    def __init__(self, world: FakePluginWorld, account: module.Account):
        self.world = world
        self.account = account

    def __enter__(self) -> FakePluginClient:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        return None

    def request(self, method: str, params: dict[str, object]) -> object:
        if method == module.PLUGIN_INSTALLED_METHOD:
            if (
                self.account.name == self.world.failed_snapshot_account
                and not self.world.mutation_started
            ):
                return {
                    "marketplaces": [],
                    "marketplaceLoadErrors": [{"message": "private local path"}],
                }
            grouped: dict[str, list[dict[str, object]]] = {}
            for marketplace, plugin in sorted(self.world.plugins[self.account.name]):
                grouped.setdefault(marketplace, []).append(
                    {
                        "name": plugin,
                        "remotePluginId": self.world.remote_plugin_id((marketplace, plugin)),
                        "source": {"type": "remote"},
                        "installed": True,
                    }
                )
            return {
                "marketplaces": [
                    {"name": name, "plugins": rows} for name, rows in sorted(grouped.items())
                ],
                "marketplaceLoadErrors": [],
            }
        if method == module.PLUGIN_INSTALL_METHOD:
            marketplace = str(params["remoteMarketplaceName"])
            remote_plugin_id = str(params["pluginName"])
            identity = next(
                (
                    (candidate_marketplace, candidate_plugin)
                    for account_plugins in self.world.plugins.values()
                    for candidate_marketplace, candidate_plugin in account_plugins
                    if self.world.remote_plugin_id(
                        (candidate_marketplace, candidate_plugin)
                    )
                    == remote_plugin_id
                ),
                None,
            )
            if identity is None or identity[0] != marketplace:
                raise AssertionError("plugin/install did not receive the remote plugin ID")
            plugin = identity[1]
            self.world.mutation_started = True
            self.world.install_calls.append(
                (self.account.name, marketplace, remote_plugin_id, params)
            )
            self.world.plugins[self.account.name].add(identity)
            names = self.world.apps_needing_auth.get(
                (self.account.name, marketplace, plugin), []
            )
            return {
                "authPolicy": "ON_USE",
                "appsNeedingAuth": [{"name": name} for name in names],
            }
        raise AssertionError(f"unexpected RPC method: {method}")


class CodexAccountTests(unittest.TestCase):
    def setUp(self) -> None:
        self.original_account = os.environ.pop("CODEX_ACCOUNT", None)
        self.original_active_account = os.environ.pop("CODEX_ACCOUNT_ACTIVE", None)
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.personal = module.Account("personal", "Personal", root / "personal")
        self.work = module.Account("work", "Work", root / "work-home")
        self.config = module.Config(
            path=root / "config.toml",
            default_account="personal",
            announce=False,
            codex_binary=root / "codex",
            shared_home=root / "personal",
            accounts={"personal": self.personal, "work": self.work},
            paths={root / "projects": "work", root / "projects" / "personal": "personal"},
            exact_paths={root / "projects" / "personal" / "only": "work"},
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()
        os.environ.pop("CODEX_ACCOUNT", None)
        os.environ.pop("CODEX_ACCOUNT_ACTIVE", None)
        if self.original_account is not None:
            os.environ["CODEX_ACCOUNT"] = self.original_account
        if self.original_active_account is not None:
            os.environ["CODEX_ACCOUNT_ACTIVE"] = self.original_active_account

    def test_longest_path_rule_wins(self) -> None:
        root = Path(self.temp_dir.name)
        account, matched = module.select_account(
            self.config, root / "projects" / "personal" / "repo"
        )
        self.assertEqual(account.name, "personal")
        self.assertEqual(matched, root / "projects" / "personal")

    def test_exact_path_rule_matches_only_the_exact_directory(self) -> None:
        root = Path(self.temp_dir.name)
        exact, exact_match = module.select_account(
            self.config, root / "projects" / "personal" / "only"
        )
        nested, nested_match = module.select_account(
            self.config, root / "projects" / "personal" / "only" / "repo"
        )

        self.assertEqual(exact.name, "work")
        self.assertEqual(exact_match, root / "projects" / "personal" / "only")
        self.assertEqual(nested.name, "personal")
        self.assertEqual(nested_match, root / "projects" / "personal")

    def test_path_prefix_collision_does_not_match(self) -> None:
        root = Path(self.temp_dir.name)
        account, matched = module.select_account(self.config, root / "projects-evil" / "repo")
        self.assertEqual(account.name, "personal")
        self.assertIsNone(matched)

    def test_codex_cd_argument_is_used(self) -> None:
        root = Path(self.temp_dir.name)
        selected = module.target_directory(["exec", "-C", str(root / "projects"), "hello"])
        self.assertEqual(selected, (root / "projects").resolve(strict=False))

    def test_environment_override_is_consumed_without_pinning_child_processes(self) -> None:
        root = Path(self.temp_dir.name)
        os.environ["CODEX_ACCOUNT"] = "work"

        account, matched = module.select_account(self.config, root / "unmapped")
        child_env = module.account_env(account)

        self.assertEqual(account.name, "work")
        self.assertIsNone(matched)
        self.assertNotIn("CODEX_ACCOUNT", child_env)
        self.assertEqual(child_env["CODEX_ACCOUNT_ACTIVE"], "work")
        self.assertEqual(child_env["CODEX_HOME"], str(self.work.home))

    def test_account_env_prioritizes_router_for_nested_codex(self) -> None:
        router_dir = str(SCRIPT.resolve(strict=False).parent)
        original_path = os.pathsep.join(("/usr/bin", router_dir, "/bin"))

        with patch.dict(os.environ, {"PATH": original_path}):
            child_env = module.account_env(self.work)

        path_entries = child_env["PATH"].split(os.pathsep)
        self.assertEqual(path_entries[0], router_dir)
        self.assertEqual(path_entries.count(router_dir), 1)
        self.assertEqual(path_entries[1:], ["/usr/bin", "/bin"])

    def test_auth_inspection_never_returns_token_values(self) -> None:
        self.work.home.mkdir(parents=True)
        expires = int(datetime.now(timezone.utc).timestamp()) + 3600
        auth = {
            "auth_mode": "chatgpt",
            "last_refresh": datetime.now(timezone.utc).isoformat(),
            "tokens": {
                "access_token": fake_jwt({"exp": expires}),
                "id_token": fake_jwt({"exp": expires}),
                "refresh_token": "top-secret-refresh-token",
                "account_id": "top-secret-account-id",
            },
        }
        auth_path = self.work.home / "auth.json"
        auth_path.write_text(json.dumps(auth), encoding="utf-8")
        auth_path.chmod(0o600)

        inspected = module.inspect_auth(self.work)

        self.assertFalse(inspected["access_expired"])
        self.assertTrue(inspected["refresh_token_present"])
        serialized = json.dumps(inspected)
        self.assertNotIn("top-secret-refresh-token", serialized)
        self.assertNotIn("top-secret-account-id", serialized)

    def test_create_account_and_add_path_mapping(self) -> None:
        root = Path(self.temp_dir.name)
        config_path = root / "accounts.toml"
        config_path.write_text(
            "\n".join(
                (
                    "version = 1",
                    'default_account = "personal"',
                    'codex_binary = "/bin/true"',
                    f'shared_home = {json.dumps(str(root / "personal"))}',
                    "",
                    "[accounts.personal]",
                    'label = "Personal"',
                    f'home = {json.dumps(str(root / "personal"))}',
                    "",
                    "[paths]",
                    "",
                )
            ),
            encoding="utf-8",
        )

        old_config = os.environ.get("CODEX_ACCOUNTS_CONFIG")
        os.environ["CODEX_ACCOUNTS_CONFIG"] = str(config_path)
        try:
            config = module.load_config()
            config, account = module.create_account(config, "customer-one", "Customer One")
            config = module.add_path_mapping(config, account, str(root / "customer"))
        finally:
            if old_config is None:
                os.environ.pop("CODEX_ACCOUNTS_CONFIG", None)
            else:
                os.environ["CODEX_ACCOUNTS_CONFIG"] = old_config

        parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))
        self.assertEqual(parsed["accounts"]["customer-one"]["label"], "Customer One")
        self.assertEqual(parsed["paths"][str(root / "customer")], "customer-one")
        self.assertTrue((root / "personal" / "auth-customer-one").is_dir())

    def test_shell_init_uses_sibling_wrapper(self) -> None:
        expected = SCRIPT.resolve(strict=False).with_name("codex")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(module.command_shell_init(), 0)

        lines = output.getvalue().splitlines()
        self.assertEqual(lines[0], f"__codex_account_dir={expected.parent}")
        self.assertIn('export PATH="$__codex_account_dir', lines[2])
        self.assertEqual(lines[-1], f'codex() {{ command {expected} "$@"; }}')

    def test_shim_targets_router_dir_wrapper(self) -> None:
        self.assertEqual(
            module.shim_wrapper_path(), SCRIPT.resolve(strict=False).with_name("codex")
        )

    def test_shell_init_path_only_does_not_define_function(self) -> None:
        namespace = module.build_parser().parse_args(["shell-init", "--path-only"])
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(module.command_shell_init(path_only=namespace.path_only), 0)
        self.assertIn('export PATH=', output.getvalue())
        self.assertNotIn('codex()', output.getvalue())

    def test_plugin_sync_plans_union_of_installed_remote_plugins(self) -> None:
        response = {
            "marketplaces": [
                {
                    "name": "market",
                    "plugins": [
                        {
                            "name": "remote",
                            "remotePluginId": "remote-id",
                            "source": {"type": "remote"},
                            "installed": True,
                        },
                        {"name": "uninstalled", "source": {"type": "remote"}, "installed": False},
                        {"name": "local", "source": {"type": "local"}, "installed": True},
                    ],
                }
            ],
            "marketplaceLoadErrors": [],
        }
        snapshots = {
            "personal": module.installed_remote_plugins(response),
            "work": {("other-market", "plugin")},
        }

        union, missing = module.plan_plugin_sync(snapshots)

        self.assertEqual(union, {("market", "remote"), ("other-market", "plugin")})
        self.assertEqual(missing["personal"], {("other-market", "plugin")})
        self.assertEqual(missing["work"], {("market", "remote")})

    def test_plugin_sync_load_failure_prevents_all_installs(self) -> None:
        world = FakePluginWorld(
            {
                "personal": {("market", "plugin")},
                "work": set(),
            },
            failed_snapshot_account="work",
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(module, "AppServerClient", side_effect=world.client),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            result = module.command_plugins_sync(self.config, module.argparse.Namespace(apply=True))

        self.assertEqual(result, 2)
        self.assertEqual(world.install_calls, [])
        self.assertIn("no installations performed", stderr.getvalue())

    def test_plugin_sync_reports_apps_needing_auth_without_starting_oauth(self) -> None:
        world = FakePluginWorld(
            {"personal": {("market", "plugin")}, "work": set()},
            apps_needing_auth={("work", "market", "plugin"): ["Drive", "Slack"]},
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(module, "AppServerClient", side_effect=world.client),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            result = module.command_plugins_sync(self.config, module.argparse.Namespace(apply=True))

        self.assertEqual(result, 0)
        self.assertIn("auth pending for Drive, Slack", stdout.getvalue())
        self.assertEqual(len(world.install_calls), 1)
        self.assertEqual(
            world.install_calls[0][2],
            world.remote_plugin_id(("market", "plugin")),
        )
        self.assertEqual(stderr.getvalue(), "")

    def test_plugin_sync_rpc_errors_report_only_http_status(self) -> None:
        client = module.AppServerClient(self.config, self.work)
        rpc_error = {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {
                "code": -32600,
                "message": (
                    "request to https://private.example/plugins/pages?token=secret "
                    "failed with status 404 Plugin not found"
                ),
            },
        }
        with (
            patch.object(client, "_send"),
            patch.object(client, "_read_message", return_value=rpc_error),
            self.assertRaises(module.PluginSyncError) as raised,
        ):
            client.request("plugin/install", {})

        self.assertEqual(str(raised.exception), "JSON-RPC error -32600 (HTTP 404)")
        self.assertNotIn("private.example", str(raised.exception))
        self.assertNotIn("secret", str(raised.exception))

    def test_plugin_sync_readback_uses_fresh_client(self) -> None:
        world = FakePluginWorld(
            {"personal": {("market", "plugin")}, "work": set()}
        )
        def cached_client(config, account):
            client = world.client(config, account)
            snapshot = client.request(module.PLUGIN_INSTALLED_METHOD, {})
            original_request = client.request
            def request(method, params):
                if method == module.PLUGIN_INSTALLED_METHOD:
                    return snapshot
                return original_request(method, params)
            client.request = request
            return client
        with patch.object(module, "AppServerClient", side_effect=cached_client), redirect_stdout(io.StringIO()):
            result = module.command_plugins_sync(self.config, module.argparse.Namespace(apply=True))
        self.assertEqual(result, 0)
        self.assertEqual(len(world.install_calls), 1)

    def test_plugin_sync_apply_is_idempotent(self) -> None:
        world = FakePluginWorld(
            {"personal": {("market", "plugin")}, "work": {("market", "plugin")}}
        )
        stdout = io.StringIO()
        with patch.object(module, "AppServerClient", side_effect=world.client), redirect_stdout(stdout):
            result = module.command_plugins_sync(self.config, module.argparse.Namespace(apply=True))

        self.assertEqual(result, 0)
        self.assertEqual(world.install_calls, [])
        self.assertIn("all accounts match the remote plugin union", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()


class InstallShimTests(unittest.TestCase):
    def _config(self, root: Path, wrapper: Path) -> object:
        return module.Config(
            path=root / "config.toml",
            default_account="a",
            announce=False,
            codex_binary=root / "codex-raw",
            shared_home=root / "shared",
            accounts={"a": module.Account(name="a", label="a", home=root / "home-a")},
            paths={},
            exact_paths={},
        )

    def _world(self, tmp: str) -> tuple[Path, Path, Path, object]:
        root = Path(tmp)
        wrapper = root / "wrapper-codex"
        wrapper.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        wrapper.chmod(0o755)
        (root / "codex-raw").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        (root / "codex-raw").chmod(0o755)
        bin_dir = root / "node" / "bin"
        bin_dir.mkdir(parents=True)
        real = root / "node" / "codex.js"
        real.write_text("// npm entry\n", encoding="utf-8")
        target = bin_dir / "codex"
        target.symlink_to(Path("..") / "codex.js")
        return root, wrapper, target, self._config(root, wrapper)

    def test_install_shim_replaces_npm_symlink_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, wrapper, target, config = self._world(tmp)
            with (
                patch.object(module, "shim_wrapper_path", return_value=wrapper),
                patch.object(module, "shim_targets", return_value=[target]),
            ):
                check = module.command_install_shim(config, type("N", (), {"check": True})())
                self.assertEqual(check, 1)
                self.assertTrue(target.is_symlink())
                installed = module.command_install_shim(config, type("N", (), {"check": False})())
                self.assertEqual(installed, 0)
                self.assertFalse(target.is_symlink())
                content = target.read_text(encoding="utf-8")
                self.assertIn(module.SHIM_MARKER, content)
                self.assertIn(str(wrapper), content)
                self.assertTrue(os.access(target, os.X_OK))
                again = module.command_install_shim(config, type("N", (), {"check": True})())
                self.assertEqual(again, 0)
                self.assertTrue(module.shim_is_installed(target))

    def test_install_shim_updates_stale_shim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, wrapper, target, config = self._world(tmp)
            target.unlink()
            target.write_text(
                f'#!/usr/bin/env bash\n{module.SHIM_MARKER}: old\nexec "{root}/old/codex" "$@"\n',
                encoding="utf-8",
            )
            with (
                patch.object(module, "shim_wrapper_path", return_value=wrapper),
                patch.object(module, "shim_targets", return_value=[target]),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(module.command_install_shim(config, type("N", (), {"check": True})()), 1)
                self.assertEqual(module.command_install_shim(config, type("N", (), {"check": False})()), 0)
                self.assertTrue(module.shim_is_current(target))
                self.assertFalse((target.parent / "codex.npm-original").exists())

    def test_install_shim_refuses_recursive_wrapper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, wrapper, target, _ = self._world(tmp)
            config = self._config(root, wrapper)
            recursive = module.Config(**{**config.__dict__, "codex_binary": wrapper})
            with (
                patch.object(module, "shim_wrapper_path", return_value=wrapper),
                patch.object(module, "shim_targets", return_value=[target]),
            ):
                with self.assertRaises(module.ConfigError):
                    module.command_install_shim(recursive, type("N", (), {"check": False})())
                self.assertTrue(target.is_symlink())
