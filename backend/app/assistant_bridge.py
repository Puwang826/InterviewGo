"""应用侧调用主助手的边界。只检查本轮选择，不执行工具或写入业务记录。"""

from pydantic import TypeAdapter

from app.agent_contract import Clarify, Decide, Decision, Infer, Ports, Select, Turn

_decision = TypeAdapter(Decision)


class ContractError(ValueError):
    """调用方应停下并核对，不得转入其他任务或重试。"""


async def consult(turn: Turn, *, decide: Decide, infer: Infer | None = None) -> Decision:
    """infer 由应用在确认发送范围及预占请求后提供。每次调用最多消费一次。"""
    turn = Turn.model_validate(turn)
    allowed = {c.ref for c in turn.candidates}
    request_id = turn.request_id
    closed = used = completed = violation = False

    async def once(instruction: str):
        nonlocal used, completed, violation
        if (
            closed
            or used
            or infer is None
            or not isinstance(instruction, str)
            or not instruction.strip()
        ):
            violation = True
            raise ContractError("本轮模型调用已结束、已使用或缺少有效指令。")
        used = True
        result = await infer(instruction)
        completed = True
        return result

    try:
        reply = await decide(turn, Ports(once if infer is not None else None))
    finally:
        closed = True
    if violation or (used and not completed):
        raise ContractError("本轮模型调用异常，请先核对结果与用量。")

    result = _decision.validate_python(reply)
    if result.request_id != request_id:
        raise ContractError("助手结果与当前请求不匹配。")
    refs = ()
    if isinstance(result, Select):
        refs = (result.ref,)
    elif isinstance(result, Clarify):
        refs = result.refs
    if not allowed.issuperset(refs) or len(set(refs)) != len(refs):
        raise ContractError("助手返回了重复或未经提供的候选。")
    return result
