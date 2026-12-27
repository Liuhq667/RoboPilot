from contextlib import closing, contextmanager
import ctypes
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from .transport import ChatError
from . import providers
from .privacy import safe_text

REFRESH_SECONDS = 24 * 60 * 60
DEFAULT_CONNECTIONS = Path(__file__).resolve().parents[1] / ".robopilot" / "connections.sqlite3"
PROFILE_FIELDS = ("id", "name", "provider", "model", "base_url", "catalog", "verified", "catalog_checked",
                  "last_used", "favorites", "successful")


def discover(client):
    from .catalog import discover as fetch
    return fetch(client)


def _decode(value):
    try:
        items = json.loads(value)
        if isinstance(items, list):
            return list(dict.fromkeys(providers.validate_model(m) for m in items))
    except (ValueError, TypeError, ChatError, RecursionError):
        pass
    return []


def _models(profile):
    cached = _decode(profile.pop("catalog"))
    checked = profile["catalog_checked"]
    profile["verified"] = bool(profile["verified"] and cached and type(checked) is int and checked > 0)
    profile["listed"] = cached if profile["verified"] else []
    profile["favorites"] = _decode(profile["favorites"])
    profile["successful"] = _decode(profile["successful"])
    options = profile["listed"] or [*providers.MODEL_OPTIONS.get(profile["provider"], ()), *cached]
    profile["models"] = list(dict.fromkeys([*options, profile["model"], *profile["favorites"]]))
    return profile


def model_status(item, model):
    if model in item.get("successful", ()):
        return "曾成功调用"
    if model in item.get("listed", ()):
        return "接口列出"
    return "未验证"


def candidate_models(item):
    defaults = providers.MODEL_OPTIONS.get(item["provider"], ())
    return list(dict.fromkeys([*item["models"], *item.get("favorites", ()), *defaults]))


def order_models(models, item):
    listed = set(item.get("listed", ()))
    favorites = set(item.get("favorites", ()))
    return sorted(models, key=lambda model: (model not in listed, model not in favorites))


def model_choices(store, client):
    items = [dict(item) for item in store.profiles()] if store else []
    current = None
    if client is not None:
        identifier = client.profile_id or "temporary"
        current = (identifier, client.model)
        entry = next((i for i in items if i["id"] == identifier), None)
        if not entry or not getattr(client, "persist_choice", True):
            if not hasattr(client, "favorites"):
                client.favorites = []
            entry = dict(id=identifier, name=client.connection_name, provider=client.provider,
                         models=client.models, verified=client.verified, temporary=True,
                         listed=getattr(client, "listed", []), successful=getattr(client, "successful", []),
                         favorites=client.favorites)
        entry["models"] = [*entry["models"], client.model]
        items = [entry, *(i for i in items if i["id"] != identifier)]
    for item in items:
        item["models"] = order_models(candidate_models(item), item)
    return items, current


def _load_catalog(client):
    models = discover(client)
    if not models:
        raise ChatError("接口没有返回可用的模型 ID，请手动输入。")
    partial = getattr(client, "catalog_partial", False)
    if partial and client.verified:
        raise ChatError("未获取全部分页，保留上次完整清单。")
    client.listed = models
    client.catalog_checked = int(time.time())
    client.verified = True
    client.catalog_notice = "仅获取部分型号。输入 /refresh-models 重试。" if partial else ""
    client.models = list(dict.fromkeys([*models, client.model, *getattr(client, "favorites", ())]))
    return len(models)


def _name(value, key=""):
    if not (safe_text(value, key) and value.isprintable() and 1 <= len(value) <= 64):
        raise ChatError("连接名称限 1 至 64 个可显示字符，请勿填写密钥。")
    return value


def _unique_name(name, taken):
    candidate = name
    index = 2
    while candidate.casefold() in taken:
        suffix = f" {index}"
        candidate = name[:64 - len(suffix)].rstrip() + suffix
        index += 1
    return candidate


def _connection_names(rows):
    reserved = {_name(row["name"]).casefold() for row in rows}
    seen = set()
    for row in rows:
        name = row["name"]
        if name.casefold() in seen:
            name = _unique_name(name, reserved)
            row["name"] = name
            reserved.add(name.casefold())
        seen.add(name.casefold())
    return reserved


def _target(profile):
    scope = providers.scope_for(profile["provider"], profile["base_url"])
    if not re.fullmatch("[a-f0-9]{32}", profile["id"]):
        raise ChatError("已添加的连接编号无效。")
    return f"connections/{scope}/{profile['id']}"


def _known_local_appdata():
    if os.name != "nt":
        return None
    buffer = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x001C, None, 0, buffer) != 0:
        return None
    return Path(buffer.value)


def _local_file(path):
    if not path.is_absolute() or path.anchor.startswith(("\\\\", "//")) or ".." in path.parts:
        raise ChatError("连接目录必须位于本机的普通路径。")
    for item in (*reversed(path.parents), path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ChatError("连接目录中存在链接，未读取连接。")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ChatError("连接清单必须是单个本地普通文件。")
    return True


def _import_profiles(old, path):
    if any(os.path.lexists(str(old) + suffix) for suffix in ("-wal", "-journal")):
        raise ChatError("旧连接目录可能正在写入，请关闭旧版 RoboPilot 后重试。")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent, prefix=".import-") as directory:
        staged = ProfileStore(Path(directory) / path.name)
        with closing(sqlite3.connect(old.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
            source.execute("PRAGMA trusted_schema=OFF")
            if not source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='connections'").fetchone():
                raise ChatError("旧连接清单格式不正确，未导入。")
            columns = {row[1] for row in source.execute("PRAGMA table_info(connections)")}
            fields = [name for name in PROFILE_FIELDS if name in columns]
            if not set(PROFILE_FIELDS[:5]) <= columns:
                raise ChatError("旧连接清单缺少必要字段，未导入。")
            names = ",".join(fields)
            placeholders = ",".join("?" for _ in fields)
            with staged._db() as db:
                rows = source.execute(f"SELECT {names} FROM connections ORDER BY rowid")
                for row in rows:
                    entry = dict(zip(fields, row))
                    for field in ("catalog", "favorites", "successful"):
                        if field in entry:
                            entry[field] = json.dumps(_decode(entry[field]))
                    db.execute(f"INSERT INTO connections ({names}) VALUES ({placeholders})", tuple(entry.values()))
        staged.profiles()
        try:
            if os.name == "nt":
                staged.path.rename(path)
            else:
                os.link(staged.path, path)
        except FileExistsError:
            if not _local_file(path):
                raise


class ProfileStore:
    def __init__(self, path=None):
        self._windows_default = path is None and sys.platform == "win32"
        self._linux_default = path is None and sys.platform == "linux"
        if self._windows_default:
            path = DEFAULT_CONNECTIONS
        elif self._linux_default:
            base = Path(os.getenv("XDG_DATA_HOME", ""))
            if not base.is_absolute():
                base = Path.home() / ".local" / "share"
            path = base / "robopilot" / "connections.sqlite3"
        self.path = Path(path) if path is not None else None

    def _linux_directory(self, create):
        folder = self.path.parent
        try:
            exists = _local_file(self.path)
            if create:
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if folder.exists():
                info = folder.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ChatError("连接目录应仅限当前用户访问，请检查目录权限。")
            if create and not exists:
                try:
                    os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
                except FileExistsError:
                    pass
            if exists or create:
                if not _local_file(self.path):
                    raise ChatError("连接清单已变动，请重试。")
                info = self.path.lstat()
                if info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ChatError("连接清单应仅限当前用户访问，请检查文件权限。")
        except (OSError, ValueError):
            raise ChatError("无法访问本机连接目录，请检查用户数据目录权限。") from None

    def _prepare(self):
        if self._linux_default:
            return self._linux_directory(False)
        if not self._windows_default:
            return
        try:
            if _local_file(self.path):
                return
            local = os.getenv("LOCALAPPDATA")
            if local and Path(local) == _known_local_appdata():
                old = Path(local) / "RoboPilot" / self.path.name
                if _local_file(old):
                    _import_profiles(old, self.path)
        except (OSError, sqlite3.Error, TypeError, ValueError):
            raise ChatError("无法载入连接清单，原文件已保留。请检查目录权限和旧版数据库。") from None

    @contextmanager
    def _db(self):
        if self.path is None:
            raise ChatError("无法定位 Windows 用户目录，未保存连接。请检查 LOCALAPPDATA。")
        if self._linux_default:
            self._linux_directory(True)
        else:
            self._prepare()
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("CREATE TABLE IF NOT EXISTS connections("
                           "id TEXT PRIMARY KEY, name TEXT NOT NULL, provider TEXT NOT NULL, "
                           "model TEXT NOT NULL, base_url TEXT, catalog TEXT DEFAULT '[]', "
                           "verified INTEGER DEFAULT 0)")
                columns = {r[1] for r in db.execute("PRAGMA table_info(connections)")}
                for col, kind in (("catalog", "TEXT DEFAULT '[]'"), ("verified", "INTEGER DEFAULT 0"),
                                  ("catalog_checked", "INTEGER DEFAULT 0"), ("last_used", "INTEGER DEFAULT 0"),
                                  ("favorites", "TEXT DEFAULT '[]'"), ("successful", "TEXT DEFAULT '[]'")):
                    if col not in columns:
                        db.execute(f"ALTER TABLE connections ADD COLUMN {col} {kind}")
                yield db
        except (OSError, sqlite3.Error):
            raise ChatError("本机连接目录无法访问，请检查当前用户权限。") from None

    def profiles(self):
        self._prepare()
        if not self.path or not self.path.is_file():
            return []
        with self._db() as db:
            items = [dict(row) for row in db.execute(
                "SELECT rowid AS position,id,name,provider,model,base_url,catalog,verified,catalog_checked,favorites,successful,last_used "
                "FROM connections ORDER BY last_used DESC,rowid DESC")]
        _connection_names(sorted(items, key=lambda item: item["position"]))
        for index, item in enumerate(items):
            del item["position"]
            item["recent"] = bool(item.pop("last_used")) and index == 0
            _target(item)
            providers.validate_model(item["model"])
            _models(item)
        return items

    def _get(self, identifier):
        for item in self.profiles():
            if item["id"] == identifier:
                return item
        raise ChatError("此连接已被移除，请重新选择。")

    def delete(self, identifier):
        entry = self._get(identifier)
        with self._db() as db:
            db.execute("DELETE FROM connections WHERE id=?", (identifier,))
            providers._vault(_target(entry), "delete")

    def _save(self, client, name):
        profile = {"id": uuid4().hex, "name": name, "provider": client.provider,
                   "model": client.model, "base_url": client.base_url,
                   "catalog": json.dumps(client.listed), "verified": int(client.verified),
                   "catalog_checked": client.catalog_checked, "last_used": time.time_ns()}
        target = _target(profile)
        written = False
        try:
            with self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                rows = [dict(row) for row in db.execute("SELECT name FROM connections ORDER BY rowid")]
                profile["name"] = _unique_name(name, _connection_names(rows))
                db.execute("INSERT INTO connections(id,name,provider,model,base_url,catalog,verified,catalog_checked,last_used) "
                           "VALUES (:id,:name,:provider,:model,:base_url,:catalog,:verified,:catalog_checked,:last_used)",
                           profile)
                providers._vault(target, "set", client.key)
                written = True
                if providers._vault(target) != client.key:
                    raise ChatError("本机凭据写入后未能读回，连接未保存。请检查系统凭据存储后重试。")
        except ChatError:
            if written:
                providers._vault(target, "delete")
            raise
        client.profile_id = profile["id"]
        client.connection_name = profile["name"]

    def _bound_entry(self, client):
        entry = self._get(client.profile_id)
        if (entry["provider"], entry["base_url"]) != (client.provider, client.base_url):
            raise ChatError("服务地址已更改，请重新添加 API。")
        return entry

    def _update(self, client, name, *, replaced=False):
        self._bound_entry(client)
        with self._db() as db:
            db.execute("UPDATE connections SET name=?,model=?,last_used=? WHERE id=?",
                       (name, client.model, time.time_ns(), client.profile_id))
            if replaced:
                db.execute("UPDATE connections SET favorites='[]',successful='[]' WHERE id=?", (client.profile_id,))
            if client.verified or replaced:
                self._write_catalog(db, client)

    @staticmethod
    def _write_catalog(db, client):
        db.execute("UPDATE connections SET catalog=?,verified=?,catalog_checked=? WHERE id=?",
                   (json.dumps(client.listed), int(client.verified), client.catalog_checked, client.profile_id))

    def remember(self, client, *, success=False):
        model = providers.validate_model(client.model)
        if not safe_text(model, client.key):
            raise ChatError("型号不适合保存。")
        persistent = client.profile_id and getattr(client, "persist_choice", True)
        if persistent:
            self._bound_entry(client)
        previous = getattr(client, "successful", [])
        if success and model not in previous:
            client.successful = [*previous, model]
        if not persistent:
            return
        with self._db() as db:
            db.execute("UPDATE connections SET model=?,last_used=? WHERE id=?",
                       (model, time.time_ns(), client.profile_id))
            if success:
                row = db.execute("SELECT successful FROM connections WHERE id=?", (client.profile_id,)).fetchone()
                if row:
                    client.successful = list(dict.fromkeys([*_decode(row[0]), model]))
                    db.execute("UPDATE connections SET successful=? WHERE id=?",
                               (json.dumps(client.successful), client.profile_id))

    def toggle_favorite(self, identifier, model):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM connections WHERE id=?", (identifier,)).fetchone()
            if not row or model not in candidate_models(_models(dict(row))):
                raise ChatError("模型清单已变更，请重新打开模型列表。")
            favorites = _decode(row["favorites"])
            if model in favorites:
                favorites.remove(model)
            else:
                favorites.append(model)
            db.execute("UPDATE connections SET favorites=? WHERE id=?", (json.dumps(favorites), identifier))
            return model in favorites

    def refresh(self, client):
        persistent = client.profile_id and getattr(client, "persist_choice", True)
        if persistent:
            client.favorites = self._bound_entry(client)["favorites"]
        count = _load_catalog(client)
        if persistent:
            with self._db() as db:
                self._write_catalog(db, client)
        return count

    def pick(self, identifier, model):
        selected = self._get(identifier)
        if model not in candidate_models(selected):
            raise ChatError("模型列表已改变，请重新选择。")
        return self.connect(dict(selected, model=model, save=True), prompt=False)

    @staticmethod
    def _connection_form(form):
        key = form.pop("api_key", "")
        provider, url = form.get("provider"), form.get("base_url")
        detected = providers.detect_provider(key)
        if provider == "auto":
            provider = detected
        if provider not in (*providers.PROVIDERS, "custom"):
            raise ChatError("无法唯一识别服务商，请选择后再添加。")
        if provider == "custom":
            url = providers.validate_base_url(url)
        elif url or (detected and detected != provider):
            raise ChatError("密钥类型和所选服务不符，请核对服务商。")
        save = sys.platform == "win32" or (sys.platform == "linux" and form.get("save") is True)
        choice = dict(provider=provider, base_url=url, model=form.get("model"),
                      name=form.get("name", ""), save=save)
        return choice, key

    def test_api(self, form):
        choice, key = self._connection_form(form)
        provider = choice["provider"]
        model = choice["model"] or (providers.PROVIDERS[provider][2] if provider != "custom" else "pending")
        client = providers.Client(provider, model, "测试连接", key, choice["base_url"])
        try:
            models = discover(client)
        except ChatError as error:
            if error.status in (404, 405):
                raise ChatError("此地址未提供模型目录，请核对地址或指定型号。尚未验证聊天权限。") from None
            raise
        if not models:
            raise ChatError("没有返回可用的模型 ID。")
        if choice["model"] and model not in models:
            return "目录可访问，但未列出指定型号。尚未验证聊天权限。"
        return f"目录连接成功 · 列出 {len(models)} 个模型。未发送聊天请求。"

    def add_api(self, form):
        choice, key = self._connection_form(form)
        return self.connect(choice, api_key=key, prompt=False)

    def connect(self, choice, *, api_key=None, prompt=True):
        provider, url = choice["provider"], choice.get("base_url")
        model, name = choice.get("model"), (choice.get("name") or "").strip()
        if name:
            _name(name)
        identifier = choice.get("id")
        selected = self._get(identifier) if identifier else None
        save = bool(choice.get("save"))
        needs_model = provider == "custom" and not model and not selected
        missing = False
        if selected:
            if (provider != selected["provider"] or url != selected["base_url"]):
                raise ChatError("目标服务已改变，请新建连接并使用该服务自己的密钥。")
            model = providers.validate_model(model or selected["model"])
            key = providers._vault(_target(selected))
            if not key:
                if not prompt:
                    raise ChatError("本机缺少此连接的凭据。请在管理 API 中移除该连接后重新添加。")
                missing = True
                label = url if url else providers.PROVIDERS[provider][0]
                key = providers.read_api_key("本机缺少该凭据，请重新添加 · " + label)
                origin = "本次隐藏输入"
            else:
                origin = "已添加的本机连接"
            client = providers.Client(provider, model, origin, key, url)
            client.profile_id = selected["id"]
            client.connection_name = selected["name"]
        elif api_key is not None:
            default = providers.PROVIDERS[provider][2] if provider in providers.PROVIDERS else "pending"
            client = providers.Client(provider, model or default, "添加 API", api_key, url)
        elif provider in providers.PROVIDERS and any(p["provider"] == provider for p in self.profiles()):
            label, _, default = providers.PROVIDERS[provider]
            client = providers.Client(provider, model or default, "本次隐藏输入",
                                      providers.read_api_key("新增 " + label))
        else:
            client = providers.resolve(provider, "pending" if needs_model else model, base_url=url)
        client.persist_choice = save
        existing = selected and not missing
        if existing:
            client.models = list(dict.fromkeys([*selected["models"], model]))
            client.verified = selected["verified"]
            client.listed = selected["listed"]
            client.successful = selected["successful"]
            client.favorites = selected["favorites"]
            if selected["verified"]:
                client.catalog_checked = selected["catalog_checked"]
        elapsed = int(time.time()) - client.catalog_checked
        if not client.verified or not 0 <= elapsed < REFRESH_SECONDS:
            try:
                _load_catalog(client)
            except ChatError as error:
                if error.status == 401 and not existing:
                    raise ChatError("此 API 未通过认证，请检查服务地址和密钥。未保存新凭据。") from None
                if needs_model:
                    raise ChatError("服务没有返回可读清单，请在自定义接口中手填模型 ID 再添加。") from None
                if error.status == 401:
                    client.catalog_notice = "模型清单认证失败，缓存已保留。请核对 API 凭据。"
                elif client.verified:
                    client.catalog_notice = "模型清单刷新失败，已沿用缓存。输入 /refresh-models 重试。"
                else:
                    client.catalog_notice = "清单读取失败，候选型号未验证。输入 /refresh-models 重试。"
            else:
                if needs_model:
                    client.select_model(client.listed[0])
                    client.models = client.listed.copy()
                elif api_key is not None and not model and client.model not in client.listed:
                    supported = providers.MODEL_OPTIONS.get(provider, ())
                    client.select_model(next((m for m in supported if m in client.listed), client.listed[0]))
                    client.models = client.listed.copy()
        if client.verified and client.model not in client.listed and not client.catalog_notice:
            client.catalog_notice = "所选型号未在接口清单中列出。点击当前模型名切换。"
        if not save:
            return client
        name = name or client.connection_name[:64]
        _name(name, client.key)
        client.connection_name = name
        if selected:
            if missing:
                providers._vault(_target(selected), "set", client.key)
                if providers._vault(_target(selected)) != client.key:
                    raise ChatError("本机凭据未能保存，请重试。")
            self._update(client, name, replaced=missing)
        else:
            self._save(client, name)
        return client
