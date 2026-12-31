"""桌宠问答和本机日程。仅明确发送当前一句，收起保留，返回清除本次结果。"""

import tkinter as tk
from datetime import date, datetime
from urllib.parse import urlsplit

from app.pet_card import BLUE, FONT, INK, LIGHT, LINE, MUTED, RED, WHITE
from app.pet_query import PetQuery

LINKS = {
    "workbench": ("书桌首页", ""),
    "jobs": ("投递记录", "#jobs"),
    "interviews": ("面试日历", "#interviews"),
    "files": ("资料库", "#files"),
    "prep": ("备面笔记", "#prep"),
}
DAYS = (("今天", "today"), ("本周", "this_week"), ("下周", "next_week"))


class PetTalk:
    def __init__(self, panel):
        self.panel = panel
        self.query = PetQuery(panel.state)
        self.draft = tk.StringVar(master=panel.root)
        self.consent = None

    def reset(self):
        self.query.reset()

    def composer(self, parent):
        box = tk.Frame(parent, bg=WHITE)
        rule = tk.Frame(box, height=1, bg=INK)
        rule.pack(side="bottom", fill="x")
        for symbol, color, action in (("→", RED, self.ask), ("ⓘ", MUTED, self.settings)):
            tk.Button(
                box,
                command=action,
                text=symbol,
                font=("Segoe UI Symbol", -20 if symbol == "→" else -16),
                fg=color,
                activeforeground=BLUE,
                bg=WHITE,
                activebackground=LIGHT,
                relief="flat",
                bd=0,
                padx=4,
                pady=0,
                cursor="hand2",
            ).pack(side="right")
        entry = tk.Entry(
            box,
            textvariable=self.draft,
            width=1,
            bd=0,
            bg=WHITE,
            fg=INK,
            font=(FONT, -15),
            insertbackground=BLUE,
            selectbackground="#dce6f8",
            selectforeground=INK,
        )
        entry.pack(side="left", fill="x", expand=True, padx=(2, 0), ipady=4)
        hint = tk.Label(
            entry, text="想问点什么？", bg=WHITE, fg=MUTED, font=(FONT, -14), bd=0, cursor="xterm"
        )

        def blur(_):
            rule.configure(bg=INK)
            if not self.draft.get():
                hint.place(x=0, rely=0.5, anchor="w")

        def focus(_):
            hint.place_forget()
            rule.configure(bg=BLUE)
            if self.panel.frame == parent:
                self.panel._reveal(box)

        hint.bind("<Button-1>", lambda _: entry.focus_set())
        entry.bind("<FocusIn>", focus)
        entry.bind("<FocusOut>", blur)
        entry.bind("<Return>", lambda _: self.ask())
        box.bind("<Map>", lambda _: blur(None) if entry.focus_get() != entry else None)
        blur(None)
        return box

    def _open(self):
        p = self.panel
        if not p.talking:
            p.clear()
            p.talking = True
        return p

    def _link(self, tool):
        p = self.panel
        label, path = LINKS[tool]

        def open_tool():
            p.fold()
            p.host._workbench(path)

        p.button("打开" + label + " ↗", open_tool)

    def _end(self):
        p = self.panel
        self.composer(p.frame).pack(fill="x", pady=(9, 3))
        p.show()

    def settings(self):
        p = self._open()
        p.page("桌宠问答", p.home)
        profile = p.state.services.settings.view()["profile"]
        if profile:
            host = urlsplit(profile["base_url"]).netloc
            p.text(f"{profile['model']} · {host}", big=True)
            if (
                self.consent != (profile["revision"], host, profile["model"])
                or p.state.services.settings.agent_mode in {"ask", "local"}
            ):
                self.consent = None
            p.text("只发送你手动提交的这一句。每次最多调用一次，可能计费。")
            if self.consent:
                p.text("当前模型和地址已获本次服务授权。", bg=LIGHT)
                p.button("撤回授权", self.revoke)
            else:
                p.text("每次发送前都会请你核对。", muted=True)
        else:
            p.text("到书桌的模型设置中添加配置，即可直接提问。")
            self._link("workbench")
        p.text("点「查日程」直接在本机查看，不消耗模型额度。", muted=True)
        p.button("返回", p.home, strong=True)
        p.show()

    def revoke(self):
        self.consent = None
        self.query.cancel()
        self.settings()

    def ask(self):
        if self.panel.busy:
            return
        message = self.draft.get().strip()
        if not message:
            return
        p = self._open()
        if not p.state.services.settings.configured:
            self.settings()
            return
        p.run("核对本次提问", lambda: self.query.preview(message), self._confirm)

    def _confirm(self, offer):
        p = self.panel
        key = (offer.revision, offer.host, offer.model)
        allow_reuse = p.state.services.settings.agent_mode in {"auto", "custom"}
        if self.consent != key or not allow_reuse:
            self.consent = None
        if self.consent and not offer.repeated and not p.host.folded:
            self._send(offer)
            return
        p.page("再发一次？" if offer.repeated else "发送这句话？", p.home)
        if len(offer.message) > 100:
            p.entry("", offer.message, 4, True)
        else:
            p.text(offer.message, bg=LIGHT)
        p.text(f"{offer.model} · {offer.host}")
        p.text("只发这一句，最多调用 1 次，可能计费。", muted=True)
        if offer.repeated:
            p.text("相同内容已发起过请求，再发可能重复计费。", bg="#fff2eb")
        remember = tk.BooleanVar(master=p.frame, value=False)
        if allow_reuse and not self.consent and not offer.repeated:
            tk.Checkbutton(
                p.frame,
                text="本次服务内，同一模型和地址沿用授权",
                variable=remember,
                bg=WHITE,
                fg=INK,
                activebackground=LIGHT,
                font=(FONT, -13),
            ).pack(anchor="w", pady=(5, 0))
            p.text("仅限你手动发送，可在输入框旁的 ⓘ 撤回。", muted=True)

        def confirm():
            if remember.get() and p.state.services.settings.agent_mode in {"auto", "custom"}:
                self.consent = key
            self._send(offer)

        row = p._row()
        p.button("取消", p.home, row=row)
        p.button("仍要发送" if offer.repeated else "确认发送", confirm, strong=True, row=row)
        p.show()

    def _send(self, offer):
        p = self.panel
        p.page("正在回答")
        p.text("可以先收起，回来继续看。", muted=True)
        p.button("停止等待", self.stop, plain=True)
        p.show()

        def received(result):
            self.draft.set("")
            self.result(result)

        p.run("正在回答", lambda: self.query.send(offer), received, inline=True, spends=True)

    def stop(self):
        p = self.panel
        self.query.cancel()
        p.generation += 1
        p.busy = False
        p.note("已停止等待。发出的请求可能计费，请先核对用量。")

    def calendar(self, period, operation="list"):
        if self.panel.busy:
            return
        p = self._open()
        p.run("读取本机日程", lambda: self.query.calendar(period, operation), self.result)

    def _days(self):
        row = self.panel._row()
        for name, period in DAYS:
            self.panel.button(name, lambda day=period: self.calendar(day), row=row)

    def result(self, data):
        p = self.panel
        kind = data["kind"]
        if kind == "calendar":
            self._calendar_view(data)
        elif kind == "clarify":
            p.page("查日程", p.home)
            p.text(data["question"])
            self._days()
        elif kind == "navigate":
            p.page("前往书桌", p.home)
            self._link("workbench" if data["section"] == "home" else data["section"])
        else:
            p.page("桌宠回答", p.home)
            if len(data["reply"]) > 310 or data["reply"].count("\n") > 9:
                p.entry("", data["reply"], 12, True)
            else:
                p.text(data["reply"])
        self._end()

    def _calendar_view(self, data):
        p = self.panel
        start = date.fromisoformat(data["date"])
        period = f"{start.month} 月 {start.day} 日" + ("起一周" if data["week"] else "")
        p.page(period + " · 面试", p.home)
        self._days()
        rows = data["appointments"]
        if not rows:
            p.text("这段时间没有尚未开始的已约面试。", muted=True)
        elif data["focus_id"]:
            company = rows[0]["company"]
            if data["operation"] == "explain":
                p.text(f"{company}最早开场，可用的准备时间最短。", bg=LIGHT)
            else:
                p.text(f"按时间，建议先准备{company}。", bg=LIGHT)
                p.button("为什么先准备这家？", lambda: self.calendar(None, "explain"), plain=True)
        elif data["operation"] == "prioritize":
            p.text("最早的几场同时开始，无法只按时间选出一家。", bg=LIGHT)
        else:
            p.button("先准备哪家？", lambda: self.calendar(None, "prioritize"), plain=True)
        for item in rows:
            when = datetime.fromisoformat(item["start"])
            tk.Frame(p.frame, height=1, bg=LINE).pack(fill="x", pady=(5, 3))
            p.text(f"{when.month}/{when.day}  {when:%H:%M}    {item['company']}", big=True)
            p.text(" · ".join(filter(None, [item["title"], item["label"]])), muted=True)
        self._link("interviews")
