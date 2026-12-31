"""书桌日常记忆。本机查阅和维护独立于模型审批。"""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field, StrictBool, model_validator

from app.api import Input, Name

from .manager import worker

__all__ = ["router", "worker"]
router = APIRouter(prefix="/api/v1/daily-memory")


class Configure(Input):
    enabled: StrictBool
    revision: int = Field(strict=True, ge=0)
    model_revision: int | None = Field(None, strict=True, ge=0)
    max_calls: int | None = Field(None, strict=True, ge=1, le=24)
    reserve_last: StrictBool = False
    confirm: StrictBool = False

    @model_validator(mode="after")
    def authorize(self):
        if self.reserve_last and (not self.enabled or (self.max_calls or 0) <= 1):
            raise ValueError("每日上限大于一次时才能预留最后一次。")
        if self.enabled and (not self.confirm or self.model_revision is None or not self.max_calls):
            raise ValueError("请先核对本次整理范围、模型和每日次数。")
        return self


class RunOnce(Input):
    request_id: UUID
    revision: int = Field(strict=True, ge=0)
    model_revision: int = Field(strict=True, ge=0)
    version: int = Field(strict=True, ge=0)
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    extra: StrictBool
    confirm: StrictBool

    @model_validator(mode="after")
    def authorize(self):
        if not self.confirm:
            raise ValueError("请确认本次整理。")
        return self


class Edit(Input):
    type: Literal["source", "note", "insight"]
    id: Name
    revision: int = Field(strict=True, ge=1)
    action: Literal["correct", "delete"]
    text: str | None = Field(None, min_length=1, max_length=3000, repr=False)
    confirm: StrictBool

    @model_validator(mode="after")
    def verify(self):
        if (
            not self.confirm
            or (self.action == "correct") != bool(self.text)
            or self.type != "source"
            and self.text
        ):
            raise ValueError("请核对要修改的本人原话或要删除的记录。")
        return self


@router.get("")
async def status(request: Request):
    return await request.app.state.daily_memory.status()


@router.post("")
async def configure(item: Configure, request: Request):
    manager = request.app.state.daily_memory
    await manager.configure(item)
    return await manager.status()


@router.post("/change")
async def change(item: Edit, request: Request):
    manager = request.app.state.daily_memory
    await manager.change(item)
    return await manager.status()


@router.post("/run")
async def run_once(item: RunOnce, request: Request):
    manager = request.app.state.daily_memory
    mode = await manager.step(manual=item)
    state = await manager.status()
    if mode:
        action = "已整理一批原话" if mode == "organize" else "已完成一次深度归纳"
        feedback = action + ("，本次额外调用 1 次。" if item.extra else "，使用今日额度 1 次。")
    elif state["enabled"]:
        feedback = "没有需要整理的新增内容，未调用模型。"
    else:
        feedback = state["message"] or "已停止整理，请先核对调用情况。"
    return dict(state, feedback=feedback)
