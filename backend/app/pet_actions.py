"""一次桌宠任务。只在本机持有候选、已选材料和草稿，浏览器只接到读页请求。"""

import asyncio
import re
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic
from urllib.parse import unquote, urlsplit
from uuid import UUID, uuid4

from app import pipeline
from app.advice import Proposal, Run, generate_pet, preview_pet, reserve_attempt
from app.advice.reading import read_resume
from app.agent import form_sheet, webpage
from app.agent.collaboration import dispatch
from app.desktop import PAGE_SECONDS, READ_SECONDS, DesktopAway, validate_address
from app.job_links import safe_url, split_job_link
from app.models.catalog import SettingsError
from app.workspace import WorkspaceConflict, WorkspaceMissing
from app.workspace.store import JobInputError


def public_link(value: str) -> str | None:
    if not value:
        return None
    if not safe_url(value):
        raise JobInputError("请核对岗位原址，不要包含账号或凭据。")
    validate_address(value)
    for part in re.split(r"[?&#;/]", unquote(value)):
        key, eq, _ = part.partition("=")
        if eq and re.search(
            r"token|session|passw|credential|auth|ticket|secret|signatur|^code$|userid|user_?name|"
            r"real_?name|mobile_?phone|(?:^|[_-])(key|email|phone|mobile|idcard|identity|user|account|sid)(?:[_-]|$)|^name$",
            re.sub(r"([a-z])([A-Z])", r"\1_\2", key),
            re.I,
        ):
            raise JobInputError("原址中可能包含敏感参数，请清理或留空。")
    return value


def compose(field: dict) -> str:
    rules = []
    if field["max"]:
        rules.append(f"最多 {field['max']} 字")
    if field["line"]:
        rules.append("单行")
    question = field["label"] + ("（" + "，".join(rules) + "）" if rules else "")
    if not field["open"] and field.get("loaded", True):
        question += "\n网页现有内容\n" + (field["value"] or "（空）")
    elif not field["open"]:
        question += "\n未读取网页现有内容，仅根据本次材料起草。"
    return question


_MODES = {"save": "listing", "help": "application", "progress": "anchor"}
_LABELS = {
    "title": "页名",
    "heading": "标题",
    "text": "文字",
    "label": "标签",
    "link": "链接文字",
    "input": "单行",
    "textarea": "多行",
    "editor": "编辑区",
}


@dataclass(frozen=True)
class _PageOffer:
    request: UUID
    revision: int
    payload: dict
    digest: str


@dataclass(frozen=True)
class _SheetSelection:
    job_id: str | None
    revision: int | None
    resume_id: str | None
    original: bool


class PetActions:
    def __init__(self, state):
        self.state = state
        self.page = ""
        self.index = 0
        self.host = ""
        self.mode = ""
        self.url = ""
        self.nodes = []
        self.truncated = False
        self._offer: _PageOffer | None = None
        self._sheet: _SheetSelection | None = None
        self._listing: dict | None = None
        self._sheet_text = ""
        self._sheet_items: list[dict] = []
        self._attempted = False
        self._descriptions = []
        self._mapped = []
        self._skipped = False
        self.jobs = []
        self.saved = []
        self.resumes = []
        self.fields = []
        self.skip = False
        self.selected = None
        self._target_revision = 0
        self.choices = []
        self._save = None
        self._pending = None
        self._expires = 0
        self._pair = None
        self.closed = False

    @property
    def service(self):
        return self.state.services

    @property
    def has_description(self):
        return bool(self._descriptions and self._descriptions[self.index])

    @property
    def pending_offer(self) -> bool:
        return bool(
            self._offer and not self._attempted and self.valid() and monotonic() < self._expires
        )

    @property
    def expired(self) -> bool:
        return bool(self.page and monotonic() >= self._expires)

    def _discard_answers(self):
        self._listing = None
        self._sheet_text = ""
        self._sheet_items = []

    def _live_answers(self) -> bool:
        if not self.valid() or monotonic() >= self._expires:
            self._discard_answers()
            return False
        return True

    @property
    def has_listing(self) -> bool:
        return self._live_answers() and self._listing is not None

    @property
    def sheet_items(self) -> list[dict]:
        return self._sheet_items if self._live_answers() else []

    def reset(self):
        self.closed = True
        self._discard_answers()
        self._pending = self._save = self._offer = self._sheet = None
        self.nodes = self.fields = self._mapped = self._descriptions = []

    def valid(self):
        return (
            not self.closed
            and self._pair
            and self._pair == self.state.pairing.token
            and self.state.desktop.connected()
        )

    def guard(self):
        if not self.valid():
            raise JobInputError("连接已变化，请在桌宠重新开始。")

    async def start(self, kind):
        if self.mode or kind not in _MODES:
            raise JobInputError("请重新选择桌宠操作。")
        if not self.service.settings.workspace_ready:
            raise JobInputError("请先在工作台完成首次配置。")
        self._pair = self.state.pairing.token
        self.guard()
        self._expires = monotonic() + PAGE_SECONDS
        self.mode = _MODES[kind]
        response = await self.state.desktop.read(self.mode)
        self.guard()
        self.page, self.host = response["page"], response["host"]
        self.url = public_link(response["url"]) or ""
        self.nodes = response["nodes"]
        self.truncated = response["truncated"]
        self.jobs = [self._manual()]
        if kind in ("help", "progress"):
            self.saved = (await pipeline.list_items(self.service))["items"]
            self.resumes = [
                f for f in await self.service.store.list_files() if f["kind"] == "resume"
            ]
        self.guard()

    def _manual(self):
        return dict(company="", title="", city="", number="", url=self.url)

    async def read(self, kind, index=0):
        self.guard()
        if self.expired:
            raise WorkspaceConflict("网页快照已过期，请重新选择操作。")
        revision = self._target_revision
        response = await self.state.desktop.read(kind, self.page, index)
        self.guard()
        if revision != self._target_revision or self.expired:
            raise WorkspaceConflict("网页已过期或岗位已切换，请重新核对。")
        return response

    async def check(self):
        await self.read("check")

    def _preview_nodes(self, exclude):
        """排除文字但保留空节点，预览行号始终对应网页中的原位置。"""
        self.guard()
        if self.mode not in ("listing", "application") or self._attempted:
            raise WorkspaceConflict("此页已处理，请重新开始。")
        self._offer = self._sheet = self._pending = None
        return [dict(n, text="") if n["id"] in exclude else n for n in self.nodes]

    def _preview_scope(self, payload, selection=None):
        try:
            profile = self.service.settings.require_profile()
        except SettingsError as exc:
            raise JobInputError(str(exc)) from None
        request = uuid4()
        specialist = form_sheet if selection else webpage
        identity = dict(payload=payload, model_revision=profile["revision"])
        if selection:
            identity.update(
                job_id=selection.job_id, revision=selection.revision, resume_id=selection.resume_id
            )
        digest = sha256(webpage.serialize(identity).encode()).hexdigest()
        self._sheet = selection
        self._offer = _PageOffer(request, profile["revision"], payload, digest)
        lines = []
        for node in payload["nodes"]:
            suffix = f" · 限{node['max']}字" if node.get("max") else ""
            text = node["text"].replace("\n", " ↵ ").replace("\r", " ")
            lines.append(f"{node['id']} {_LABELS[node['kind']]}{suffix}　{text}")
        return dict(
            token=request.hex,
            model=profile["model"],
            host=urlsplit(profile["base_url"]).netloc,
            text="\n".join(lines),
            characters=specialist.input_size(payload),
            max_tokens=specialist.MAX_TOKENS,
            count=len(lines),
            truncated=self.truncated,
        )

    def page_preview(self, exclude=frozenset()):
        nodes = self._preview_nodes(exclude)
        return self._preview_scope(webpage.build_payload(self.mode, nodes))

    async def _sheet_resume(self, resume_id, text):
        if resume_id:
            material, path = await self.service.store.get_file(resume_id)
            if material["kind"] != "resume" or material not in self.resumes:
                raise JobInputError("请重新选择本次使用的简历版本。")
            if text is None:
                text = await asyncio.to_thread(read_resume, path, material["name"])
        if not text or not text.strip():
            raise JobInputError("请选择一版简历或粘贴简历文字。")
        return text.strip()

    async def sheet_preview(
        self,
        resume_id,
        *,
        company="",
        title="",
        resume_text=None,
        jd=None,
        exclude=frozenset(),
        style="tailored",
        reuse_questions=False,
    ):
        """在本机合并选定岗位、简历和网页结构。没有独立的表单识别请求。"""
        nodes = self._preview_nodes(exclude)
        if self.mode != "application":
            raise JobInputError("请从填表辅助开始。")
        if self.page_job_conflict(company, title) and reuse_questions is not True:
            raise JobInputError("网页与本次岗位不同，请先核对是否沿用本页题目。")
        selected = self.selected
        job_id = revision = None
        if selected:
            job_id, revision = selected["id"], selected["revision"]
            item = await pipeline.detail(self.service.store, job_id)
            if item["revision"] != revision:
                raise WorkspaceConflict("岗位已变化，请重新选择。")
            company, title = item["company"], item["title"]
            if jd is None:
                jd = item["jd"]
        job = dict(company=company.strip(), title=title.strip())
        if not all(job.values()):
            raise JobInputError("请选择本次填写的岗位或补充公司与岗位。")
        resume = await self._sheet_resume(resume_id, resume_text)
        payload = form_sheet.build_payload(nodes, job, resume, jd or "", style=style)
        await self.check()
        if selected is not self.selected or self._attempted:
            raise WorkspaceConflict("岗位已切换或任务已处理，请重新核对。")
        selection = _SheetSelection(job_id, revision, resume_id, resume_text is None)
        return self._preview_scope(payload, selection) | {
            "job": dict(payload["job"]),
            "resume": payload["resume"],
            "jd": payload["jd"],
            "style": payload["style"],
        }

    def _require_sheet(self, selection):
        self.guard()
        current = self.selected or {}
        if (
            self._sheet is not selection
            or selection is None
            or selection.job_id != current.get("id")
            or selection.revision != current.get("revision")
            or self._expires <= monotonic()
        ):
            raise WorkspaceConflict("本次填表已失效，请重新选择岗位和简历。")

    async def check_sheet(self):
        """暂离可切回后复核。原文档、连接或岗位版本失效则丢弃本次结果。"""
        try:
            selection = self._sheet
            self._require_sheet(selection)
            await self.check()
            if selection.job_id:
                store = self.service.store
                async with store.transaction() as conn:
                    item = await store._job(conn, selection.job_id)
                if item["revision"] != selection.revision:
                    raise WorkspaceConflict("岗位已变化，请重新选择。")
            self._require_sheet(selection)
        except DesktopAway:
            raise
        except (ValueError, RuntimeError, WorkspaceConflict, WorkspaceMissing):
            self._discard_answers()
            raise

    async def resume_sheet(self) -> str:
        """只重核已生成的填写稿。不能重新派发，也不延长页面凭据。"""
        if not self._sheet_text:
            raise WorkspaceConflict("没有可继续的填写稿。")
        await self.check_sheet()
        return self._sheet_text

    async def _check_offer(self, offer):
        # 暂离发生在用量占位之前，才允许用户回到原页再次点击同一份预览。
        try:
            await self.check_for_generation()
        except DesktopAway:
            if self._offer is offer:
                self._attempted = False
            raise
        if self._offer is not offer:
            raise WorkspaceConflict("预览已失效，请重新核对。没有发送。")
        self._offer = None

    async def generate_sheet(self, token):
        offer, selection = self._offer, self._sheet
        if not offer or not selection or token != offer.request.hex or self._attempted:
            raise WorkspaceConflict("填表预览已失效或已使用，请重新核对。没有发送。")
        self._attempted = True
        self._require_sheet(selection)
        preview = offer.payload["resume"]
        text = await self._sheet_resume(
            selection.resume_id, None if selection.original else preview
        )
        if text != preview:
            raise WorkspaceConflict("简历原文已变化，请重新预览。没有发送。")
        await self._check_offer(offer)
        self._require_sheet(selection)
        self.service.settings.active(offer.revision)
        await reserve_attempt(
            self.service,
            offer.request,
            offer.digest,
            job_id=selection.job_id,
            revision=selection.revision,
        )
        self._require_sheet(selection)
        result = await dispatch(
            request_id=token,
            mode="form_sheet",
            payload=offer.payload,
            connection=self.service.settings.active(offer.revision),
            chat=self.service.chat,
        )
        try:
            self._require_sheet(selection)
            self._sheet_text = result.fields["text"]
            self._sheet_items = result.fields["items"]
            return await self.resume_sheet()
        except DesktopAway:
            raise
        except (ValueError, RuntimeError, WorkspaceConflict, WorkspaceMissing):
            raise WorkspaceConflict(
                "岗位、页面或连接已变化。本次可能已计费，未显示旧稿。"
            ) from None

    def manual(self):
        """仅使用当前安全链接。取消未消费的识别授权。"""
        self._offer = None
        self._mapped = self._descriptions = []
        self.jobs = [self._manual()]
        self._skipped = False
        self.select(0)

    async def recognize(self, token):
        offer = self._offer
        if not offer or self._sheet or token != offer.request.hex or self._attempted:
            raise WorkspaceConflict("网页预览已失效，请重新核对。没有发送。")
        self._attempted = True
        await self._check_offer(offer)
        self.service.settings.active(offer.revision)
        await reserve_attempt(self.service, offer.request, offer.digest)
        self.guard()
        result = await dispatch(
            request_id=token,
            mode=self.mode,
            payload=offer.payload,
            connection=self.service.settings.active(offer.revision),
            chat=self.service.chat,
        )
        if not self._live_answers():
            raise WorkspaceConflict("页面或连接已失效，识别可能已计费。已丢弃原页结果。")
        self._listing = result.fields
        await self.resume_listing()

    async def resume_listing(self):
        """返回原标签后应用已核验的识别结果，绝不重发模型请求。"""
        result = self._listing
        if not self.has_listing:
            raise WorkspaceConflict("没有可继续的网页识别结果。")
        try:
            await self.check()
        except DesktopAway:
            raise
        except (ValueError, RuntimeError):
            self._discard_answers()
            raise WorkspaceConflict("页面或连接已变化，识别可能已计费。已丢弃原页结果。") from None
        if not self.has_listing or self._listing is not result:
            raise WorkspaceConflict("原页面已失效，未使用其他岗位的识别结果。")
        self._listing = None
        self._apply(result)

    def _apply(self, result):
        raw = result["jobs"]
        self.jobs = []
        self._descriptions = []
        addresses = [
            self.nodes[item["link"] - 1].get("url") if item["link"] else None for item in raw
        ]
        for item, address in zip(raw, addresses, strict=True):
            job = {key: item[key] for key in ("company", "title", "city", "number")}
            # 只有本机能把模型返回的节点编号还原为链接，多岗位不能共用列表地址。
            if len(raw) > 1 and (address == self.url or addresses.count(address) > 1):
                address = None
            if not address and len(raw) == 1 and not item["link"]:
                address = self.url
            job["url"] = public_link(address or "") or ""
            self.jobs.append(job)
            self._descriptions.append(item["jd"])
        if not self.jobs:
            self.jobs = [self._manual()]
        self._mapped = []
        self._skipped = result["skipped"] or self.truncated
        if self.mode == "application" and len(raw) <= 1:
            for field in result["fields"]:
                n = self.nodes[field["control"] - 1]
                self._mapped.append(
                    dict(
                        **field,
                        value="",
                        loaded=False,
                        max=n.get("max"),
                        line=n["kind"] == "input",
                        can_read=not field["open"] and n["kind"] in ("input", "textarea"),
                    )
                )
        elif result["fields"]:
            self._skipped = True
        self.select(0)

    async def read_value(self, i):
        """仅在用户选定某一经历栏后取值，开放题、其它控件和跨页一律拒绝。"""
        if self.mode != "application" or type(i) is not int or not 0 <= i < len(self.fields):
            raise JobInputError("请先选择一项经历。")
        field = self.fields[i]
        if field["open"]:
            raise JobInputError("开放题仅使用题干。")
        if not field["can_read"]:
            raise JobInputError("此编辑区仅支持手动粘贴。")
        response = await self.read("value", field["control"])
        if i >= len(self.fields) or self.fields[i] is not field:
            raise WorkspaceConflict("已更换岗位，请重新选择经历。")
        self._pending = None
        field.update(value=response["value"], loaded=True)

    def select(self, index):
        if not 0 <= index < len(self.jobs):
            raise JobInputError("请先选择当前页的岗位。")
        self.index = index
        self.skip = self._skipped
        self.target()

    def target(self, job=None):
        # 即使切回完全同名的旧岗位，切换前在途的页面核对也不再代表本次选择。
        self._target_revision += 1
        self._discard_answers()
        self.selected = job
        self._pending = self._save = self._offer = self._sheet = None
        self.choices = []
        self.fields = [dict(f) for f in self._mapped]

    async def check_for_generation(self):
        await self.check()
        # 页面核验和模型调用均有时限，接近到期时不启动可能计费的请求。
        if min(self._expires, self.state.pairing.until) - monotonic() <= 45 + READ_SECONDS + 2:
            raise WorkspaceConflict("本次网页或连接即将过期，请重新打开桌宠操作。没有发送。")

    def matches(self):
        job = self.jobs[self.index]
        return [
            s
            for s in self.saved
            if (job["url"] and job["url"] in (s["url"], s.get("entry_url")))
            or (job["title"] and s["company"] == job["company"] and s["title"] == job["title"])
        ]

    def unique_page_job(self) -> dict | None:
        """只按当前页的完整原址建议岗位，不用站点首页或名称猜测。"""
        if not self.url or not urlsplit(self.url).path.strip("/") or len(self.jobs) > 1:
            return None
        matches = [
            item for item in self.saved if self.url in (item.get("url"), item.get("entry_url"))
        ]
        return matches[0] if len(matches) == 1 else None

    def page_job_conflict(self, company, title) -> dict | None:
        """仅在网址已唯一对应另一机会时，要求本人决定是否借用这页题目。"""
        page_job = self.unique_page_job()
        if not page_job:
            return None
        if self.selected:
            return page_job if page_job["id"] != self.selected["id"] else None
        manual = (company.strip(), title.strip())
        if all(manual) and manual != (page_job["company"], page_job["title"]):
            return page_job
        return None

    def suggested_resume(self, job: dict | None) -> str | None:
        """优先沿用实际投递版，失效的绑定不能用另一版替代。"""
        if job and job.get("resume_id") is not None:
            bound = job["resume_id"]
            if job.get("stage") == "submitted" and any(r["id"] == bound for r in self.resumes):
                return bound
            return None
        return self.resumes[0]["id"] if len(self.resumes) == 1 else None

    async def save(self, company, title, url, jd):
        title, url, error = split_job_link(title.strip(), url.strip() or None)
        if error:
            raise JobInputError(error)
        if not title or not company.strip() or max(len(title), len(company.strip())) > 120:
            raise JobInputError("请核对公司和岗位名称，各限 120 字。")
        if jd is not None and not (0 < len(jd.strip()) <= 12000):
            raise JobInputError("岗位描述限 1 至 12000 字。")
        body = pipeline.Save(
            operation_id=uuid4(), company=company, title=title, url=public_link(url), jd=jd
        )
        self._save = None
        await self.check()
        result = await pipeline.save(self.service, body)
        if "choices" in result:
            self._save, self.choices = body, result["choices"]
        return result

    async def resolve(self, job_id):
        original, self._save = self._save, None
        if not original:
            raise WorkspaceConflict("请重新核对候选。")
        candidates = [dict(id=c["id"], revision=c["revision"]) for c in self.choices]
        body = pipeline.Save(
            **(
                original.model_dump()
                | dict(
                    decision="existing" if job_id else "new", job_id=job_id, candidates=candidates
                )
            )
        )
        await self.check()
        return await pipeline.save(self.service, body)

    async def change(self, action, **extra):
        job = self.selected
        if not job or action not in ("start", "draft", "cancel", "submit"):
            raise JobInputError("请先核对岗位。")
        if extra.get("entry_url"):
            extra["entry_url"] = public_link(extra["entry_url"])
        body = pipeline.Change(
            operation_id=uuid4(), revision=job["revision"], action=action, **extra
        )
        await self.check()
        return await pipeline.change(self.service, job["id"], body)

    async def description(self):
        self.guard()
        if not self.selected:
            await self.check()
            return self._descriptions[self.index] if self._descriptions else ""
        item = await pipeline.detail(self.service.store, self.selected["id"])
        self.guard()
        if item["revision"] != self.selected["revision"]:
            raise WorkspaceConflict("原记录已变更，请重新选择。")
        return item["jd"] or ""

    async def preview(self, company, title, prompt, resume_id, excerpt, jd):
        self._pending = self._offer = self._sheet = None
        if not prompt.strip() or len(prompt) > 4000:
            raise JobInputError("请填写要核对的问题，最多 4000 字。")
        if not excerpt.strip() and not resume_id:
            raise JobInputError("请选择一版简历或粘贴本次经历。")
        if self.selected:
            context = dict(job_id=self.selected["id"])
        else:
            context = dict(job_context=dict(company=company, title=title))
        body = Proposal(
            mode="form",
            **context,
            prompt=prompt,
            resume_id=resume_id,
            resume_text=excerpt.strip() or None,
            jd=jd,
        )
        await self.check()
        scope = await preview_pet(self.service, body)
        self.guard()
        self._pending = (
            Run(**body.model_dump(), request_id=uuid4(), token=scope.pop("digest"), confirm=True),
            monotonic() + 300,
        )
        return scope

    async def generate(self):
        work, self._pending = self._pending, None
        if not work or work[1] <= monotonic():
            raise WorkspaceConflict("预览已使用或过期，请重新核对。")
        self.guard()
        result = await generate_pet(self.service, work[0], self.check_for_generation)
        try:
            await self.check()
        except (ValueError, RuntimeError):
            raise WorkspaceConflict("页面已变化，本次可能已计费，未显示旧岗位的结果。") from None
        return result
