import asyncio
import logging
import os
import sys
import webbrowser
from contextlib import suppress

import uvicorn

from app.main import create_app


async def _show_pet(server, app):
    # 只在服务成功绑定后启动，避免端口冲突或数据库未打开时出现孤立窗口。
    while not server.started and not server.should_exit:
        await asyncio.sleep(0.1)
    if server.should_exit:
        return
    pet = None
    try:
        from app.desktop_pet import DesktopPet

        pet = DesktopPet(
            app.state,
            lambda target: webbrowser.open("http://127.0.0.1:8000/" + target),
        )
        while not server.should_exit:
            pet.update()
            await asyncio.sleep(0.03)
    except Exception:
        logging.getLogger("uvicorn.error").warning("无法显示桌宠，仍可在本机工作台手动处理。")
    finally:
        if pet is not None:
            with suppress(Exception):
                pet.close()


async def main():
    app = create_app()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8000, ws_max_size=96 * 1024))
    if sys.platform != "win32" or os.environ.get("INTERVIEWGO_NO_PET") == "1":
        await server.serve()
        return
    pet = asyncio.create_task(_show_pet(server, app))
    try:
        await server.serve()
    finally:
        pet.cancel()
        await asyncio.gather(pet, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
