"""桌宠自身的卡片。每次只展示当前一步，复用已有 Tk 根窗口和异步主循环。"""

import asyncio
import tkinter as tk
from datetime import UTC, datetime
from time import monotonic
from urllib.parse import urlsplit

from pydantic import ValidationError

from app.desktop import DesktopAway, DesktopError
from app.models.catalog import SettingsError
from app.models.chat import ModelError
from app.pet_actions import PetActions, public_link
from app.pet_review import compare_experience, experience_rows
from app.workspace import WorkspaceConflict, WorkspaceMissing
from app.workspace.store import JobInputError

WHITE = "#fffefa"
INK = "#2e2b27"
BLUE = "#435e79"
LIGHT = "#f4f1ea"
HOVER = "#f3efe6"
MUTED = "#716c64"
LINE = "#e8e3d9"
EDGE = "#d1cabc"
RED = "#dc533c"
FONT = "Microsoft YaHei UI"
WIDTH = 326
STAGE = {
    "saved": "待投",
    "submitted": "已投",
    "active": "申请中",
    "draft": "草稿",
    "unknown": "进度未知",
}
TITLES = {"save": "收藏岗位", "help": "填表辅助", "progress": "记录投递进度"}


def _source_label(value):
    """只转换台账明确标为 UTC 的录入时间，保留原表出处和不明时区。"""
    if value and value.startswith("录入时间 ") and value.endswith(" UTC"):
        try:
            stamp = datetime.strptime(value, "录入时间 %Y-%m-%d %H:%M:%S UTC")
            return stamp.replace(tzinfo=UTC).astimezone().strftime("%Y-%m-%d %H:%M 录入")
        except (ValueError, OverflowError, OSError):
            pass
    return value


def field_text(widget):
    return (
        widget.get("1.0", "end-1c").strip() if isinstance(widget, tk.Text) else widget.get().strip()
    )


def selected_rows(box):
    selection = box.tag_ranges(tk.SEL)
    if not selection:
        return range(0)
    first = int(box.index(selection[0]).split(".")[0])
    last = int(box.index(f"{selection[1]} -1c").split(".")[0])
    return range(first, last + 1)


def job_line(item):
    return " · ".join(filter(None, [item.get("company"), item.get("title")])) or "当前页面的岗位"


class PetCard:
    def __init__(self, host, state):
        self.host = host
        self.state = state
        self.canvas = host._card
        self.root = host._root
        self.frame = self.task = self.session = None
        self.generation = 0
        self.timeout = 0
        self.linking = False
        self.code = self.seen = None
        self.waiting = None
        self.busy = False
        self.talking = False
        self.root.bind("<MouseWheel>", self._wheel, add=True)

    @property
    def resumable(self):
        return self.session is not None or self.talking

    def _wheel(self, event):
        if self.host._expanded and not isinstance(event.widget, tk.Text):
            self.canvas.yview_scroll(-int(event.delta / 120) * 2, "units")

    def clear(self):
        self.generation += 1
        if self.talking:
            self.host._talk.reset()
            self.talking = False
        if self.session:
            self.session.reset()
        self.session = None
        self.timeout = 0
        self.linking = self.busy = False
        if self.frame:
            self.frame.destroy()
            self.frame = None
        self.canvas.delete("all")
        self.canvas.configure(scrollregion="", yscrollincrement=0)
        self.canvas.yview_moveto(0)
        self.back = self.waiting = self.values = None
        self.excluded = frozenset()
        self.reset_materials()

    def reset_materials(self):
        self.resume = self.sheet_jd = None
        self.auto_resume = False
        self.attach_jd = False
        self.date = self.excerpt = self.jd = ""
        self.style = "tailored"
        self.review = []
        self.pasted = {}
        self.findings = {}
        self.pending_comparison = None
        self.position = 0

    def target(self, item=None):
        self.reuse_questions = False
        # 先选简历也可。已确定岗位后改选其它机会，清掉针对原岗位的资料。
        if self.kind != "help" or (
            self.values
            and (self.values["company"] or self.values["title"])
            and (item is None or self.session.selected != item)
        ):
            self.reset_materials()
        self.session.target(item)
        if (
            self.kind == "help"
            and (item or not self.values)
            and (self.auto_resume or not (self.resume or self.excerpt))
        ):
            self.resume = self.session.suggested_resume(item)
            self.auto_resume = bool(self.resume)
        entry = item or self.session.jobs[self.session.index]
        self.values = {k: entry[k] or "" for k in ("company", "title", "url")}

    def home(self):
        self.host._show(True, discard=True)

    def close(self):
        self.host._show(False, discard=True)

    def fold(self):
        self.host._show(False)

    def workbench(self, job=None):
        self.close()
        self.host._workbench("#job=" + job["id"] if job else "")

    def tick(self):
        if self.waiting:
            previous, deadline = self.waiting
            if self.state.desktop.connected() and self.state.pairing.token != previous:
                self.done("浏览器已连接。请在招聘网页上使用桌宠。")
            elif monotonic() >= deadline:
                self.waiting = None
                self.note("还没有连接成功，请检查插件的网页访问权限，再点一次图标。")
            return
        if self.timeout and monotonic() >= self.timeout:
            self.close()
        code = self.state.pairing.pending()
        if self.linking:
            if self.code != code or self.connected != self.state.desktop.connected():
                self.connection()
        elif code and code != self.seen and not self.resumable and not self.busy:
            # 来自浏览器图标的限时请求。只展开已有桌宠，不抢正在操作的卡片。
            self.connection()
        if not code:
            self.seen = None
        if self.session and not self.busy and self.session.page:
            if self.session.expired:
                if self.host.folded:
                    self.close()
                else:
                    self.clear()
                    self.note("网页快照已过期，已清空本次临时内容。请在目标网页重新选择操作。")
            elif not self.session.valid():
                if self.host.folded:
                    self.close()
                else:
                    self.connection()

    def _row(self):
        row = tk.Frame(self.frame, bg=WHITE)
        row.pack(fill="x", pady=3)
        return row

    def text(self, value, *, big=False, muted=False, bg=WHITE):
        label = tk.Label(
            self.frame,
            text=value,
            anchor="w",
            justify="left",
            wraplength=WIDTH - (54 if bg != WHITE else 40),
            bg=bg,
            fg=MUTED if muted else INK,
            padx=7 if bg != WHITE else 0,
            pady=6 if bg != WHITE else 1,
            font=(FONT, -16 if big else -13, "bold" if big else "normal"),
        )
        label.pack(fill="x", pady=2)
        return label

    def button(self, text, command, *, strong=False, row=None, plain=False):
        normal = INK if strong else WHITE if plain else LIGHT
        hover = "#49443e" if strong else HOVER if plain else "#e9e4d9"
        button = tk.Button(
            row or self.frame,
            text=text,
            command=command,
            font=(FONT, -13, "bold" if strong else "normal"),
            bg=normal,
            fg=WHITE if strong else MUTED if plain else INK,
            bd=0,
            highlightthickness=1,
            highlightbackground=WHITE,
            highlightcolor=BLUE,
            relief="flat",
            activebackground=hover,
            activeforeground=WHITE if strong else INK,
            pady=5 if strong else 3,
            padx=6,
            cursor="hand2",
        )
        if row:
            button.pack(side="left", fill="x", expand=True, padx=2)
        else:
            button.pack(fill="x", pady=3)
        button.bind("<Enter>", lambda _: button.configure(bg=hover))
        button.bind("<Leave>", lambda _: button.configure(bg=normal))
        button.bind("<FocusIn>", lambda _: self._reveal(row or button))
        return button

    def entry(self, label, value="", lines=1, readonly=False, *, parent=None):
        if label:
            self.text(label, muted=True)
        opts = dict(
            bg="#faf8f3" if readonly else "#ffffff",
            fg=INK,
            highlightthickness=1,
            highlightbackground=LINE if readonly else EDGE,
            highlightcolor=BLUE,
            bd=0,
            width=1,
            font=(FONT, -14),
            insertbackground=BLUE,
            selectbackground="#dce6f8",
            selectforeground=INK,
        )
        if lines == 1:
            widget = tk.Entry(parent or self.frame, **opts)
            widget.insert(0, value)
        else:
            widget = tk.Text(
                parent or self.frame,
                height=lines,
                padx=8,
                pady=6,
                spacing1=1,
                wrap="char",
                undo=True,
                **opts,
            )
            widget.insert("1.0", value)
        if readonly:
            widget.configure(state="disabled")
        widget.pack(fill="x", ipady=5 if lines == 1 else 0, pady=(0, 4))
        widget.bind("<FocusIn>", lambda event: self._reveal(parent or widget))
        return widget

    def _reveal(self, widget):
        top = self.frame.winfo_y() + widget.winfo_y()
        if top < 0 or top + widget.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_moveto(
                max(0, (widget.winfo_y() - 36) / max(1, self.frame.winfo_height()))
            )

    def page(self, title, back=None):
        self.timeout = 0
        if self.frame:
            self.frame.destroy()
        self.canvas.delete("all")
        self.canvas.configure(takefocus=False, cursor="")
        self.frame = tk.Frame(self.canvas, bg=WHITE)
        bar = self._row()
        if back:
            tk.Button(
                bar,
                text="‹",
                font=("Segoe UI", -19),
                bg=WHITE,
                fg=INK,
                activebackground=HOVER,
                relief="flat",
                padx=0,
                pady=1,
                bd=0,
                command=back,
                cursor="hand2",
                width=2,
            ).pack(side="left")
        tk.Label(bar, text=title, font=(FONT, -16, "bold"), bg=WHITE, fg=INK).pack(side="left")
        tk.Button(
            bar,
            text="−" if self.resumable else "×",
            font=("Segoe UI", -19),
            bg=WHITE,
            fg=MUTED,
            activebackground=HOVER,
            relief="flat",
            padx=0,
            pady=1,
            bd=0,
            command=self.fold if self.resumable else self.close,
            cursor="hand2",
            width=2,
        ).pack(side="right")
        tk.Frame(self.frame, height=1, bg=LINE).pack(fill="x", pady=(3, 7))

    def show(self):
        c = self.canvas
        c.create_window(16, 9, window=self.frame, width=WIDTH - 32, anchor="nw")
        self._resize()
        c.yview_moveto(0)

    def _resize(self):
        from app.desktop_pet import _round_box

        c = self.canvas
        self.frame.update_idletasks()
        height = self.frame.winfo_reqheight() + 25
        c.delete("paper")
        rect = _round_box(
            c, 1, 1, WIDTH - 2, height - 2, 11, fill=WHITE, outline=EDGE, tags="paper"
        )
        c.tag_lower(rect)
        c.configure(scrollregion=(0, 0, WIDTH, height), yscrollincrement=8)
        self.reveal()

    def reveal(self):
        # 复用当前控件，保留光标、未确认的修改和滚动位置。
        from app.desktop_pet import _work_area

        height = self.frame.winfo_reqheight() + 25
        _, top, _, bottom = _work_area(self.host._x, self.host._y)
        self.host._place(True, WIDTH, min(height, bottom - top, 600))

    def note(self, message, action="返回", command=None):
        self.page("InterviewGo", self.home)
        self.text(message, bg=LIGHT)
        self.button(action, command or self.home, strong=True)
        self.show()

    def done(self, message, job=None):
        self.clear()
        self.page("已完成")
        self.text(message, bg=LIGHT)
        if job:
            self.text(job_line(job))
            self.button("工作台管理详情 ↗", lambda: self.workbench(job))
        self.show()
        self.timeout = monotonic() + (7 if job else 2.2)

    def _step(self, number, title, hint):
        row = tk.Frame(self.frame, bg=WHITE)
        row.pack(fill="x", pady=(7, 9))
        marker = tk.Canvas(row, width=25, height=25, bg=WHITE, highlightthickness=0)
        marker.pack(side="left", anchor="n", padx=(1, 10))
        marker.create_oval(1, 1, 24, 24, fill="#fce7d7", outline="")
        marker.create_text(12, 12, text=number, fill="#934429", font=("Segoe UI", -14, "bold"))
        tk.Label(row, text=title, bg=WHITE, fg=INK, font=(FONT, -14, "bold")).pack(anchor="w")
        tk.Label(row, text=hint, bg=WHITE, fg=MUTED, font=(FONT, -13)).pack(anchor="w", pady=(3, 0))

    def _pair_digits(self, code):
        group = tk.Frame(self.frame, bg=WHITE)
        group.pack(pady=(10, 12))
        for digit in code:
            tk.Label(
                group,
                text=digit,
                bg="#faf6ee",
                fg=INK,
                font=("Consolas", -29, "bold"),
                padx=13,
                pady=7,
                bd=0,
                highlightbackground="#e4dacb",
                highlightthickness=1,
            ).pack(side="left", padx=4)

    def connection(self):
        self.clear()
        self.linking = True
        pair = self.state.pairing
        self.code = self.seen = pair.pending()
        self.connected = self.state.desktop.connected()
        self.page("核对连接" if self.code else "连接浏览器", self.home if not self.code else None)
        if not self.state.services.settings.workspace_ready:
            self.text("请先完成工作台的首次配置。")
            self.button("打开工作台", self.workbench, strong=True)
        elif self.code:
            code = self.code
            self.text("只在你刚点击了 InterviewGo 图标，\n且图标上的四位数字一致时连接。")
            self._pair_digits(code)
            self.text("连接后，选择具体操作时才会读网页。", muted=True)
            if self.connected:
                self.text("此次连接将替换原浏览器。", bg="#fff2eb")
            row = self._row()
            self.button("拒绝", lambda: self.decide(code, False), row=row)
            self.button("一致，连接", lambda: self.decide(code, True), strong=True, row=row)
        elif self.connected:
            self.text("浏览器已连接", big=True)
            self.text("只有你选择操作后才会读取当前页。", muted=True)
            self.button("完成", self.home, strong=True)
            self.button("断开连接", self.disconnect)
        else:
            self._step("1", "点浏览器工具栏的 InterviewGo 图标", "首次连接时，请允许访问网页。")
            self._step("2", "在这里核对四位数字", "和图标上的数字对照，无需输入。")
            tk.Frame(self.frame, height=1, bg=LINE).pack(fill="x", pady=(7, 2))
            row = self._row()
            tk.Label(row, text="找不到图标？", font=(FONT, -13), fg=MUTED, bg=WHITE).pack(
                side="left"
            )
            self.button(
                "查看安装指引", lambda: self.host._workbench("#browser"), row=row, plain=True
            ).pack_configure(side="right", expand=False)
        self.show()

    def decide(self, code, accept):
        if not self.state.pairing.decide(code, accept):
            self.connection()
        elif accept:
            self.linking = False
            self.waiting = self.state.pairing.token, monotonic() + 10
            self.page("正在连接浏览器")
            self.text("已确认，等待插件连接…", muted=True)
            self.show()
        else:
            self.close()

    def disconnect(self):
        self.state.pairing.revoke()
        self.done("已断开本机连接。")

    def run(self, label, fn, then, back=None, *, spends=False, inline=False):
        if self.busy:
            return
        self.busy = True
        if not inline:
            self.page(label)
            self.text(
                "可以切到其他窗口，或点右上角收起。回来点桌宠继续，无需重新生成。"
                if spends
                else "正在本机处理…",
                muted=True,
            )
            self.show()
        generation = self.generation

        async def execute():
            try:
                if generation != self.generation:
                    return
                result = await fn()
                if generation == self.generation:
                    self.busy = False
                    then(result)
                return
            except ValidationError:
                message = "请检查内容是否完整、是否超过长度限制或日期格式不正确。"
            except DesktopAway:
                if generation == self.generation:
                    self.busy = False
                    self.away(back)
                return
            except DesktopError as exc:
                message = str(exc)
            except (WorkspaceConflict, WorkspaceMissing, JobInputError, SettingsError) as exc:
                message = str(exc)
            except ModelError as exc:
                message = exc.public_message
            except Exception:
                message = "未能核实操作结果，请先在工作台检查，避免重复执行。"
            if generation == self.generation:
                self.busy = False
                if spends:
                    message += " 请先核对平台用量。没有自动重发。"
                self.note(message, command=back or self.home)

        self.task = asyncio.create_task(execute())

    def away(self, back):
        s = self.session
        self.page("请回到原来的网页", self.home)
        if s.sheet_items or s.has_listing:
            self.text("结果已暂存。请切回本次申请或收藏的原标签页。")
            self.text("只核对页面，不会再次调用模型。", muted=True)
            self.button(
                "回原页后继续",
                lambda: self.run(
                    "核对原页面",
                    s.resume_sheet if s.sheet_items else s.resume_listing,
                    self.sheet_result if s.sheet_items else self.listing_result,
                ),
                strong=True,
            )
        else:
            self.text("请切回原来的招聘标签页。本次没有发送模型请求。")
            retry = (
                self.help_start if self.kind == "help" else lambda: self.review_page(self.excluded)
            )
            self.button("返回核对", retry if s.pending_offer else back or self.home, strong=True)
        self.show()

    def listing_result(self, _):
        if len(self.session.jobs) > 1:
            self.choose_job(0)
        else:
            self.choose_page(0)

    def begin(self, kind):
        self.clear()
        if not self.state.desktop.connected():
            self.connection()
            return
        self.kind = kind
        self.session = s = PetActions(self.state)
        self.run(
            TITLES[kind],
            lambda: s.start(kind),
            lambda _: self.review_page() if kind == "save" else self.choose_page(0),
        )

    def _usage(self, scope):
        tk.Frame(self.frame, height=1, bg=LINE).pack(fill="x", pady=(6, 5))
        self.text(f"{scope['model']} · 1 次调用，可能计费", muted=True)

    def _request_details(self, scope):
        self.text(scope["host"], muted=True)
        self.text(
            f"含提示约 {scope['characters']} 字 · 输出最多 {scope['max_tokens']} tokens\n"
            "最长 45 秒，不自动重试。",
            muted=True,
        )

    def review_page(self, exclude=frozenset(), *, details=False):
        s = self.session
        self.excluded = exclude
        self.page("识别岗位", self.home)
        self.text(s.host, big=True)
        try:
            scope = s.page_preview(exclude)
        except JobInputError as error:
            self.text(str(error), bg=LIGHT)
            if exclude:
                self.button("还原", self.review_page)
        else:
            self.text("发送网页文字和结构，识别公司、岗位和描述。")
            self.text("不含输入框里的内容，识别后再决定是否收藏。", muted=True)
            if scope["truncated"]:
                self.text("页面较大，本次只能识别预览中的部分内容。", bg=LIGHT)
            if exclude:
                self.text(f"已排除 {len(exclude)} 行文字。", muted=True)
            self.button(
                "收起发送内容" if details else "查看或排除网页文字",
                lambda: self.review_page(exclude, details=not details),
                plain=True,
            )
            if details:
                self._request_details(scope)
                box = self.entry("", scope["text"], 5, True)
                box.configure(exportselection=False)
                hint = self.text("选中文字可排除整行，保留页面结构。", muted=True)

                def omit():
                    rows = selected_rows(box)
                    if not rows:
                        hint.configure(text="请先选中要排除的文字。")
                        return
                    self.review_page(exclude.union(rows), details=True)

                row = self._row()
                self.button("排除选中行", omit, row=row)
                if exclude:
                    self.button("还原", lambda: self.review_page(details=True), row=row)
            self._usage(scope)

            def approve():
                self.run(
                    "正在识别网页",
                    lambda: s.recognize(scope["token"]),
                    self.listing_result,
                    self.manual_page,
                    spends=True,
                )

            self.button("同意并识别一次", approve, strong=True)
        self.button("不发送，手动处理", self.manual_page, plain=True)
        self.show()

    def manual_page(self):
        self.session.manual()
        self.choose_page(0)

    def nav(self, index, length, go):
        row = self._row()
        self.button("上一项", lambda: go((index - 1) % length), row=row)
        tk.Label(row, text=f"{index + 1} / {length}", bg=WHITE, fg=MUTED, font=(FONT, -12)).pack(
            side="left"
        )
        self.button("下一项", lambda: go((index + 1) % length), row=row)

    def choose_job(self, i):
        s = self.session
        item = s.jobs[i]
        self.page("页面里有多个岗位", self.home)
        self.text(job_line(item), big=True)
        context = [item["city"], item["number"], s.host if not item["url"] else None]
        if any(context):
            self.text(" · ".join(filter(None, context)), muted=True)
        if item["url"]:
            self._address(item["url"])
        self.nav(i, len(s.jobs), self.choose_job)
        self.button("选择这个岗位", lambda: self.choose_page(i), strong=True)
        self.show()

    def choose_page(self, i):
        s = self.session
        s.select(i)
        self.target(s.unique_page_job() if self.kind == "help" else None)
        self.back = lambda: self.choose_job(i) if len(s.jobs) > 1 else self.home()
        if self.kind == "save":
            self.favorite()
        elif self.kind == "progress":
            self.library()
        else:
            self.help_start()

    def identity(self):
        v = self.values
        self.text(v["company"] or "公司待补充", muted=True)
        self.text(v["title"] or "岗位待补充", big=True)
        address = self.values["url"]
        try:
            host = urlsplit(address).hostname
        except ValueError:
            host = None
        self.text(
            host or ("未添加岗位原址" if self.kind == "save" else self.session.host), muted=True
        )

    def modify(self, back):
        self.page("核对岗位", back)
        company = self.entry("公司", self.values["company"])
        title = self.entry("岗位", self.values["title"])
        url = self.entry("招聘原址", self.values["url"], 3) if self.kind == "save" else None
        if self.kind == "save" and self.attach_jd:
            self.text("修改岗位或原址后，需重新核对并附上岗位描述。", muted=True)
        if self.kind == "help" and self.session.selected:
            self.text("改为临时岗位后，请重新选择简历。不会沿用原记录的描述。", muted=True)

        def apply():
            edited = dict(self.values, company=field_text(company), title=field_text(title))
            if url:
                edited["url"] = field_text(url)
            if self.kind == "help" and (self.session.selected or edited != self.values):
                # “临时填写”退出工作台记录的关联，即使公司、岗位恰好同名。
                self.target()
                edited["url"] = self.values["url"]
            elif self.kind == "save" and edited != self.values:
                self.jd = ""
                self.attach_jd = False
            self.values = edited
            back()

        self.button("完成修改", apply, strong=True)
        self.show()

    def favorite(self):
        self.page("收藏岗位", self.back)
        self.identity()
        if self.session.truncated:
            self.text("只识别了部分页面，保存前请核对原文。", bg=LIGHT)
        self.button(
            "查看原址与修改" if self.values["url"] else "补充原址或修改岗位",
            lambda: self.modify(self.favorite),
            plain=True,
        )
        if self.session.has_description or self.jd:
            row = self._row()
            attached = tk.BooleanVar(master=row, value=self.attach_jd)

            def toggle():
                if attached.get() and not self.jd:
                    self.load_jd(attach=True)
                else:
                    self.attach_jd = attached.get()
                    self.favorite()

            tk.Checkbutton(
                row,
                text="附上岗位描述",
                variable=attached,
                command=toggle,
                font=(FONT, -14),
                cursor="hand2",
                fg=INK,
                bg=WHITE,
                activebackground=HOVER,
                anchor="w",
            ).pack(side="left")
            self.button(
                "编辑描述" if self.attach_jd else "查看描述",
                lambda: self.edit_jd(self.favorite) if self.jd else self.load_jd(),
                row=row,
                plain=True,
            ).pack_configure(side="right", expand=False)
            if self.attach_jd:
                self.entry("", self.jd, 3, True)
        else:
            self.button("＋ 手贴岗位描述", lambda: self.edit_jd(self.favorite))
        if self.values["company"] and self.values["title"]:
            self.button("存到待投", self.store, strong=True)
        else:
            self.button("补全岗位信息", lambda: self.modify(self.favorite), strong=True)
        self.show()

    def load_jd(self, *, attach=False):
        self.run(
            "核对岗位描述",
            self.session.description,
            lambda text: (
                self.replace_jd(text, self.favorite)
                if attach
                else self.edit_jd(self.favorite, text)
            ),
            self.favorite,
        )

    def edit_jd(self, back, text=None):
        self.page("核对岗位描述", back)
        jd = self.entry("只保留下方内容", self.jd if text is None else text, 10)
        self.button("附上这段描述", lambda: self.replace_jd(field_text(jd), back), strong=True)
        self.show()

    def replace_jd(self, jd, back):
        self.jd = jd
        self.attach_jd = bool(jd)
        back()

    def store(self):
        s = self.session
        self.run(
            "核对待投记录",
            lambda: s.save(**self.values, jd=self.jd if self.attach_jd else None),
            lambda result: (
                self.duplicate(0)
                if result.get("choices")
                else self.done("已存到待投清单。", result["item"])
            ),
            self.favorite,
        )

    def _address(self, address):
        try:
            domain = urlsplit(address).hostname or "岗位原址"
        except ValueError:
            domain = "岗位原址"
        if len(domain) > 26:
            domain = domain[:9] + "…" + domain[-15:]
        row = self._row()
        tk.Label(
            row, text=domain, font=(FONT, -13), bg=WHITE, fg=MUTED, wraplength=186, justify="left"
        ).pack(side="left")
        area = tk.Frame(self.frame, bg=WHITE)

        def copy():
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(address)
            except tk.TclError:
                copy_button.configure(text="请手动复制")
            else:
                copy_button.configure(text="已复制")

        def toggle():
            if area.winfo_manager():
                area.pack_forget()
                more.configure(text="查看原址")
            else:
                area.pack(after=row, fill="x")
                copy_button.configure(text="复制原址")
                more.configure(text="收起原址")
            self._resize()

        more = self.button("查看原址", toggle, row=row, plain=True)
        more.pack_configure(side="right", expand=False)
        self.entry("", address, 3, True, parent=area).configure(exportselection=False)
        copy_button = self.button("复制原址", copy, row=area)
        copy_button.pack_configure(side="top", pady=3)

    def describe(self, item):
        self.text(job_line(item), big=True)
        self.text(
            " · ".join(
                filter(
                    None,
                    [STAGE.get(item["stage"]), item["applied_on"], _source_label(item["source"])],
                )
            ),
            muted=True,
        )
        if item["url"]:
            self._address(item["url"])

    def duplicate(self, i):
        s = self.session
        item = s.choices[i]
        self.page("核对已有记录", self.favorite)
        self.describe(item)
        if len(s.choices) > 1:
            self.nav(i, len(s.choices), self.duplicate)
        self.text("保留原进度，只补空白的链接或描述。", muted=True)

        def resolve(job):
            self.run(
                "核对记录",
                lambda: s.resolve(job),
                lambda result: self.done(
                    "已保留原记录。" if job else "新批次已存到待投。", result["item"]
                ),
            )

        self.button("使用这条记录", lambda: resolve(item["id"]), strong=True)
        self.button("另记新批次", lambda: resolve(None))
        self.show()

    def library(self, query="", i=0):
        s = self.session
        matches = s.matches()
        # 申请页经常没有岗位名。相同站点的岗位优先展示，仍需本人选择具体机会。
        remaining = [j for j in s.saved if j not in matches]
        remaining.sort(key=lambda j: urlsplit(j["url"] or "").netloc != s.host)
        items = [
            j
            for j in matches + remaining
            if query.casefold() in (job_line(j) + " " + (j["url"] or "")).casefold()
        ]
        self.page("选择本机岗位", self.help_start if self.kind == "help" else self.back)
        search = self.entry("", query)
        search.bind("<Return>", lambda _: self.library(field_text(search)))
        self.button("搜索公司或岗位", lambda: self.library(field_text(search)), plain=True)
        if items:
            item = items[i]
            self.describe(item)
            if len(items) > 1:
                self.nav(i, len(items), lambda j: self.library(query, j))

            def pick():
                self.target(item)
                if self.kind == "help":
                    self.help_start()
                else:
                    self.progress()

            self.button("使用这条记录", pick, strong=True)
        else:
            self.text("没有找到对应记录。", muted=True)
        if self.kind == "progress":
            self.button("收藏当前网页的岗位", lambda: self.begin("save"))
        else:
            self.button("临时填写公司和岗位", lambda: self.modify(self.help_start), plain=True)
        self.show()

    def progress(self):
        s = self.session
        job = s.selected
        self.page("记录投递进度", self.library)
        self.describe(job)
        if job["stage"] != "submitted":
            self.button("我已投递，去核对", self.submit, strong=True)
            row = self._row()
            self.button("开始申请", lambda: self.pending("start"), row=row)
            self.button("保存草稿", lambda: self.pending("draft"), row=row)
        self.button("工作台管理详情 ↗", lambda: self.workbench(job), plain=True)
        self.show()

    def pending(self, action):
        s = self.session
        self.page("记录申请草稿" if action == "draft" else "记录开始申请", self.progress)
        self.text(job_line(s.selected), big=True)
        self.text("只记本机进度，不会写入网站。")
        url = self.entry("申请入口（可选，请去掉登录参数）", "", 2)

        def save():
            link = field_text(url)

            async def apply():
                return await s.change(action, entry_url=public_link(link))

            self.run(
                "记录申请",
                apply,
                lambda result: self.done("已记录，稍后可在工作台继续。", result["item"]),
                self.progress,
            )

        self.button("确认记录", save, strong=True)
        self.show()

    def submit(self):
        self.page("确认已经投递", self.progress)
        self.text(job_line(self.session.selected), big=True)
        self.text("请先核对网站提交结果。这里只更新本机清单，日期和版本不确定可留空。", muted=True)
        date = self.entry("实际投递日期（年-月-日）", getattr(self, "date", ""))

        def pick():
            self.date = field_text(date)
            self.versions(0, self.submit)

        self.button(self.resume_label("选择实际投递简历（可选）"), pick)

        def submit():
            self.date = field_text(date)
            s = self.session
            self.run(
                "更新投递记录",
                lambda: s.change("submit", applied_on=self.date or None, resume_id=self.resume),
                lambda result: self.done("已记录为已投。", result["item"]),
                self.submit,
            )

        self.button("确认记录已投", submit, strong=True)
        self.show()

    def versions(self, i, back):
        items = self.session.resumes
        self.page("选择简历版本", back)

        def choose(key):
            self.resume = key
            self.auto_resume = False
            self.excerpt = ""
            back()

        if items:
            item = items[i]
            self.text(item["name"], big=True)
            self.text("版本 V" + str(item["version"]), muted=True)
            if len(items) > 1:
                self.nav(i, len(items), lambda n: self.versions(n, back))
            self.button("使用这一版", lambda: choose(item["id"]), strong=True)
        else:
            self.text("还没有上传简历，可在工作台管理资料。", muted=True)
        if self.kind == "help":
            self.button("粘贴本次简历", self.paste_resume, plain=True)
        else:
            self.button("不选简历", lambda: choose(None))
        self.show()

    def resume_label(self, default):
        for item in self.session.resumes:
            if item["id"] == self.resume:
                if self.kind == "help":
                    name = item["name"]
                    if len(name) > 22:
                        name = name[:9] + "…" + name[-11:]
                    return name + " · V" + str(item["version"])
                return item["name"][:17] + " · V" + str(item["version"])
        return default

    def help_start(self, scope=None):
        """两项材料都选好才在本机预览。只有本页的确认按钮可以发起模型请求。"""
        s = self.session
        has_job = bool(self.values["company"] and self.values["title"])
        has_resume = bool(self.resume or self.excerpt)
        if not self.reuse_questions and s.page_job_conflict(
            self.values["company"], self.values["title"]
        ):
            self.sheet_setup()
            return
        if has_job and has_resume and not scope:
            self.run(
                "核对本次材料",
                lambda: s.sheet_preview(
                    self.resume,
                    company=self.values["company"],
                    title=self.values["title"],
                    resume_text=self.excerpt or None,
                    jd=self.sheet_jd,
                    exclude=self.excluded,
                    style=self.style,
                    reuse_questions=self.reuse_questions,
                ),
                self.help_start,
                self.sheet_setup,
            )
            return
        self.sheet_setup(scope)

    def sheet_setup(self, scope=None):
        s = self.session
        self.page("填表辅助", self.home)
        self.text(s.host, muted=True)
        chosen = bool(self.values["company"] and self.values["title"])

        def choice(name, value, change):
            if not value:
                self.button(f"选择本次{name}", change)
                return
            row = self._row()
            self.button(f"改选{name}", change, row=row, plain=True).pack_configure(
                side="right", expand=False
            )
            tk.Label(
                row,
                text=value,
                font=(FONT, -14),
                anchor="w",
                justify="left",
                wraplength=WIDTH - 122,
                fg=INK,
                bg=WHITE,
            ).pack(side="left", fill="x", expand=True)

        choice(
            "岗位",
            job_line(self.values) if chosen else "",
            self.library if s.saved else lambda: self.modify(self.help_start),
        )
        choice(
            "简历",
            self.resume_label("已粘贴简历" if self.excerpt else ""),
            lambda: self.versions(0, self.help_start) if s.resumes else self.paste_resume(),
        )
        original = s.page_job_conflict(self.values["company"], self.values["title"])
        if original:
            self.text(f"当前网页是 {job_line(original)}", bg=LIGHT)
            if not self.reuse_questions:

                def restore():
                    self.target(original)
                    self.help_start()

                def reuse():
                    self.reuse_questions = True
                    self.help_start()

                row = self._row()
                self.button("换回网页岗位", restore, row=row)
                self.button("沿用本页题目", reuse, row=row)
                self.button("切换网页后重新读取", lambda: self.begin("help"), plain=True)
                self.show()
                return
            self.text("本次沿用此页题目，按上方所选岗位起草。", muted=True)
        if not scope:
            self.text("个人信息和意向请自行填写。", muted=True)
            if chosen and (self.resume or self.excerpt):
                self.button("重新核对材料", self.help_start)
            if self.excluded:
                self.button("还原排除的网页文字", self.restore_rows, plain=True)
            self.show()
            return

        if scope["truncated"]:
            self.text("页面较长，只能根据本次读取到的部分起草。", bg=LIGHT)
        row = self._row()

        def select_style(value):
            if self.style != value:
                self.style = value
                self.help_start()

        for key, title in (("faithful", "贴近原简历"), ("tailored", "按岗位改写")):
            self.button(title, lambda k=key: select_style(k), row=row, strong=self.style == key)
        materials = "岗位和描述" if scope["jd"] else "岗位名称"
        self.text(f"发送简历、公司、{materials}及表单文字与结构。")
        self.text("不读取已填答案。个人信息和意向请自行填写。", muted=True)
        self.button("查看或调整发送内容", lambda: self.sheet_details(scope), plain=True)
        self._usage(scope)
        self.button(
            "同意并生成填写稿",
            lambda: self.run(
                "正在按表单顺序起草",
                lambda: s.generate_sheet(scope["token"]),
                self.sheet_result,
                spends=True,
            ),
            strong=True,
        )
        self.show()

    def paste_resume(self):
        self.page("粘贴本次简历", self.help_start)
        box = self.entry("仅供这次起草使用，不保存原件。", self.excerpt, 10)

        def apply():
            if not field_text(box):
                box.focus_set()
                return
            self.resume = None
            self.auto_resume = False
            self.excerpt = field_text(box)
            self.help_start()

        self.button("用这份简历", apply, strong=True)
        self.show()

    def restore_rows(self):
        self.excluded = frozenset()
        self.help_start()

    def sheet_details(self, scope):
        self.page("本次发送内容", lambda: self.sheet_setup(scope))
        self.text(job_line(scope["job"]), big=True)
        self._request_details(scope)
        self.text("只调整这次使用的文字，不改简历和岗位原件。", muted=True)
        resume = self.entry("简历文字", scope["resume"], 4)
        jd = self.entry("岗位描述（可留空）", scope["jd"], 3)
        box = self.entry("网页文字（选中可排除整行）", scope["text"], 5, True)
        box.configure(exportselection=False)
        hint = self.text("层级和控件位置会一并发送，请检查是否夹有个人资料。", muted=True)

        def apply(omit=False, restore=False):
            text = field_text(resume)
            if not text:
                hint.configure(text="简历文字不能为空。")
                return
            if omit:
                rows = selected_rows(box)
                if not rows:
                    hint.configure(text="请先选中要排除的网页文字。")
                    return
                self.excluded = self.excluded.union(rows)
            elif restore:
                self.excluded = frozenset()
            if text != scope["resume"].strip():
                self.excerpt = text
            self.sheet_jd = field_text(jd)
            self.help_start()

        row = self._row()
        self.button("排除选中行", lambda: apply(omit=True), row=row)
        if self.excluded:
            self.button("还原网页文字", lambda: apply(restore=True), row=row)
        self.button("用这些内容", apply, strong=True)
        self.show()

    def sheet_result(self, _):
        if not self.review:
            self.review = [dict(item, status="") for item in self.session.sheet_items]
            self.position = 0
        if not self.review:
            self.note("没有可继续的填写稿。请先核对模型用量。")
            return
        if self.pending_comparison:
            self.pasted, self.findings = self.pending_comparison
            self.pending_comparison = None
            unconfirmed = next(
                (
                    i
                    for i, item in enumerate(self.review)
                    if item["status"] != "confirmed" and not self.matches_draft(i)
                ),
                len(self.review),
            )
            self.position = next(
                (i for i, result in self.findings.items() if not result.same), unconfirmed
            )
        self.review_item()

    def matches_draft(self, i):
        return i in self.findings and self.findings[i].same

    def next_item(self, start):
        return next(
            (i for i in range(start, len(self.review)) if not self.matches_draft(i)),
            len(self.review),
        )

    def compare_sheet(self):
        self.page("比对项目和实习", self.review_item)
        self.text("只粘贴想核对的官网原文。未提供的栏位不判断。", bg=LIGHT)
        self.text("仅在本机与这次填写稿比对。不会读取已填值、调用模型或更改官网。", muted=True)
        entries = {}
        for i in experience_rows(self.review):
            label = self.review[i]["label"]
            box = self.entry(f"第 {i + 1} 项 · {label}", self.pasted.get(i, ""), 3)
            empty = tk.BooleanVar(master=self.frame, value=self.pasted.get(i) == "")
            tk.Checkbutton(
                self.frame,
                text="官网这一栏留空",
                variable=empty,
                font=(FONT, -13),
                bg=WHITE,
                fg=INK,
                activebackground=LIGHT,
            ).pack(anchor="w")
            entries[i] = box, empty
        hint = self.text("文字一致的栏位会略过，仍可回看。", muted=True)

        def compare():
            if self.busy:
                return
            pasted = {}
            for i, (box, empty) in entries.items():
                value = field_text(box)
                if value and empty.get():
                    hint.configure(text=f"第 {i + 1} 项已有文字，请取消留空或清除文字。")
                    return
                if value or empty.get():
                    pasted[i] = value
            try:
                findings = compare_experience(self.review, pasted)
            except JobInputError as exc:
                hint.configure(text=str(exc))
                return

            # 复核原申请页和岗位版本，不读取控件值。粘贴内容只存在本卡的内存里。
            self.pending_comparison = pasted, findings
            self.run("核对原申请页", self.session.check_sheet, self.sheet_result)

        self.button("在本机比对", compare, strong=True)
        self.show()

    def review_item(self):
        index = self.position
        count = len(self.review)
        if index == count:
            self.review_summary()
            return
        item = self.review[index]
        self.page(f"逐条核对   {index + 1} / {count}")
        bar = tk.Canvas(self.frame, height=4, highlightthickness=0, bg=LIGHT)
        bar.pack(fill="x", pady=(2, 6))
        bar.create_rectangle(0, 0, (WIDTH - 32) * (index + 1) / count, 4, fill=BLUE, outline="")
        self.text(job_line(self.values), muted=True)
        self.text(item["label"], big=True)
        if index in self.findings:
            self.text(self.findings[index].message, bg=LIGHT)
            if self.pasted[index] and not self.matches_draft(index):
                self.entry("你粘贴的官网内容", self.pasted[index], 3, True)
                self.text("本次填写稿", muted=True)
        elif self.findings:
            same = sum(result.same for result in self.findings.values())
            self.text(
                f"已比对 {len(self.findings)} 栏，文字一致 {same} 栏。本栏未比对。", muted=True
            )
        if item["reason"]:
            self.text(item["reason"], muted=True)
        box = self.entry("", item["answer"], 8)
        box.configure(exportselection=False, spacing2=2)
        hint = self.text(
            "可以先修改，再复制到官网粘贴。" if item["answer"] else "可在此补充，也可以先跳过。",
            muted=True,
        )

        def remember():
            value = field_text(box)
            if value != item["answer"]:
                item.update(answer=value, status="")
                if self.pasted:
                    self.findings = compare_experience(self.review, self.pasted)
            return value

        def navigate(delta, *, skip=False):
            if self.busy:
                return
            remember()
            if skip and not item["status"]:
                item["status"] = "skipped"
            self.position = self.next_item(index + 1) if skip else index + delta
            self.review_item()

        def copy_answer():
            if self.busy:
                return
            value = remember()
            if not value:
                hint.configure(text="请先补充内容，或点「跳过」。")
                return
            # 确认只作用于当前栏。暂离后编辑稿仍在，不自动写剪贴板或跳到下一题。
            box.configure(state="disabled")
            hint.configure(text="正在核对原申请页…")

            def confirmed(_):
                try:
                    self.root.clipboard_clear()
                    self.root.clipboard_append(value)
                except tk.TclError:
                    box.configure(state="normal")
                    hint.configure(text="未能复制，内容已保留。")
                    return
                item["status"] = "confirmed"
                box.configure(state="normal")
                box.edit_modified(False)
                hint.configure(text="已复制这段，可回官网粘贴。")

            self.run("核对原申请页", self.session.check_sheet, confirmed, inline=True)

        def edited(_):
            if box.edit_modified():
                hint.configure(text="可复制修改后的内容。")

        box.edit_modified(False)
        box.bind("<<Modified>>", edited)
        self.button("复制这段", copy_answer, strong=True)
        row = self._row()
        prev = self.button("上一条", lambda: navigate(-1), row=row)
        if not index:
            prev.configure(state="disabled")
        self.button("跳过", lambda: navigate(1, skip=True), row=row, plain=True)
        self.button("下一条" if index + 1 < count else "查看小结", lambda: navigate(1), row=row)

        def end_review():
            if not self.busy:
                remember()
                self.end_review()

        def compare():
            if not self.busy:
                remember()
                self.compare_sheet()

        row = self._row()
        if experience_rows(self.review):
            self.button("比对项目和实习", compare, row=row, plain=True)
        self.button("结束本次核对", end_review, row=row, plain=True)
        self.show()

    def review_summary(self):
        self.page("本次填写稿")
        confirmed = sum(item["status"] == "confirmed" for item in self.review)
        pending = [
            i
            for i, item in enumerate(self.review)
            if item["status"] != "confirmed" and not self.matches_draft(i)
        ]
        self.text(f"已复制 {confirmed} 条 · 待核对 {len(pending)} 条", big=True)
        if self.findings:
            same = sum(result.same for result in self.findings.values())
            self.text(f"与官网原文比对 {len(self.findings)} 条，文字一致 {same} 条。")
        self.text("请在官网粘贴、核对并自行提交。", muted=True)

        def revisit(index):
            self.position = index
            self.review_item()

        if pending:
            self.button("回到待核对项", lambda: revisit(pending[0]), strong=True)
        self.button("回看上一条", lambda: revisit(len(self.review) - 1))
        self.button("结束本次核对", self.close, strong=not pending)
        self.show()

    def end_review(self):
        self.page("结束本次核对", self.review_item)
        self.text("结束会清空本次填写稿。暂时离开可以点右上角收起。", muted=True)
        self.button("继续核对", self.review_item, strong=True)
        self.button("结束并清空", self.close)
        self.show()
