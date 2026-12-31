"""用户明确选择的助手范围。档位、模型修订、长期工具和后台队列一起提交。"""

from contextlib import asynccontextmanager

from app.models.catalog import SettingsConflict, SettingsError


async def set_mode(state, choice):
    from app.desk_autonomy import apply_mode

    service = state.services
    settings = service.settings
    if not choice.confirm:
        raise SettingsError("请先确认这次助手权限调整。")
    async with settings._lock:
        settings._check_revision(choice.model_revision)
        if settings.permission_revision != choice.revision:
            raise SettingsConflict("助手权限已变化，请刷新后核对。")
        if choice.mode != "local":
            settings.check_model()

        # 旧预览、按题授权、桌宠复用都绑定全局模型修订，切档后不能沿用。
        profile = settings.view()["profile"]
        revision = choice.model_revision + int(profile is not None)
        if profile:
            profile["revision"] = revision
        settings.changing_permissions = True
        try:
            async with service.store.transaction(write=True) as conn:
                if profile:
                    await settings._select(conn, profile["id"])
                await settings.write_permissions(conn, choice.mode, revision)
                await apply_mode(service, conn, enabled=choice.mode == "auto", profile=profile)
                await state.daily_memory.apply_mode(conn, choice.mode, revision)
            settings.permissions_committed(choice.mode, revision)
        finally:
            settings.changing_permissions = False
        state.automatic_learning.revoke_all()
        state.daily_memory.mode_committed(choice.mode)
        state.semantic_grants.clear()
        return settings.view()


@asynccontextmanager
async def customize(service, *, enabled: bool):
    """显式细调与档位共用写锁，不能用旧页面绕过禁云。"""
    settings = service.settings
    async with settings._lock:
        mode = settings.agent_mode
        if enabled and mode == "local":
            raise SettingsError("当前禁止上传到云，请先调整助手权限。")
        revision = settings.view()["model_revision"]
        async with service.store.transaction(write=True) as conn:
            yield conn
            if mode != "local":
                await settings.write_permissions(conn, "custom", revision)
        if mode != "local":
            settings.permissions_committed("custom", revision)
