"""模型调用边界。只根据已选配置和业务任务给出预算，不读取凭据或探测平台。"""

from dataclasses import dataclass

from app.agent.output_budget import policy

from .catalog import Profile

# 仅按已知的确切型号选择档位。协议扩展参数仍由 Chat 按官方地址另行核实。
_REASONING = {"glm-5.4", "kimi-k3.1-pro"}


@dataclass(frozen=True, slots=True)
class Limits:
    max_tokens: int
    read_seconds: int
    total_seconds: int


def limits(profile: Profile | dict, task: str | None, *, baseline: int = 4096) -> Limits:
    """新请求的可选上限。已有长期授权和多步任务仍须按各自已签发的上限执行。"""
    model = profile.model if isinstance(profile, Profile) else profile["model"]
    reasoning = model.casefold() in _REASONING
    if task is None:
        # 未分档的旧入口（表头、网页、投递补记等）保持原预算和等待。
        return Limits(baseline, 35, 45)
    need = policy(task)
    if need.tier == "short":
        tokens = min(need.tokens, baseline)
        return Limits(tokens, 60, 75) if reasoning else Limits(tokens, 35, 45)

    # 不根据类似的商品名推断其他端点的输出能力。书桌提额须单独核准。
    tokens = need.tokens if reasoning else min(baseline, need.tokens)
    if need.wait == "long":
        return Limits(tokens, 120, 150) if reasoning else Limits(tokens, 75, 95)
    return Limits(tokens, 90, 115) if reasoning else Limits(tokens, 60, 80)
