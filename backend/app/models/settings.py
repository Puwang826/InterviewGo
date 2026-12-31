"""多套本机配置，由用户指定唯一的活动模型。SQLite 只存非密配置及随机凭据引用。"""

import asyncio
import sys
from dataclasses import asdict, dataclass, replace
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import Boolean, Column, Integer, MetaData, String, Table, inspect, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from .catalog import PRESETS, Connection, Profile, SettingsConflict, SettingsError, SettingsInput

_settings = Table(
    "model_settings",
    MetaData(),
    Column("slot", Integer, primary_key=True),
    Column("name", String, nullable=False, server_default=""),
    Column("provider", String, nullable=False),
    Column("base_url", String, nullable=False),
    Column("model", String, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("persistent", Boolean, nullable=False),
    Column("reference", String),
)


def system_vault():
    """只选择能识别的操作系统后端，不退回明文文件。"""
    try:
        if sys.platform == "win32":
            from keyring.backends.Windows import WinVaultKeyring

            backend = WinVaultKeyring()
            backend.persist = "local machine"
        elif sys.platform == "darwin":
            from keyring.backends.macOS import Keyring

            backend = Keyring()
        else:
            from keyring.backends.SecretService import Keyring

            backend = Keyring()
        if backend.priority > 0:
            return backend
    except Exception:
        return None
    return None


_choice = Table(
    "model_selection",
    _settings.metadata,
    Column("id", Integer, primary_key=True),
    Column("active", Integer, nullable=False),
    Column("revision", Integer, nullable=False),
)

_permissions = Table(
    "agent_permissions",
    _settings.metadata,
    Column("id", Integer, primary_key=True),
    Column("mode", String, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("model_revision", Integer, nullable=False),
    Column("legacy_corrections", Boolean, nullable=False),
)


@dataclass(frozen=True)
class Entry:
    name: str
    connection: Connection
    reference: str | None


class Settings:
    def __init__(self, engine: AsyncEngine, vault):
        self.engine = engine
        self.vault = vault
        self._lock = asyncio.Lock()
        self._entries: dict[int, Entry] = {}
        self._selected: int | None = None
        self._revision = 0
        self._mode = "custom"
        self.permission_revision = 0
        self.legacy_corrections = True
        self._bound_revision = 0
        self._connection: Connection | None = None
        self._connection_revision = -1
        self.changing_permissions = False

    async def initialize(self):
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            await conn.run_sync(_settings.metadata.create_all)
            # 原 D1 表只有 slot=1。保留原行、修订号和凭据引用。
            columns = await conn.run_sync(lambda c: inspect(c).get_columns(_settings.name))
            if not any(col["name"] == "name" for col in columns):
                await conn.exec_driver_sql(
                    "ALTER TABLE model_settings ADD COLUMN name TEXT NOT NULL DEFAULT ''"
                )
            rows = (
                (await conn.execute(select(_settings).order_by(_settings.c.slot))).mappings().all()
            )
            choice = (await conn.execute(select(_choice))).mappings().one_or_none()
            policy = (await conn.execute(select(_permissions))).mappings().one_or_none()
            if policy:
                self._mode = policy["mode"]
                self.permission_revision = policy["revision"]
                self.legacy_corrections = policy["legacy_corrections"]
                self._bound_revision = policy["model_revision"]
            if rows and not choice:
                self._selected = rows[0]["slot"]
                self._revision = rows[0]["revision"]
                await conn.execute(
                    _choice.insert().values(id=1, active=self._selected, revision=self._revision)
                )
            elif choice:
                self._selected, self._revision = choice["active"], choice["revision"]
        for row in rows:
            profile = Profile(**{k: row[k] for k in Profile.model_fields})
            reference = row["reference"]
            key = None
            if reference and self.vault:
                try:
                    secret = await asyncio.to_thread(
                        self.vault.get_password, reference, profile.base_url
                    )
                    key = SecretStr(secret) if secret else None
                except Exception:
                    # 锁定的凭据不影响其余配置和本机资料访问。
                    key = None
            self._entries[row["slot"]] = Entry(
                row["name"] or profile.model, Connection(profile, key), reference
            )

    @property
    def configured(self) -> bool:
        return self._selected in self._entries

    @property
    def agent_mode(self) -> str:
        # 只读工具和后台授权绑定特定模型。限制性档位则跨模型一直生效。
        if self._mode == "auto" and self._bound_revision != self._revision:
            return "custom"
        return self._mode

    @property
    def workspace_ready(self) -> bool:
        return self.configured or self.agent_mode == "local"

    async def write_permissions(self, conn, mode: str, model_revision: int):
        values = dict(
            mode=mode, revision=self.permission_revision + 1, model_revision=model_revision,
            legacy_corrections=mode == "custom" and self.legacy_corrections,
        )
        await conn.execute(
            insert(_permissions)
            .values(id=1, **values)
            .on_conflict_do_update(index_elements=[_permissions.c.id], set_=values)
        )

    def permissions_committed(self, mode: str, model_revision: int):
        self._mode = mode
        self.legacy_corrections = mode == "custom" and self.legacy_corrections
        self._revision = self._bound_revision = model_revision
        self.permission_revision += 1

    def view(self):
        # 所有页面携带全局修订号，切换后即使之前打开的标签仍停在旧模型也不会错发。
        profiles = [
            entry.connection.profile.model_dump()
            | {
                "id": slot,
                "name": entry.name,
                "revision": self._revision,
                "has_key": bool(entry.connection.key),
            }
            for slot, entry in self._entries.items()
        ]
        return {
            "agent_mode": self.agent_mode,
            "permission_revision": self.permission_revision,
            "model_revision": self._revision,
            "profile": next((p for p in profiles if p["id"] == self._selected), None),
            "profiles": profiles,
            "presets": [asdict(p) for p in PRESETS],
            "can_store_key": self.vault is not None,
        }

    def _check_revision(self, revision):
        if revision != self._revision:
            raise SettingsConflict("模型设置已变化，请刷新并核对接收地址。")

    def _entry(self, slot: int) -> Entry:
        if slot not in self._entries:
            raise SettingsConflict("配置已移除，请刷新后核对。")
        return self._entries[slot]

    def _check_send(self, revision: int, profile: Profile):
        if self.changing_permissions:
            raise SettingsConflict("助手权限正在调整，请稍后重新核对。")
        self._check_revision(revision)
        if self.agent_mode == "local" and not profile.local:
            raise SettingsError("已禁止上传到云。请使用本机模型，或在助手权限中调整。")

    def require_profile(self) -> dict:
        profile = self.view()["profile"]
        if profile is None:
            raise SettingsError("请先配置本机模型，或继续手动操作。")
        self._check_send(self._revision, self._entry(self._selected).connection.profile)
        return profile

    def _guarded(self, connection: Connection) -> Connection:
        revision = self._revision
        self._check_send(revision, connection.profile)
        return replace(
            connection, check_access=lambda: self._check_send(revision, connection.profile)
        )

    def check_model(self):
        if not self.configured:
            raise SettingsError("请先完成模型配置。")
        connection = self._entry(self._selected).connection
        if not connection.profile.local and not connection.key:
            raise SettingsError("请在模型设置中补充 API Key，或直接手动记录。")

    def active(self, revision: int) -> Connection:
        self._check_revision(revision)
        self.check_model()
        if self._connection_revision != revision:
            self._connection = self._guarded(self._entry(self._selected).connection)
            self._connection_revision = revision
        assert self._connection is not None
        self._check_send(revision, self._connection.profile)
        return self._connection

    def _target(self, form: SettingsInput):
        # D1 旧请求未包含 profile_id，沿用当前配置。显式 null 始终新建。
        return form.profile_id if "profile_id" in form.model_fields_set else self._selected

    def preview(self, form: SettingsInput) -> Connection:
        return self._guarded(self._build(form))

    def _build(self, form: SettingsInput) -> Connection:
        self._check_revision(form.revision)
        slot = self._target(form)
        prior = self._entry(slot).connection if slot is not None else None
        profile = Profile(**form.model_dump(include=set(Profile.model_fields)))
        if profile.provider != "custom" and not profile.official():
            raise SettingsError(
                "该地址与平台不匹配。如需使用其他地址，请选择自定义并重新填写密钥。"
            )
        key = form.api_key
        if (
            not key
            and prior
            and profile.base_url == prior.profile.base_url
            and profile.provider == prior.profile.provider
        ):
            key = prior.key
        if not key and not profile.local:
            raise SettingsError("请输入该平台的 API Key。新配置和更换地址时需重新填写密钥。")
        if key and any(
            key.get_secret_value() in value
            for value in (profile.base_url, profile.model, form.name)
        ):
            raise SettingsError("请将密钥单独填入 API Key 栏。")
        return Connection(profile, key)

    async def _drop_key(self, entry: Entry):
        if not entry.reference:
            return
        if not self.vault:
            raise SettingsError("凭据库不可用，请先解锁系统凭据库。")
        try:
            await asyncio.to_thread(
                self.vault.delete_password, entry.reference, entry.connection.profile.base_url
            )
        except Exception:
            raise SettingsError("未能移除系统凭据，请先检查凭据库。") from None

    async def _select(self, conn, slot: int):
        values = {"active": slot, "revision": self._revision + 1}
        await conn.execute(
            insert(_choice)
            .values(id=1, **values)
            .on_conflict_do_update(index_elements=[_choice.c.id], set_=values)
        )

    async def activate(self, slot: int, revision: int):
        async with self._lock:
            self._check_revision(revision)
            self._entry(slot)
            if slot != self._selected:
                async with self.engine.begin() as conn:
                    await self._select(conn, slot)
                self._selected = slot
                self._revision += 1
            return self.view()

    async def remove(self, slot: int, revision: int):
        async with self._lock:
            self._check_revision(revision)
            if slot == self._selected:
                raise SettingsConflict("请先切换到另一套配置，再删除原配置。")
            entry = self._entry(slot)
            async with self.engine.begin() as conn:
                await conn.execute(_settings.delete().where(_settings.c.slot == slot))
                await self._select(conn, self._selected)
                await self._drop_key(entry)
            del self._entries[slot]
            self._revision += 1
            return self.view()

    async def forget(self, revision: int, slot: int | None = None):
        async with self._lock:
            self._check_revision(revision)
            slot = self._selected if slot is None else slot
            entry = self._entry(slot)
            profile = entry.connection.profile.model_copy(
                update={"persistent": False, "revision": self._revision + 1}
            )
            async with self.engine.begin() as conn:
                await conn.execute(
                    update(_settings)
                    .where(_settings.c.slot == slot)
                    .values(persistent=False, reference=None, revision=profile.revision)
                )
                await self._select(conn, self._selected)
                await self._drop_key(entry)
            self._entries[slot] = Entry(entry.name, Connection(profile, None), None)
            self._revision += 1
            return self.view()

    async def save(self, form: SettingsInput):
        async with self._lock:
            connection = self._build(form)
            profile, key = connection.profile, connection.key
            profile.revision = self._revision + 1
            profile.persistent = bool(key and profile.persistent)
            slot = self._target(form)
            old = self._entries.get(slot)
            slot = slot or profile.revision
            name = form.name or profile.model
            if any(
                e.name.casefold() == name.casefold() for n, e in self._entries.items() if n != slot
            ):
                raise SettingsError("这个配置名称已使用，请换一个名字。")
            keep = bool(old and old.reference and profile.persistent and form.api_key is None)
            reference = old.reference if keep else None
            if profile.persistent and not keep:
                if self.vault is None:
                    raise SettingsError("系统凭据库不可用，请选择仅本次使用。")
                reference = "InterviewGo/" + uuid4().hex
                try:
                    await asyncio.to_thread(
                        self.vault.set_password, reference, profile.base_url, key.get_secret_value()
                    )
                except Exception:
                    raise SettingsError("凭据库无法保存密钥，请选择仅本次使用。") from None
            values = profile.model_dump() | {"reference": reference, "name": name}
            entry = Entry(name, connection, reference)
            selected = self._selected or slot
            try:
                async with self.engine.begin() as conn:
                    await conn.execute(
                        insert(_settings)
                        .values(slot=slot, **values)
                        .on_conflict_do_update(index_elements=[_settings.c.slot], set_=values)
                    )
                    await self._select(conn, selected)
                    if old and not keep:
                        await self._drop_key(old)
            except Exception:
                if not keep:
                    await self._drop_key(entry)
                raise
            self._entries[slot] = entry
            self._selected = selected
            self._revision += 1
            return self.view()
