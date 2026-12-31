"""Windows launcher. The server owns the UI thread and pumps Tk through update()."""

import ctypes
import tkinter as tk
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

from app.pet_card import BLUE, EDGE, FONT, HOVER, INK, LINE, MUTED, RED, WHITE, PetCard
from app.pet_talk import LINKS, PetTalk

_SIZE, _WIDTH, _HEIGHT = 68, 308, 338
_MENU = (
    "workbench",
    "schedule",
    "close",
    "jobs",
    "interviews",
    "files",
    "prep",
    "pair",
    "save",
    "help",
    "progress",
)
_KEY = "#010203"  # Win32 color key. Transparent pixels pass mouse input through.
_Area = tuple[int, int, int, int]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("monitor", wintypes.RECT),
        ("work", wintypes.RECT),
        ("flags", wintypes.DWORD),
    ]


def _work_area(x: int, y: int) -> _Area:
    """Use the nearest monitor, excluding its taskbar, also for negative coordinates."""
    user32 = ctypes.windll.user32
    lookup = user32.MonitorFromPoint
    lookup.argtypes = (wintypes.POINT, wintypes.DWORD)
    lookup.restype = wintypes.HMONITOR
    monitor = lookup(wintypes.POINT(x, y), 2)  # MONITOR_DEFAULTTONEAREST
    info = _MonitorInfo()
    info.size = ctypes.sizeof(info)
    if not user32.GetMonitorInfoW(wintypes.HMONITOR(monitor), ctypes.byref(info)):
        raise ctypes.WinError()
    rect = info.work
    return rect.left, rect.top, rect.right, rect.bottom


def _clamp(x: int, y: int, width: int, height: int, area: _Area) -> tuple[int, int]:
    left, top, right, bottom = area
    return max(left, min(x, right - width)), max(top, min(y, bottom - height))


def _placement(x: int, y: int, height: int, area: _Area, width: int = _WIDTH) -> tuple[int, int]:
    left, top, right, bottom = area
    gap = 8
    if y - height - gap >= top:
        return _clamp(x + _SIZE - width, y - gap - height, width, height, area)
    if y + _SIZE + gap + height <= bottom:
        return _clamp(x + _SIZE - width, y + _SIZE + gap, width, height, area)
    side = x - gap - width if x - left > right - x - _SIZE else x + _SIZE + gap
    return _clamp(side, y, width, height, area)


def _round_box(c: tk.Canvas, x: int, y: int, w: int, h: int, radius: int, **style):
    r = radius
    return c.create_polygon(
        x + r,
        y,
        x + w - r,
        y,
        x + w,
        y,
        x + w,
        y + r,
        x + w,
        y + h - r,
        x + w,
        y + h,
        x + w - r,
        y + h,
        x + r,
        y + h,
        x,
        y + h,
        x,
        y + h - r,
        x,
        y + r,
        x,
        y,
        smooth=True,
        **style,
    )


class DesktopPet:
    def __init__(self, state, open_workbench: Callable[[str], None]):
        self._state = state
        self._workbench = open_workbench
        self._closed = self._expanded = self._dragged = False
        self.folded = False
        self._root = root = tk.Tk()
        root.withdraw()
        try:
            root.title("InterviewGo")
            root.overrideredirect(True)
            root.configure(bg=_KEY)
            root.attributes("-toolwindow", True, "-topmost", True, "-transparentcolor", _KEY)
            assets = Path(__file__).with_name("assets")
            self._image = tk.PhotoImage(master=root, file=str(assets / "desk-cat.png"))
            strip = tk.PhotoImage(master=root, file=str(assets / "desk-tools.png"))
            self._icons = {}
            for i, tool in enumerate(("jobs", "interviews", "files", "prep")):
                icon = tk.PhotoImage(master=root)
                root.tk.call(str(icon), "copy", str(strip), "-from", i * 40, 0, i * 40 + 40, 36)
                self._icons[tool] = icon
            self._pet = tk.Label(
                root, image=self._image, bg=_KEY, bd=0, highlightthickness=0, cursor="hand2"
            )
            self._pet.bind("<ButtonPress-1>", self._press)
            self._pet.bind("<B1-Motion>", self._drag)
            self._pet.bind("<ButtonRelease-1>", self._release)
            self._badge = tk.Canvas(root, bg=_KEY, highlightthickness=0, cursor="hand2")
            self._badge.bind("<ButtonRelease-1>", lambda _: self._show(True))
            self._card = tk.Canvas(root, bg=_KEY, bd=0, highlightthickness=0)
            self._panel = PetCard(self, state)
            self._talk = PetTalk(self._panel)
            self._composer = self._talk.composer(self._card)
            self._online = None
            self._focus = self._hovered = None
            for tag in _MENU:
                self._card.tag_bind(tag, "<ButtonRelease-1>", lambda e, t=tag: self._click(e, t))
                self._card.tag_bind(tag, "<Enter>", lambda _, t=tag: self._hover(t, True))
                self._card.tag_bind(tag, "<Leave>", lambda _, t=tag: self._hover(t, False))
            self._card.bind("<FocusIn>", lambda _: self._move_focus(0))
            self._card.bind("<FocusOut>", lambda _: self._focus_item(None))
            for key, step in (("Up", -1), ("Down", 1), ("Left", -1), ("Right", 1)):
                self._card.bind("<" + key + ">", lambda _, n=step: self._move_focus(n))
            for key in ("Return", "space"):
                self._card.bind("<" + key + ">", self._activate_focus)
            root.bind("<Escape>", lambda _: self._show(False))
            root.protocol("WM_DELETE_WINDOW", lambda: self._show(False))
            area = _work_area(0, 0)
            self._x, self._y = _clamp(area[2] - 100, area[3] - 148, _SIZE, _SIZE, area)
            self._show(False)
            root.deiconify()
        except Exception:
            root.destroy()
            raise

    def _press(self, event: tk.Event) -> None:
        self._start = event.x_root, event.y_root, self._x, self._y
        self._dragged = False

    def _drag(self, event: tk.Event) -> None:
        start_x, start_y, x, y = self._start
        dx, dy = event.x_root - start_x, event.y_root - start_y
        if not self._dragged and max(abs(dx), abs(dy)) < 5:
            return
        self._dragged = True
        area = _work_area(event.x_root, event.y_root)
        self._x, self._y = _clamp(x + dx, y + dy, _SIZE, _SIZE, area)
        self._show(False)

    def _release(self, event: tk.Event) -> None:
        if not self._dragged:
            self._show(not self._expanded)

    def _show(self, expanded: bool, *, discard: bool = False) -> None:
        # 窗口的可见性与任务生命周期分开。拖动、Esc 及点击桌宠不撤销请求或销毁编辑框。
        if not discard and self._panel.resumable and self._panel.frame:
            self.folded = not expanded
            if expanded:
                self._panel.reveal()
            else:
                self._place(False, _WIDTH, _HEIGHT)
            return
        self.folded = False
        self._panel.clear()
        if expanded:
            if self._state.pairing.pending():
                self._panel.connection()
                return
            self._draw()
        self._place(expanded, _WIDTH, _HEIGHT)

    def _place(self, expanded: bool, width: int, h: int) -> None:
        if self.folded:
            expanded = False
        self._expanded = expanded
        x, y = self._x, self._y
        left, top, right, bottom = x, y, x + _SIZE, y + _SIZE
        if expanded:
            area = _work_area(x + _SIZE // 2, y + _SIZE // 2)
            h = min(h, area[3] - area[1])
            # 竖屏或小工作区两侧放不下时缩短可视区，通过滚轮访问余下内容。
            if max(x - area[0], area[2] - x - _SIZE) < width + 8:
                h = min(h, max(y - area[1], area[3] - y - _SIZE) - 8)
            h = max(1, h)
            cx, cy = _placement(x, y, h, area, width)
            left, top = min(x, cx), min(y, cy)
            right, bottom = max(right, cx + width), max(bottom, cy + h)
            self._card.place(x=cx - left, y=cy - top, width=width, height=h)
        elif self._card.winfo_manager():
            self._card.place_forget()
        self._root.geometry(f"{right - left}x{bottom - top}+{left}+{top}")
        self._pet.place(x=x - left, y=y - top, width=_SIZE, height=_SIZE)
        if self.folded:
            self._badge.delete("all")
            self._badge.create_oval(1, 1, 19, 19, fill=BLUE, outline=WHITE)
            self._badge.create_text(
                10,
                9,
                text="…" if self._panel.busy else "›",
                fill=WHITE,
                font=("Segoe UI", -14, "bold"),
            )
            self._badge.place(x=x - left + 48, y=y - top, width=20, height=20)
            tk.Misc.lift(self._badge)  # Canvas.lift 提升的是图形，这里提升角标控件。
        else:
            self._badge.place_forget()

    def _click(self, event: tk.Event, action: str) -> None:
        bounds = self._card.bbox(action)
        if not bounds:
            return
        left, top, right, bottom = bounds
        y = self._card.canvasy(event.y)
        if not (left <= event.x <= right and top <= y <= bottom):
            return
        self._activate(action)

    def _activate(self, action: str):
        if action in LINKS:
            self._show(False)
            self._workbench(LINKS[action][1])
        elif action == "schedule":
            self._talk.calendar("this_week")
        elif action == "close":
            self._show(False)
        elif action == "pair":
            self._panel.connection()
        elif action in {"save", "help", "progress"}:
            self._panel.begin(action)

    def _draw(self) -> None:
        c = self._card
        c.delete("all")
        self._hovered = self._focus = None
        c.configure(
            scrollregion=(0, 0, _WIDTH, _HEIGHT), yscrollincrement=8, cursor="", takefocus=True
        )
        _round_box(c, 5, 7, _WIDTH - 10, _HEIGHT - 8, 11, fill="#f6f4ef", outline=EDGE)
        _round_box(c, 1, 1, _WIDTH - 2, _HEIGHT - 6, 11, fill=WHITE, outline=EDGE)
        c.create_polygon(17, 1, 27, 1, 27, 21, 22, 17, 17, 21, fill=RED)
        self._button("workbench", 34, 8, 112, 30)
        c.create_text(
            41,
            22,
            text="我的书桌 ↗",
            anchor="w",
            font=(FONT, -15, "bold"),
            fill=INK,
            tags="workbench",
        )
        self._button("schedule", 189, 8, 70, 30)
        c.create_text(224, 22, text="查日程", font=(FONT, -13), fill=INK, tags="schedule")
        self._button("close", 267, 8, 29, 30)
        c.create_text(281, 21, text="×", font=("Segoe UI", -20), fill=MUTED, tags="close")
        c.create_window(16, 40, window=self._composer, width=_WIDTH - 32, height=41, anchor="nw")
        for i, (tool, icon) in enumerate(self._icons.items()):
            x = 49 + 70 * i
            self._button(tool, x - 34, 93, 68, 67)
            c.create_image(x, 115, image=icon, tags=tool)
            c.create_text(x, 146, text=LINKS[tool][0], fill=INK, font=(FONT, -13), tags=tool)
        c.create_line(17, 168, _WIDTH - 17, 168, fill=LINE)
        c.create_text(19, 190, text="网页辅助", font=(FONT, -13, "bold"), anchor="w", fill=INK)
        self._button("pair", 143, 176, 154, 28)
        c.create_oval(154, 187, 160, 193, outline="", tags=("pair", "connection-dot"))
        c.create_text(
            167,
            190,
            text="",
            font=(FONT, -12),
            anchor="w",
            fill=MUTED,
            tags=("pair", "connection-text"),
        )
        c.create_line(243, 184, 243, 196, fill=EDGE, tags="pair")
        c.create_text(
            267,
            190,
            text="",
            font=(FONT, -12, "bold"),
            fill=INK,
            tags=("pair", "connection-action"),
        )
        self._online = None
        self._status()
        for i, (action, label) in enumerate(
            (("save", "收藏岗位"), ("help", "填表辅助"), ("progress", "记录投递进度"))
        ):
            y = 225 + 39 * i
            self._button(action, 11, y - 18, _WIDTH - 22, 36)
            self._web_icon(action, y)
            c.create_text(55, y, text=label, anchor="w", font=(FONT, -14), fill=INK, tags=action)
            c.create_line(278, y - 4, 282, y, 278, y + 4, fill="#a9a298", tags=action)

    def _web_icon(self, action, y):
        """与上方四件文具对应的书签、铅笔和勾选单。图形也属于整行热区。"""
        c = self._card
        if action == "save":
            c.create_polygon(
                24,
                y - 9,
                39,
                y - 9,
                39,
                y + 10,
                32,
                y + 5,
                24,
                y + 10,
                fill="#ec8062",
                outline="#b85640",
                tags=action,
            )
            c.create_line(28, y - 5, 35, y - 5, fill="#fff7e9", width=2, tags=action)
        elif action == "help":
            c.create_line(23, y + 9, 41, y + 9, fill="#afa38a", tags=action)
            c.create_polygon(
                24,
                y + 6,
                26,
                y,
                37,
                y - 11,
                42,
                y - 6,
                31,
                y + 5,
                fill="#ffd078",
                outline="#aa7927",
                tags=action,
            )
            c.create_line(34, y - 8, 39, y - 3, fill=WHITE, width=2, tags=action)
            c.create_polygon(
                24, y + 6, 26, y, 31, y + 5, fill="#fff3d7", outline="#aa7927", tags=action
            )
            c.create_line(24, y + 6, 26, y + 4, fill="#624929", width=2, tags=action)
        else:
            _round_box(c, 23, y - 9, 17, 19, 4, fill="#e0e9f4", outline="#7189a4", tags=action)
            _round_box(c, 27, y - 11, 9, 5, 2, fill="#819ab7", tags=action)
            c.create_line(
                27,
                y,
                30,
                y + 3,
                36,
                y - 3,
                width=2,
                fill=BLUE,
                capstyle="round",
                joinstyle="round",
                tags=action,
            )

    def _status(self):
        online = self._state.desktop.connected()
        if self._online != online:
            self._online = online
            self._card.itemconfigure("connection-dot", fill=BLUE if online else "#b6b0a4")
            self._card.itemconfigure(
                "connection-text", text="浏览器已连接" if online else "浏览器未连接"
            )
            self._card.itemconfigure("connection-action", text="管理" if online else "连接")

    def _button(self, tag, x, y, w, h):
        _round_box(self._card, x, y, w, h, 8, fill=WHITE, tags=(tag, tag + "-box"))

    def _paint(self, action):
        if action:
            focused = action == self._focus
            self._card.itemconfigure(
                action + "-box",
                fill=HOVER if focused or action == self._hovered else WHITE,
                outline=BLUE if focused else "",
            )

    def _hover(self, action: str, active: bool) -> None:
        self._hovered = action if active else None
        self._card.configure(cursor="hand2" if active else "")
        self._paint(action)

    def _focus_item(self, action):
        previous, self._focus = self._focus, action
        self._paint(previous)
        self._paint(action)

    def _move_focus(self, step):
        if not self._expanded or self._panel.frame:
            return
        i = _MENU.index(self._focus) if self._focus else 0
        action = _MENU[(i + step) % len(_MENU)]
        self._focus_item(action)
        c = self._card
        _, top, _, bottom = c.bbox(action)
        if top < c.canvasy(0) or bottom > c.canvasy(c.winfo_height()):
            c.yview_moveto(max(0, top - 8) / _HEIGHT)
        return "break"

    def _activate_focus(self, _):
        if self._expanded and not self._panel.frame and self._focus:
            self._activate(self._focus)
        return "break"

    def update(self) -> None:
        if not self._closed:
            self._root.update()
            self._panel.tick()
            if self._expanded and not self._panel.frame:
                self._status()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._panel.clear()
            # 在 Tk 线程释放图像，避免引用环在其他工作线程回收时触发 Tcl 调用。
            self._pet.configure(image="")
            self._image = None
            self._icons.clear()
            self._composer = self._talk = None
            self._root.destroy()
            self._panel.host = None
            self._panel.root = self._panel.canvas = None
            self._root = self._pet = self._card = self._badge = None
