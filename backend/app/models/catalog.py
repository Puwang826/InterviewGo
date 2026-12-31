"""静态目录。打开向导不联网、不探测模型，也不自动更新用户的选择。"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

Provider = Literal["deepseek", "zhipu", "qwen", "kimi", "custom", "aliyun"]
LOCAL = {"localhost", "127.0.0.1", "::1"}


@dataclass(frozen=True)
class Preset:
    id: Provider
    name: str
    base_url: str
    model: str
    key_url: str
    hint: str
    # 只有在 InterviewGo 的对应模型和场景上有实测结论后才填写。
    review: str | None = None


PRESETS = (
    Preset(
        "deepseek",
        "DeepSeek",
        "https://api.deepseek.com",
        "deepseek-flash",
        "https://platform.deepseek.com/api_keys",
        "在 API keys 页面选择「创建 API key」，名称可以填 InterviewGo。",
    ),
    Preset(
        "zhipu",
        "智谱开放平台",
        "https://open.bigmodel.cn/api/paas/v4",
        "glm-4.7-flash",
        "https://docs.bigmodel.cn/cn/guide/start/quick-start",
        "请使用「模型标准 API」的密钥。编程套餐的密钥和地址可能不同。",
    ),
    Preset(
        "qwen",
        "千问 AI 平台",
        "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1",
        "qwen-flash",
        "https://platform.qianwenai.com/docs/api-reference/preparation/api-key",
        "在千问 AI 平台创建北京地域的 API Key。此处无需填写百炼业务空间 ID。",
    ),
    Preset(
        "kimi",
        "Kimi",
        "https://api.moonshot.cn/v1",
        "kimi-k3.2-flash",
        "https://platform.kimi.com/console/api-keys",
        "在 Kimi 开放平台创建适用于中国内地接口的 API Key。",
    ),
)


class SettingsError(ValueError):
    pass


class SettingsConflict(SettingsError):
    pass


def normalize_url(value: str) -> str:
    value = value.strip().rstrip("/")
    if value.endswith("/chat/completions"):
        value = value.removesuffix("/chat/completions").rstrip("/")
    if "{WorkspaceId}" in value:
        raise SettingsError("请先填入实际的业务空间 ID。")
    if not re.fullmatch(r"https?://[A-Za-z0-9.:\[\]-]+(?:/[\w.~/-]*)?", value, re.ASCII):
        raise SettingsError("请填写接口基础地址，地址中不能包含密钥、参数或空格。")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise SettingsError("请检查地址和端口。") from None
    host = parsed.hostname
    if not host or port == 0 or parsed.netloc.endswith(":"):
        raise SettingsError("请检查地址和端口。")
    if host not in LOCAL and parsed.scheme != "https":
        raise SettingsError("远程平台必须使用 HTTPS。本机服务可以使用 http://127.0.0.1。")
    if any(part in {".", ".."} for part in parsed.path.split("/")) or "//" in parsed.path:
        raise SettingsError("接口地址中包含无效路径。")
    return parsed._replace(netloc=parsed.netloc.lower()).geturl()


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    provider: Provider
    base_url: str = Field(min_length=1, max_length=512)
    model: str = Field(min_length=1, max_length=160, pattern=r"^[a-zA-Z0-9_./:@+-]+$")
    revision: int = Field(ge=0, strict=True)
    persistent: bool = Field(default=False, strict=True)

    @field_validator("base_url")
    @classmethod
    def address(cls, value: str) -> str:
        return normalize_url(value)

    @field_validator("base_url", "model")
    @classmethod
    def prevent_key_paste(cls, value: str) -> str:
        if re.search(r"\bsk-[a-z0-9_-]{12,}", value, re.IGNORECASE):
            raise SettingsError("请将密钥单独填入 API Key 栏。")
        return value

    @property
    def local(self) -> bool:
        return urlsplit(self.base_url).hostname in LOCAL

    def official(self) -> bool:
        # 旧百炼配置保留原服务与凭据边界，不能与千问 AI 平台互换。
        if self.provider == "aliyun":
            return bool(
                re.fullmatch(
                    r"https://(?:[a-z0-9-]+\.[a-z0-9-]+\.maas\.aliyuncs\.com"
                    r"|dashscope(?:-intl)?\.aliyuncs\.com)/compatible-mode/v1",
                    self.base_url,
                )
            )
        return any(p.id == self.provider and p.base_url == self.base_url for p in PRESETS)


class SettingsInput(Profile):
    profile_id: int | None = Field(default=None, ge=1, strict=True)
    name: str = Field(default="", max_length=48, pattern=r"^[^\x00-\x1f]*$")
    api_key: SecretStr | None = Field(default=None, repr=False)

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return cls.prevent_key_paste(value)

    @field_validator("api_key")
    @classmethod
    def token(cls, value: SecretStr | None) -> SecretStr | None:
        key = value.get_secret_value().strip() if value else ""
        if not key:
            return None
        if not re.fullmatch(r"[!-~]{1,2048}", key):
            raise ValueError("密钥不能包含空格、换行或非英文字符。")
        return SecretStr(key)


@dataclass(frozen=True)
class Connection:
    profile: Profile
    key: SecretStr | None
    check_access: Callable[[], None] | None = field(default=None, repr=False, compare=False)
