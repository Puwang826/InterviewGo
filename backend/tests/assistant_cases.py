"""两个开发对话共用的合成输入。ref 由测试工作台临时分配，不能作为意图标签。"""

from app.agent_contract import Candidate, Turn

CONTINUE = Turn(
    task_id="task-1",
    request_id="request-1",
    entry="home",
    message="接着昨天那个退款超时的问题聊。",
    candidates=(
        Candidate(ref="c1", action="resume_question", label="智能客服 · 今天 · 项目中负责什么"),
        Candidate(ref="c2", action="lookup_resume", label="星舟科技 · 后端实习生 · 12 月 6 日已投"),
        Candidate(
            ref="c3", action="resume_question", label="智能客服 · 昨天 · 退款请求超时能否重试"
        ),
    ),
    focus="c1",
)

AMBIGUOUS = Turn(
    task_id="task-2",
    request_id="request-2",
    entry="home",
    message=CONTINUE.message,
    candidates=(
        Candidate(ref="c1", action="resume_question", label="支付中心 · 昨天 · 退款超时处理"),
        Candidate(
            ref="c2", action="resume_question", label="智能客服 · 昨天 · 退款请求超时能否重试"
        ),
    ),
)

RESUME = Turn(
    task_id="task-3",
    request_id="request-3",
    entry="jobs",
    message="上次投星舟的后端岗用的是哪版简历？",
    candidates=CONTINUE.candidates,
)

NO_MATCH = Turn(
    task_id="task-4",
    request_id="request-4",
    entry="home",
    message=CONTINUE.message,
    candidates=(CONTINUE.candidates[1],),
)
