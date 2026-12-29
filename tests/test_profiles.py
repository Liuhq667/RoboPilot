from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from robopilot.transport import ChatError
from robopilot import profiles, providers
from robopilot.__main__ import main, parse
from robopilot.profiles import ProfileStore, model_choices, model_status, REFRESH_SECONDS
from robopilot.session import Session


CUSTOM = {"provider": "custom", "base_url": "https://api.example.com/v1", "model": "org/model",
          "name": "训练分析", "save": True}


class Profiles(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "connections.sqlite3"
        self.store = ProfileStore(self.path)
        self.keys = {}
        self.enterContext(patch.dict(os.environ, {env: "" for _, env, _ in providers.PROVIDERS.values()}))
        self.vault = self.enterContext(patch.object(providers, "_vault", side_effect=self.fake_vault))
        self.discover = self.enterContext(patch("robopilot.profiles.discover", return_value=[]))
        self.hidden = self.enterContext(patch.object(providers, "read_api_key", return_value="fake-credential-abcdef"))
        self.https = self.enterContext(patch("robopilot.transport.http.client.HTTPSConnection",
                                             side_effect=AssertionError("不应联网")))

    def fake_vault(self, target, action="read", key=None):
        if action == "read":
            return self.keys.get(target)
        if action == "set":
            self.keys[target] = key
        if action == "delete":
            self.keys.pop(target, None)

    def windows_locations(self):
        local = self.root / "old user #1"
        old = local / "RoboPilot" / "connections.sqlite3"
        new = self.root / "project" / ".robopilot" / "connections.sqlite3"
        self.enterContext(patch.object(profiles.sys, "platform", "win32"))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(local)}))
        self.enterContext(patch.object(profiles, "DEFAULT_CONNECTIONS", new, create=True))
        known = self.enterContext(patch.object(profiles, "_known_local_appdata", return_value=local, create=True))
        return old, new, known

    def test_windows_lazy_migration_uses_identity_without_accessing_credentials(self):
        old, new, known = self.windows_locations()
        self.discover.return_value = ["org/a", "org/b"]
        prior = ProfileStore(old)
        a = prior.connect(CUSTOM)
        prior.connect(dict(CUSTOM, name="另一条"))
        prior.toggle_favorite(a.profile_id, "org/a")
        prior.remember(a, success=True)
        memory = self.root / "memory.sqlite3"
        first = Session(a, db=memory)
        first.configure(budget="12", price_in="2", price_out="3")
        first.close()
        original = old.read_bytes()
        expected = prior.profiles()
        self.vault.reset_mock()
        self.discover.reset_mock()
        self.hidden.reset_mock()
        store = ProfileStore()
        self.assertEqual(store.path, new)
        known.assert_not_called()
        self.assertFalse(new.parent.exists())
        self.assertEqual(store.profiles(), expected)
        self.assertEqual(ProfileStore(new).profiles(), expected)
        self.assertEqual(old.read_bytes(), original)
        self.assertEqual(list(old.parent.iterdir()), [old])
        self.assertNotIn(a.key.encode(), new.read_bytes())
        self.vault.assert_not_called()
        self.discover.assert_not_called()
        self.hidden.assert_not_called()
        resumed = Session(store.pick(a.profile_id, "org/a"), db=memory)
        self.addCleanup(resumed.close)
        self.assertEqual(resumed.settings_view()["budget"], "12")
        self.assertEqual(resumed.client.scope, a.scope)
        known.reset_mock()
        for entry in expected:
            store.delete(entry["id"])
        self.assertEqual(ProfileStore().profiles(), [])
        known.assert_not_called()
        self.assertEqual(old.read_bytes(), original)

    def test_windows_first_save_keeps_legacy_records_and_omits_unrelated_columns(self):
        old, new, _ = self.windows_locations()
        old.parent.mkdir(parents=True)
        with closing(sqlite3.connect(old)) as db, db:
            db.execute("CREATE TABLE connections(id TEXT PRIMARY KEY, name TEXT, provider TEXT, "
                       "model TEXT, base_url TEXT, other TEXT)")
            db.execute("INSERT INTO connections VALUES(?,?,?,?,?,?)",
                       ("a" * 32, "旧模型", "openai", "manual", None, "never-copy-this-value"))
        original = old.read_bytes()
        store = ProfileStore()
        b = store.connect(CUSTOM)
        self.assertEqual([entry["id"] for entry in store.profiles()], [b.profile_id, "a" * 32])
        self.assertEqual(old.read_bytes(), original)
        self.assertNotIn(b"never-copy-this-value", new.read_bytes())

    def test_windows_failed_import_keeps_original_and_can_retry(self):
        old, new, _ = self.windows_locations()
        old.parent.mkdir(parents=True)
        old.write_bytes(b"damaged")
        with self.assertRaises(ChatError):
            ProfileStore().profiles()
        self.assertEqual(old.read_bytes(), b"damaged")
        self.assertFalse(new.exists())
        self.assertFalse(new.parent.exists() and list(new.parent.iterdir()))
        old.unlink()
        previous = ProfileStore(old)
        previous.connect(CUSTOM)
        self.assertEqual(ProfileStore().profiles(), previous.profiles())

    def test_windows_import_does_not_publish_partially_valid_connections(self):
        old, new, _ = self.windows_locations()
        store = ProfileStore(old)
        store.connect(CUSTOM)
        store.connect(dict(CUSTOM, name="旧目录中的另一条"))
        with closing(sqlite3.connect(old)) as db, db:
            db.execute("UPDATE connections SET id='invalid' WHERE rowid=2")
        original = old.read_bytes()
        self.vault.reset_mock()
        with self.assertRaises(ChatError):
            ProfileStore().profiles()
        self.assertEqual(old.read_bytes(), original)
        self.assertFalse(new.exists())
        self.assertEqual(list(new.parent.iterdir()), [])
        self.vault.assert_not_called()

    def test_windows_active_legacy_transaction_is_not_read_as_a_stale_snapshot(self):
        old, new, _ = self.windows_locations()
        source = ProfileStore(old)
        source.connect(CUSTOM)
        with closing(sqlite3.connect(old)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE connections SET name='in progress'")
            with self.assertRaises(ChatError):
                ProfileStore().profiles()
            self.assertFalse(new.exists())
            db.rollback()
        self.assertEqual(ProfileStore().profiles(), source.profiles())

    def test_windows_concurrent_first_open_preserves_a_competing_connection_store(self):
        old, new, _ = self.windows_locations()
        ProfileStore(old).connect(CUSTOM)
        other = ProfileStore(self.path)
        other.connect(dict(CUSTOM, name="并发窗口"))
        expected = other.profiles()

        def publish_another_store(*args):
            new.write_bytes(self.path.read_bytes())
            raise FileExistsError

        target = (Path, "rename") if os.name == "nt" else (os, "link")
        with patch.object(*target, side_effect=publish_another_store):
            self.assertEqual(ProfileStore().profiles(), expected)
        self.assertEqual(list(new.parent.iterdir()), [new])

    def test_windows_never_imports_a_linked_or_redirected_legacy_file(self):
        old, new, known = self.windows_locations()
        old.parent.mkdir(parents=True)
        ProfileStore(old).connect(CUSTOM)
        genuine = Path.lstat
        linked = Mock(wraps=genuine(old), st_nlink=2, st_file_attributes=0, st_mode=genuine(old).st_mode)
        with patch.object(Path, "lstat", lambda p: linked if p == old else genuine(p)), self.assertRaises(ChatError):
            ProfileStore().profiles()
        self.assertFalse(new.exists())
        known.return_value = self.root / "different-user"
        self.assertEqual(ProfileStore().profiles(), [])
        self.assertFalse(new.exists())

    def test_explicit_store_and_non_windows_store_ignore_legacy_location(self):
        old, new, known = self.windows_locations()
        ProfileStore(old).connect(CUSTOM)
        self.assertEqual(ProfileStore(self.path).profiles(), [])
        with patch.object(profiles.sys, "platform", "linux"), patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root)}):
            self.assertEqual(ProfileStore().path, self.root / "robopilot" / "connections.sqlite3")
            self.assertEqual(ProfileStore().profiles(), [])
        known.assert_not_called()
        self.assertFalse(new.exists())

    def test_windows_without_legacy_has_no_file_until_first_save(self):
        old, new, _ = self.windows_locations()
        store = ProfileStore()
        self.assertFalse(store.profiles())
        self.assertFalse(new.exists())
        store.connect(CUSTOM)
        self.assertTrue(new.is_file())
        self.assertFalse(old.exists())

    def test_add_without_a_model_then_reopen_the_same_connection(self):
        self.discover.return_value = ["deepseek-v4-pro"]
        key = "sk-" + "a"*20
        form = dict(provider="deepseek", api_key=key, model=None)
        with patch("robopilot.profiles.sys.platform", "win32"):
            client = self.store.add_api(form)
        self.assertNotIn("api_key", form)
        self.assertEqual(client.model, "deepseek-v4-pro")
        self.assertNotIn(key.encode(), self.path.read_bytes())
        store = ProfileStore(self.path)
        entry, = store.profiles()
        self.assertEqual(store.pick(entry["id"], entry["model"]).key, key)
        self.hidden.assert_not_called()
        self.discover.assert_called_once()
        store.delete(entry["id"])
        self.assertFalse(self.keys)
        self.assertEqual(ProfileStore(self.path).profiles(), [])

    def test_duplicate_names_are_stable_and_independent_of_secrets(self):
        self.discover.return_value = ["deepseek-flash"]
        choice = dict(provider="deepseek", save=True)
        first = self.store.connect(choice, api_key="sample-first-key")
        second = self.store.connect(choice, api_key="sample-second-key")
        self.assertEqual((first.connection_name, second.connection_name), ("DeepSeek", "DeepSeek 2"))
        self.store.pick(first.profile_id, first.model)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE connections SET name='DeepSeek'")
        names = {item["id"]: item["name"] for item in ProfileStore(self.path).profiles()}
        self.assertEqual(names, {first.profile_id: "DeepSeek", second.profile_id: "DeepSeek 2"})
        third = self.store.connect(choice, api_key="sample-third-key")
        self.assertEqual(third.connection_name, "DeepSeek 3")
        again = self.store.pick(second.profile_id, second.model)
        self.assertEqual(again.connection_name, "DeepSeek 2")
        self.assertEqual(again.key, "sample-second-key")
        self.store.delete(first.profile_id)
        self.assertEqual(self.store.pick(third.profile_id, third.model).connection_name, "DeepSeek 3")

    def test_duplicate_name_respects_length_and_reserved_suffix(self):
        name = "A" * 64
        self.store.connect(dict(CUSTOM, name=name))
        self.store.connect(dict(CUSTOM, name="A" * 62 + " 2"))
        again = self.store.connect(dict(CUSTOM, name=name))
        self.assertEqual(again.connection_name, "A" * 62 + " 3")

    def test_probe_never_writes_or_guesses_ambiguous_keys(self):
        with self.assertRaises(ChatError):
            self.store.test_api(dict(provider="auto", api_key="sk-"+"x"*20))
        with self.assertRaises(ChatError):
            self.store.test_api(dict(provider="qwen", api_key="sk-proj-"+"x"*20))
        self.discover.assert_not_called()
        self.discover.return_value = ["gpt-6-luna"]
        self.assertIn("1 个模型", self.store.test_api(dict(provider="auto", api_key="sk-proj-"+"x"*20)))
        self.assertEqual(self.discover.call_args.args[0].provider, "openai")
        self.assertEqual(providers.detect_provider("sk-tp-"+"0"*12), "tencent_plan")
        self.assertIsNone(providers.detect_provider("sk-"+"x"*32))
        self.assertEqual(providers.detect_provider(None, "https://api.moonshot.cn/v1"), "kimi")
        self.vault.assert_not_called()
        self.https.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_delete_one_api_does_not_touch_another_or_keep_false_removal(self):
        first = self.store.connect(CUSTOM)
        second = self.store.connect(dict(CUSTOM, name="另一把密钥"))
        self.vault.side_effect = ChatError("模拟凭据库拒绝删除")
        with self.assertRaises(ChatError):
            self.store.delete(first.profile_id)
        self.assertEqual(len(self.store.profiles()), 2)
        self.vault.side_effect = self.fake_vault
        self.store.delete(first.profile_id)
        other, = self.store.profiles()
        self.assertEqual(other["id"], second.profile_id)
        self.assertEqual(len(self.keys), 1)
        self.assertTrue(next(iter(self.keys)).endswith(second.profile_id))

    def test_failed_readback_does_not_leave_false_saved_record(self):
        self.vault.side_effect = lambda *args, **kwargs: None
        with self.assertRaisesRegex(ChatError, "未能读回"):
            self.store.connect(CUSTOM)
        self.assertEqual(self.store.profiles(), [])
        self.assertEqual(self.vault.call_args.args[1], "delete")

    def test_restore_failed_readback_does_not_leave_a_credential(self):
        self.store.connect(CUSTOM)
        self.keys.clear()
        entry, = self.store.profiles()

        def unreadable(target, action="read", key=None):
            if action != "read":
                self.fake_vault(target, action, key)

        self.vault.side_effect = unreadable
        with self.assertRaises(ChatError):
            self.store.connect(dict(entry, save=True))
        self.assertFalse(self.keys)
        self.assertEqual(self.store.profiles(), [entry])

    def test_restore_rechecks_connection_after_discovery(self):
        self.store.connect(CUSTOM)
        entry, = self.store.profiles()
        self.keys.clear()
        self.discover.side_effect = lambda client: self.store.delete(entry["id"])
        with self.assertRaises(ChatError):
            self.store.connect(dict(entry, save=True))
        self.assertFalse(self.keys)
        self.assertFalse(self.store.profiles())

    def test_restore_does_not_overwrite_concurrent_repair(self):
        self.store.connect(CUSTOM)
        entry, = self.store.profiles()
        target, = self.keys
        self.keys.clear()
        self.discover.side_effect = lambda client: self.keys.update({target: "another-test-value"})
        with self.assertRaises(ChatError):
            self.store.connect(dict(entry, save=True))
        self.assertEqual(self.keys[target], "another-test-value")

    def test_restart_and_other_computer(self):
        a = self.store.connect(CUSTOM)
        self.assertNotIn(a.key.encode(), self.path.read_bytes())
        self.assertNotIn(a.key, repr(a))
        self.assertNotIn(a.key, str(self.store.profiles()))
        restart = ProfileStore(self.path)
        entry, = restart.profiles()
        again = restart.connect(dict(entry, save=True))
        self.assertEqual(again.key, a.key)
        self.assertEqual(again.model, "org/model")
        self.hidden.assert_called_once()
        self.assertEqual(len(restart.profiles()), 1)
        self.keys.clear()
        self.hidden.return_value = "new-machine-fake-key"
        b = restart.connect(dict(entry, save=True))
        self.assertEqual(b.key, self.hidden.return_value)
        self.assertEqual(self.hidden.call_count, 2)
        self.assertNotIn(b.key.encode(), self.path.read_bytes())
        self.assertEqual(restart.connect(entry).key, b.key)
        self.assertEqual(self.hidden.call_count, 2)

    def test_one_key_for_two_models_switch_without_second_entry(self):
        self.discover.return_value = ["deepseek-flash", "deepseek-v4-pro"]
        first = self.store.connect({"provider": "deepseek", "save": True})
        entry, = self.store.profiles()
        self.assertEqual(entry["models"], self.discover.return_value)
        second = self.store.pick(entry["id"], "deepseek-v4-pro")
        self.assertEqual(second.key, first.key)
        self.assertEqual(second.model, "deepseek-v4-pro")
        self.hidden.assert_called_once()
        self.discover.assert_called_once()
        updated, = self.store.profiles()
        self.assertEqual(updated["id"], entry["id"])
        self.assertEqual(len(self.keys), 1)
        self.assertEqual(updated["model"], "deepseek-v4-pro")
        self.hidden.return_value = "another-fake-secret"
        self.discover.return_value = ["qwen-plus", "qwen-flash"]
        other = self.store.connect({"provider": "qwen", "save": True})
        self.assertEqual(len(self.store.profiles()), 2)
        self.store.delete(first.profile_id)
        self.assertEqual(len(self.keys), 1)
        self.assertEqual(self.store.pick(other.profile_id, "qwen-flash").key, other.key)
        with self.assertRaises(ChatError):
            self.store.connect(entry)

    def test_discover_custom_without_manual_model_refresh_and_auth_errors(self):
        self.discover.return_value = ["org/a", "org/b"]
        c = self.store.connect(dict(CUSTOM, model=None))
        self.assertEqual(c.model, "org/a")
        self.discover.return_value = ["org/a", "org/b", "org/c"]
        self.assertEqual(self.store.refresh(c), 3)
        self.assertEqual(self.store.pick(c.profile_id, "org/c").model, "org/c")
        self.discover.side_effect = ChatError("拒绝", status=401)
        with self.assertRaises(ChatError):
            self.store.connect({"provider": "deepseek", "save": True})
        self.assertEqual(len(self.keys), 1)

    def test_catalog_failure_keeps_candidates_marked_unconfirmed(self):
        self.discover.side_effect = ChatError("超时")
        client = self.store.connect({"provider": "deepseek", "save": True})
        self.assertFalse(client.verified)
        self.assertIn("deepseek-flash", client.models)
        self.assertIn("deepseek-v4-pro", client.models)
        self.assertFalse(self.store.profiles()[0]["verified"])
        with self.assertRaises(ChatError):
            self.store.connect(dict(CUSTOM, model=None))

    def test_catalog_failure_can_be_retried_from_chat(self):
        self.discover.side_effect = [ChatError("超时"), ["deepseek-flash", "org/robot"]]
        client = self.store.connect({"provider": "deepseek", "save": True})
        session = Session(client, store=self.store, db=":memory:")
        self.addCleanup(session.close)
        self.assertIn("/refresh-models", client.catalog_notice)
        result = session.ask("/refresh-models")
        self.assertIn("org/robot", session.ask("/models"))
        self.assertNotIn("F6", result + session.ask("/model") + session.ask("/models"))
        self.assertEqual(session.turns, [])

    def test_temporary_connection_creates_no_files(self):
        c = self.store.connect(dict(CUSTOM, save=False))
        self.store.remember(c, success=True)
        items, current = model_choices(self.store, c)
        self.assertEqual(current, ("temporary", "org/model"))
        self.assertTrue(items[0]["temporary"])
        self.assertEqual(model_status(items[0], "org/model"), "曾成功调用")
        self.assertFalse(self.path.exists())
        self.vault.assert_not_called()

    def test_catalog_per_model_status_navigating_and_credentials(self):
        self.discover.return_value = ["org/listed", "org/old"]
        a = self.store.connect(CUSTOM)
        self.hidden.return_value = "different-test-secret"
        b = self.store.connect(dict(CUSTOM, name="另一组"))
        before = self.store.profiles()
        self.assertEqual(before[0]["id"], b.profile_id)
        self.assertTrue(before[0]["recent"])
        self.assertFalse(before[1]["recent"])
        self.assertEqual(model_status(before[0], "org/listed"), "接口列出")
        self.assertEqual(model_status(before[0], "org/model"), "未验证")
        self.vault.reset_mock()
        self.assertTrue(self.store.toggle_favorite(a.profile_id, "org/listed"))
        a.select_model("org/listed")
        self.store.remember(a)
        restart = ProfileStore(self.path)
        selection, current = model_choices(restart, a)
        self.assertEqual(current, (a.profile_id, "org/listed"))
        self.assertEqual(selection[0]["favorites"], ["org/listed"])
        self.assertEqual(model_status(selection[0], "org/listed"), "接口列出")
        self.store.remember(a, success=True)
        first, second = restart.profiles()
        self.assertEqual(first["id"], a.profile_id)
        self.assertEqual(first["model"], "org/listed")
        self.assertEqual(model_status(first, "org/listed"), "曾成功调用")
        self.assertEqual(model_status(second, "org/listed"), "接口列出")
        self.assertFalse(second["favorites"])
        self.assertFalse(self.store.toggle_favorite(a.profile_id, "org/listed"))
        self.vault.assert_not_called()
        self.store.delete(a.profile_id)
        with self.assertRaises(ChatError):
            restart.toggle_favorite(a.profile_id, "org/listed")
        self.assertEqual([x["id"] for x in restart.profiles()], [b.profile_id])

    def test_stale_refresh_for_selected_key_preserves_selection_and_uncertainty(self):
        self.discover.return_value = ["org/listed", "org/old"]
        a = self.store.connect(CUSTOM)
        b = self.store.connect(dict(CUSTOM, name="另一组"))
        self.store.toggle_favorite(a.profile_id, "org/listed")
        checked = self.store.profiles()[1]["catalog_checked"]
        self.discover.reset_mock()
        self.vault.reset_mock()
        with patch("robopilot.profiles.time.time", return_value=checked + REFRESH_SECONDS - 1):
            self.store.pick(a.profile_id, "org/listed")
        self.discover.assert_not_called()
        self.discover.return_value = ["org/new"]
        with patch("robopilot.profiles.time.time", return_value=checked + REFRESH_SECONDS):
            client = self.store.pick(a.profile_id, "org/old")
        self.discover.assert_called_once_with(client)
        self.assertEqual(client.model, "org/old")
        self.assertIn("未在接口清单", client.catalog_notice)
        self.assertEqual(client.listed, ["org/new"])
        self.assertCountEqual(client.models, ["org/listed", "org/new", "org/old"])
        self.assertEqual(model_status(self.store.profiles()[0], "org/old"), "未验证")
        self.assertTrue(all(x.args[0].endswith(a.profile_id) for x in self.vault.call_args_list))
        self.assertEqual(self.store.profiles()[1]["id"], b.profile_id)
        self.assertEqual(self.store.profiles()[1]["listed"], ["org/listed", "org/old"])

    def test_missing_current_official_candidates_are_selectable_but_not_listed(self):
        self.discover.return_value = ["gpt-4.1-mini"]
        client = self.store.connect({"provider": "openai", "model": "gpt-4.1-mini", "save": True})
        self.assertEqual(client.models, ["gpt-4.1-mini"])
        self.assertTrue(self.store.toggle_favorite(client.profile_id, "gpt-6.2-sol"))
        (entry,), current = model_choices(self.store, None)
        self.assertIsNone(current)
        self.assertEqual(entry["models"][:2], ["gpt-4.1-mini", "gpt-6.2-sol"])
        self.assertIn("gpt-6.3-astra", entry["models"])
        self.assertEqual(entry["listed"], ["gpt-4.1-mini"])
        self.assertEqual(model_status(entry, "gpt-6.2-sol"), "未验证")
        self.assertEqual(model_status(entry, "gpt-6.3-astra"), "未验证")
        self.assertEqual(model_status(entry, "gpt-4.1-mini"), "接口列出")
        selected = self.store.pick(client.profile_id, "gpt-6.3-astra")
        self.assertEqual(selected.model, "gpt-6.3-astra")
        self.assertIn("未在接口清单", selected.catalog_notice)
        self.assertEqual(self.store.refresh(selected), 1)
        (entry,), current = model_choices(self.store, selected)
        self.assertEqual(current[1], "gpt-6.3-astra")
        self.assertEqual(entry["listed"], ["gpt-4.1-mini"])
        self.assertEqual(model_status(entry, "gpt-6.3-astra"), "未验证")
        self.assertNotIn("deepseek-flash", entry["models"])
        with self.assertRaises(ChatError):
            self.store.pick(client.profile_id, "deepseek-flash")

    def test_auto_refresh_failed_and_partial_do_not_wipe_cache(self):
        self.discover.return_value = ["org/a", "org/b"]
        c = self.store.connect(CUSTOM)
        checked = c.catalog_checked
        self.discover.side_effect = ChatError("timeout")
        with patch("robopilot.profiles.time.time", return_value=checked + REFRESH_SECONDS):
            again = self.store.pick(c.profile_id, "org/b")
        self.assertIn("缓存", again.catalog_notice)
        self.assertEqual(again.listed, ["org/a", "org/b"])
        self.assertEqual(self.store.profiles()[0]["catalog_checked"], checked)
        self.discover.side_effect = None
        self.discover.return_value = ["org/new"]
        again.catalog_partial = True
        with self.assertRaises(ChatError):
            self.store.refresh(again)
        self.assertEqual(self.store.profiles()[0]["listed"], ["org/a", "org/b"])

    def test_legacy_cache_not_proof_of_single_model_support(self):
        old = "a" * 32
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE connections(id TEXT PRIMARY KEY, name TEXT, provider TEXT, model TEXT,"
                       "base_url TEXT, catalog TEXT, verified INTEGER)")
            db.execute("INSERT INTO connections VALUES(?,?,?,?,?,?,?)",
                       (old, "旧连接", "openai", "manual", None, json.dumps(["manual", "old"]), 1))
        prior, = self.store.profiles()
        self.assertIn("gpt-6.3-astra", prior["models"])
        self.assertIn("gpt-6.2-sol", prior["models"])
        self.assertFalse(prior["verified"])
        self.assertFalse(prior["listed"])
        self.vault.assert_not_called()
        self.keys["connections/openai/" + old] = "testing-key"
        self.discover.return_value = ["gpt-6.3-astra"]
        c = self.store.connect(dict(prior, save=True))
        self.discover.assert_called_once_with(c)
        self.assertEqual(c.model, "manual")
        self.assertEqual(c.listed, ["gpt-6.3-astra"])
        self.assertNotIn("old", c.models)
        self.assertEqual(model_status(self.store.profiles()[0], "manual"), "未验证")

    def test_replacing_missing_credential_resets_verification_and_favorites(self):
        self.discover.return_value = ["org/a"]
        c = self.store.connect(CUSTOM)
        self.store.remember(c, success=True)
        self.store.toggle_favorite(c.profile_id, "org/a")
        self.keys.clear()
        self.hidden.return_value = "new-test-credential"
        self.discover.return_value = ["org/b"]
        self.store.connect(dict(self.store.profiles()[0], save=True))
        entry, = self.store.profiles()
        self.assertFalse(entry["favorites"])
        self.assertFalse(entry["successful"])
        self.assertEqual(entry["listed"], ["org/b"])
        self.assertEqual(model_status(entry, "org/model"), "未验证")

    def test_full_discovery_restart_switch_then_chat_with_separate_api_keys(self):
        from robopilot.catalog import discover
        self.discover.side_effect = discover
        self.https.side_effect = None
        response = self.https.return_value.getresponse.return_value
        response.status = 200
        def chat(model):
            return {"model": model, "choices": [{"finish_reason": "stop", "message": {
                "role": "assistant", "content": "测试正常"}}]}
        response.read.side_effect = [json.dumps(body).encode() for body in (
            {"data": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}]},
            {"data": [{"id": "org/robot-A"}, {"id": "org/robot-B"}]},
            chat("deepseek-v4-pro"), chat("org/robot-B"))]
        first = self.store.connect({"provider": "deepseek", "save": True})
        self.hidden.return_value = "second-fake-credential"
        other = self.store.connect(dict(CUSTOM, model=None))
        store = ProfileStore(self.path)
        s = Session(store.pick(first.profile_id, "deepseek-flash"), store=store, db=":memory:")
        self.addCleanup(s.close)
        self.assertIn("org/robot-B", s.ask("/models"))
        s.ask("/model deepseek-v4-pro")
        s.ask("第一家私有上下文")
        b = Session(store.pick(other.profile_id, "org/robot-B"), store=store, db=":memory:")
        self.addCleanup(b.close)
        b.ask("第二家的问题")
        requests = self.https.return_value.request.call_args_list
        self.assertEqual([r.args[0] for r in requests], ["GET", "GET", "POST", "POST"])
        self.assertEqual([r.args[1] for r in requests],
                         ["/models", "/v1/models", "/chat/completions", "/v1/chat/completions"])
        self.assertEqual([r.kwargs["headers"]["Authorization"] for r in requests],
                         ["Bearer " + c.key for c in (first, other, first, other)])
        self.assertEqual(json.loads(requests[2].kwargs["body"])["model"], "deepseek-v4-pro")
        self.assertEqual(json.loads(requests[3].kwargs["body"])["model"], "org/robot-B")
        self.assertNotIn("第一家私有上下文", requests[3].kwargs["body"].decode())
        self.assertEqual(self.hidden.call_count, 2)
        self.assertEqual(len(self.keys), 2)

    def test_address_change_never_reuses_key_or_memory(self):
        a = self.store.connect(CUSTOM)
        entry, = self.store.profiles()
        url = "https://api.example.com/v2"
        self.vault.reset_mock()
        with self.assertRaises(ChatError):
            self.store.connect(dict(entry, base_url=url))
        self.vault.assert_not_called()
        self.hidden.return_value = "another-sample-key"
        b = self.store.connect(dict(CUSTOM, base_url=url))
        self.assertNotEqual(a.key, b.key)
        for client in (a, b):
            session = Session(client, db=self.root / "chats.db")
            self.addCleanup(session.close)
            if client is a:
                session.ask("/remember 本机代号一")
            else:
                self.assertNotIn("代号", session.ask("/memory"))

    def test_vault_failure_does_not_leave_a_saved_connection(self):
        self.vault.side_effect = ChatError("无法访问模拟凭据库")
        with self.assertRaises(ChatError):
            self.store.connect(CUSTOM)
        self.assertEqual(self.store.profiles(), [])

    def test_bound_credentials_and_bad_inputs(self):
        os.environ["OPENAI_API_KEY"] = "fake-openai-key"
        c = self.store.connect(CUSTOM)
        self.assertNotEqual(c.key, os.environ["OPENAI_API_KEY"])
        for name in (c.key, "sk-" + "b" * 20, "x" * 100):
            with self.assertRaises(ChatError):
                self.store.connect(dict(CUSTOM, name=name))
        self.assertEqual(len(self.store.profiles()), 1)

    def test_custom_url_normalization_and_rejection(self):
        for value in ("https://API.EXAMPLE.COM:443/v1/", "https://api.example.com/v1/chat/completions"):
            self.assertEqual(providers.validate_base_url(value), CUSTOM["base_url"])
        for address in ("http://example.org/v1", "https://x:0", "https://x/a?key=b", "https://x/v1#y",
                        "https://a@b", "https://x:99999", "https://a//b", "https://x/../v1",
                        "https://x/%20", "https://x\\b", "https://a/\r\n", "https://x/sk-" + "a"*16):
            with self.subTest(address=address), self.assertRaises(ChatError):
                providers.validate_base_url(address)
        with self.assertRaises(ChatError):
            self.store.connect(dict(CUSTOM, base_url="https://example.com/" + self.hidden.return_value))
        for args in (["--live", "--provider", "custom"], ["--base-url", "https://test.example"],
                     ["--live", "--provider", "menu", "--ask", "test"]):
            with self.assertRaises(ChatError):
                parse(args)

    def test_menu_starts_chat_instead_of_opening_a_setup_page(self):
        with (patch("robopilot.profiles.ProfileStore", return_value=self.store),
              patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
              patch("robopilot.ui.PilotApp.run", autospec=True) as run, patch("builtins.print")):
            self.assertEqual(main(["--live", "--provider", "menu", "--stateless"]), 0)
            self.assertTrue(run.call_args.args[0].chat_first)
            self.hidden.assert_not_called()
            self.discover.assert_not_called()
            self.vault.assert_not_called()
