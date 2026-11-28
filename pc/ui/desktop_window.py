"""桌面复习卡窗口：常驻桌面的一张小卡片，到点自动换下一张。

这是需求 A 的 A1 路线 —— 纯 tkinter，不加任何依赖：

- `overrideredirect(True)`：去掉标题栏。没有系统边框，卡片才像「贴在桌面上」
  而不是「又一个窗口」。
- `-topmost`：压在其他窗口上面。这既是需求（要能随时瞟一眼），也是无奈：
  一个无边框窗口一旦被盖住，就没法从任务栏叫回来了。
- 无边框窗口在 Windows 上本来就不占任务栏，另外再声明一次 `-toolwindow`
  以保证「不进任务栏」这条，老版本 Tk 上偶尔会漏。

**不抢焦点**是这里最容易做错的一点：`overrideredirect` 的窗口在 Windows 上
本来就不会在显示时抢走前台焦点，但任何一次 `focus_force()` 都会前功尽弃。
所以这个文件里一次都没有调用它 —— 包括「换一张」之后。用户正在别处打字时
卡片悄悄换一张，不应该让输入框失去光标。

关闭行为与普通窗口不同：主窗口关掉之后它继续存在（`main_window.run()` 里把
主窗 withdraw 而不是销毁），只有右键菜单里的「退出」才真的结束进程。
"""

from __future__ import annotations

import math
import time
import tkinter as tk
from tkinter import font as tkfont
from typing import Callable, Optional

from core import desktop_state, rotation
from core import settings as settings_module

from . import anim, theme
from .widgets import round_rect

#: 卡片宽度（逻辑像素）。336 大约是一屏宽度的四分之一，放在角落不碍事，
#: 又够放下两三行中文题面而不频繁折行。
CARD_WIDTH = 336

#: 卡片内边距。
PADDING = 16

#: 定时器最长睡多久（秒）。
#:
#: 不能直接睡到「下一轮开始」：笔记本合盖休眠两小时再打开，`after` 的计时
#: 是按墙钟走的，醒来时可能已经过了好几个槽位。睡 60 秒再重新算一次，代价
#: 只是一分钟一次的空转，换来的是「休眠唤醒后最多一分钟就自动对上」。
MAX_SLEEP_SECONDS = 60.0

#: 拖动与点击的分界（像素）。手抖 1–2 像素不该被当成「点了想看答案」。
DRAG_THRESHOLD = 4


class DesktopCardWindow(tk.Toplevel):
    """桌面上的那张复习卡。

    `on_quit` 由入口传进来（真的结束进程）；`on_open_main` 用来把主窗口叫
    回来 —— 主窗关掉之后卡片是唯一还活着的界面，没有这个入口用户就只能
    去任务管理器结束进程。
    """

    def __init__(
        self,
        master: tk.Misc,
        fonts: dict[str, tkfont.Font],
        current: settings_module.Settings,
        *,
        on_quit: Optional[Callable[[], None]] = None,
        on_open_main: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(master)
        self._fonts = fonts
        self._settings = current
        self._on_quit = on_quit
        self._on_open_main = on_open_main

        self._pool: Optional[rotation.RotationPool] = None
        self._slot: Optional[rotation.RotationSlot] = None
        self._expanded = False
        self._timer: Optional[str] = None
        self._drag_origin: Optional[tuple[int, int, int, int]] = None
        self._drag_target: Optional[tuple[int, int]] = None
        self._dragged = False
        self._destroyed = False

        self._configure_window()
        self._build()
        self._bind_interactions()
        self._menu = self._build_menu()

        restored = self._restore_position()
        self.refresh()
        # 位置必须在渲染之后摆：渲染会算出窗口真实高度，先摆的话默认
        # 「贴右下角」会按一个还不存在的高度去算，卡片会露出屏幕外。
        if not restored:
            self._place_default()

    # ------------------------------------------------------------------
    # 窗口本身
    # ------------------------------------------------------------------

    def _configure_window(self) -> None:
        # 去标题栏。必须在窗口显示之前调用，之后再改会有一次可见的重绘。
        self.overrideredirect(True)
        try:
            # 不进任务栏、不抢焦点。部分 Tk 版本不认这两个属性，忽略即可。
            self.wm_attributes("-toolwindow", True)
        except tk.TclError:
            pass
        self._apply_topmost()

    def _apply_topmost(self) -> None:
        try:
            self.wm_attributes("-topmost", bool(self._settings.desktop_always_on_top))
        except tk.TclError:
            pass

    def _restore_position(self) -> bool:
        """把窗口摆回上次的位置。返回是否找到了可用位置。"""
        state = desktop_state.load_window_state()
        if not state.is_set():
            return False
        self.geometry(f"+{state.x}+{state.y}")
        # 记住的位置可能属于一块已经拔掉的显示器。摆完立刻检查，
        # 落在屏幕外就换回默认位置，否则用户会以为「卡片不见了」。
        self.after_idle(self._ensure_on_screen)
        return True

    def _place_default(self) -> None:
        """默认摆在右下角，留出任务栏的高度。"""
        self.update_idletasks()
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        width = self.winfo_width() or theme.px(CARD_WIDTH)
        height = self.winfo_height() or theme.px(160)
        x = max(0, screen_w - width - theme.px(32))
        y = max(0, screen_h - height - theme.px(96))
        self.geometry(f"+{x}+{y}")

    def _ensure_on_screen(self) -> None:
        if self._destroyed:
            return
        self.update_idletasks()
        x, y = self.winfo_x(), self.winfo_y()
        width, height = self.winfo_width(), self.winfo_height()
        screen_w, screen_h = self.winfo_screenwidth(), self.winfo_screenheight()

        # 至少要露出一块能抓到的面积，否则拖都拖不回来。
        visible_x = min(max(x, 0), max(0, screen_w - theme.px(80)))
        visible_y = min(max(y, 0), max(0, screen_h - theme.px(80)))
        if (visible_x, visible_y) != (x, y):
            self.geometry(f"+{visible_x}+{visible_y}")
        # 宽高超出屏幕时收一收（换了更小的分辨率）。
        if width > screen_w or height > screen_h:
            self._fit_size()

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------

    def _build(self) -> None:
        self.configure(background=theme.SHADOW)

        self._canvas = tk.Canvas(
            self,
            background=theme.SHADOW,
            highlightthickness=0,
            borderwidth=0,
            takefocus=False,
        )
        self._canvas.pack(fill="both", expand=True)

        # 内容放在一个 Frame 里，再挂到 Canvas 上 —— 这样既能画圆角背景，
        # 又不必用 Canvas 的文字项（那个换行和高度都很难算准）。
        self._content = tk.Frame(self._canvas, background=theme.SURFACE)
        self._content_item = self._canvas.create_window(
            theme.px(PADDING // 2),
            theme.px(PADDING // 2),
            anchor="nw",
            window=self._content,
        )

        inner_pad = theme.px(PADDING)
        wrap = theme.px(CARD_WIDTH - PADDING * 2 - 4)

        self._deck_label = tk.Label(
            self._content,
            text="",
            font=self._fonts["small"],
            foreground=theme.MUTED,
            background=theme.SURFACE,
            anchor="w",
            justify="left",
        )
        self._deck_label.pack(fill="x", padx=inner_pad, pady=(inner_pad, 0))

        self._question_label = tk.Label(
            self._content,
            text="",
            font=self._fonts["h2"],
            foreground=theme.TEXT,
            background=theme.SURFACE,
            anchor="w",
            justify="left",
            wraplength=wrap,
        )
        self._question_label.pack(fill="x", padx=inner_pad, pady=(theme.px(8), 0))

        self._answer_label = tk.Label(
            self._content,
            text="",
            font=self._fonts["body"],
            foreground=theme.TEXT_SOFT,
            background=theme.SURFACE,
            anchor="w",
            justify="left",
            wraplength=wrap,
        )

        self._rule = tk.Frame(self._content, background=theme.BORDER, height=1)
        self._rule.pack(fill="x", padx=inner_pad, pady=(theme.px(12), 0))

        footer = tk.Frame(self._content, background=theme.SURFACE)
        footer.pack(fill="x", padx=inner_pad, pady=(theme.px(8), inner_pad))

        self._foot_label = tk.Label(
            footer,
            text="",
            font=self._fonts["small"],
            foreground=theme.MUTED,
            background=theme.SURFACE,
            anchor="w",
        )
        self._foot_label.pack(side="left")

        self._hint_label = tk.Label(
            footer,
            text="",
            font=self._fonts["small"],
            foreground=theme.ACCENT,
            background=theme.SURFACE,
            anchor="e",
        )
        self._hint_label.pack(side="right")

    def _bind_interactions(self) -> None:
        """拖动 + 点击看答案 + 右键菜单，绑到所有子控件上。

        `bind_recursive` 是必须的：鼠标压在文字上时事件只会发给那个 Label，
        只绑 Toplevel 的话，点在题面上就拖不动。
        """
        for widget in (self, self._canvas, self._content):
            widget.bind("<Button-1>", self._on_press)
            widget.bind("<B1-Motion>", self._on_motion)
            widget.bind("<ButtonRelease-1>", self._on_release)
            widget.bind("<Button-3>", self._show_menu)

        for widget in (
            self._deck_label,
            self._question_label,
            self._answer_label,
            self._rule,
            self._foot_label,
            self._hint_label,
        ):
            widget.bind("<Button-1>", self._on_press)
            widget.bind("<B1-Motion>", self._on_motion)
            widget.bind("<ButtonRelease-1>", self._on_release)
            widget.bind("<Button-3>", self._show_menu)

    def _build_menu(self) -> tk.Menu:
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="换一张", command=self.advance)
        menu.add_command(label="重新读取卡片", command=self.refresh)
        menu.add_separator()
        menu.add_command(label="打开主窗口", command=self._open_main)
        menu.add_command(label="退出", command=self._quit)
        return menu

    def _show_menu(self, event: tk.Event) -> None:
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu.grab_release()

    # ------------------------------------------------------------------
    # 鼠标
    # ------------------------------------------------------------------

    def _on_press(self, event: tk.Event) -> None:
        self._drag_origin = (event.x_root, event.y_root, self.winfo_x(), self.winfo_y())
        self._drag_target = None
        self._dragged = False

    def _on_motion(self, event: tk.Event) -> None:
        if self._drag_origin is None:
            return
        origin_x, origin_y, window_x, window_y = self._drag_origin
        delta_x = event.x_root - origin_x
        delta_y = event.y_root - origin_y
        if abs(delta_x) > DRAG_THRESHOLD or abs(delta_y) > DRAG_THRESHOLD:
            self._dragged = True
        # 用绝对坐标算，而不是累加 event.x 的增量：鼠标瞬间移出窗口时
        # 增量会丢，累加的话卡片会跟不上手。
        target = (window_x + delta_x, window_y + delta_y)
        self._drag_target = target
        self.geometry(f"+{target[0]}+{target[1]}")

    def _on_release(self, event: tk.Event) -> None:
        was_dragging = self._dragged
        target = self._drag_target
        self._drag_origin = None
        self._drag_target = None
        self._dragged = False

        if was_dragging:
            # 拖动结束才写盘：拖动过程中每一帧都写一次会把磁盘刷爆。
            #
            # 位置取 `_drag_target` 而不是 `winfo_x()`：`wm geometry` 只是
            # 把请求交给窗口管理器，`winfo_x()` 要等它真的挪完才更新。鼠标
            # 一动就松手时，release 里立刻读 `winfo_x()` 拿到的还是旧坐标，
            # 记下来的位置和用户看到的差一截。
            if target is not None:
                desktop_state.save_window_state(
                    desktop_state.DesktopWindowState(x=target[0], y=target[1])
                )
            self._ensure_on_screen()
            return

        self._expanded = not self._expanded
        self._render()

    # ------------------------------------------------------------------
    # 内容
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """重新读牌组、重算当前该显示哪张。"""
        cards, signatures = desktop_state.collect_cards()
        self._pool = desktop_state.build_pool(
            cards=cards,
            interval_hours=self._settings.desktop_interval_hours,
            cards_per_slot=self._settings.desktop_cards_per_slot,
            signatures=signatures,
        )
        self._slot = None
        self._render()
        self._schedule()

    def advance(self) -> None:
        """手动跳到下一轮。

        做法是把 `manual_offset` 加一 —— 而不是「记住一个自己的计数器」：
        槽位号整体 +1，但时间网格不动，于是下一轮到来时仍然落在原来的
        边界上，手动翻页不会把整个节奏拖走。
        """
        if self._pool is None:
            return
        self._pool.manual_offset += 1
        self._expanded = bool(self._settings.desktop_show_answer)
        self._render()
        self._schedule()

    def apply_settings(self, current: settings_module.Settings) -> None:
        """设置窗口保存之后调用：间隔、张数、是否置顶都立刻生效。"""
        self._settings = current
        self._apply_topmost()
        if not current.desktop_enabled:
            self.hide()
            return
        self.refresh()
        self.show()

    def _render(self) -> None:
        if self._destroyed:
            return

        if self._pool is None or not self._pool.cards:
            self._render_empty()
            return

        now = time.time()
        current = rotation.slot_at(now, self._pool)
        if current is None:
            self._render_empty()
            return

        # 换了槽位才重置展开状态；同一张卡重绘（比如拖动结束）不该把
        # 用户刚展开的答案收回去。
        if self._slot is None or current.index != self._slot.index:
            self._expanded = bool(self._settings.desktop_show_answer)
        self._slot = current

        card = current.cards[0]
        meta = card.deck_title
        if card.source_page:
            meta = f"《{card.deck_title}》 · 第 {card.source_page} 页"
        else:
            meta = f"《{card.deck_title}》"
        if len(current.cards) > 1:
            meta += f" · 本轮 {len(current.cards)} 张"
        self._deck_label.configure(text=meta)
        self._question_label.configure(text=card.question)

        if self._expanded and card.answer:
            self._answer_label.configure(text=card.answer)
            self._hint_label.configure(text="点一下收起")
            if not self._answer_label.winfo_ismapped():
                self._answer_label.pack(
                    fill="x",
                    padx=theme.px(PADDING),
                    pady=(theme.px(10), 0),
                    after=self._question_label,
                )
        else:
            self._answer_label.pack_forget()
            self._hint_label.configure(text="点一下看答案")

        self._foot_label.configure(text=_format_remaining(rotation.seconds_remaining(now, self._pool)))
        self._resize()

    def _render_empty(self) -> None:
        self._deck_label.configure(text="桌面复习卡")
        self._question_label.configure(text="还没有可轮换的卡片。")
        self._answer_label.pack_forget()
        self._foot_label.configure(text="打开主窗口新建一个牌组，这里就会有内容。")
        self._hint_label.configure(text="")
        self._resize()

    def _resize(self) -> None:
        """按内容算窗口尺寸，并让圆角背景刚好裹住它。"""
        self.update_idletasks()
        content_w = theme.px(CARD_WIDTH)
        content_h = self._content.winfo_reqheight()
        offset = theme.px(PADDING // 2)

        # 内容必须比圆角背景再往里缩一点，否则那个矩形 Frame 会把四个圆角
        # 盖住，看上去还是直角。设半径 r，弧心在 (r, r)，Frame 的方角在
        # (inset, inset)；要落进弧内就得 `(r - inset) * √2 ≤ r`，即
        # `inset ≥ r * (1 - 1/√2) ≈ 0.293r`，再加边框宽度。
        radius = theme.px(theme.RADIUS_M)
        inset = int(math.ceil(radius * (1 - 1 / math.sqrt(2)))) + 1

        width = content_w + (offset + inset) * 2
        height = content_h + (offset + inset) * 2

        self._canvas.configure(width=width, height=height)
        self._canvas.coords(self._content_item, offset + inset, offset + inset)
        self._canvas.itemconfigure(self._content_item, width=content_w)

        self.geometry(f"{width}x{height}+{self.winfo_x()}+{self.winfo_y()}")
        self._redraw_background(width, height, offset)

    def _redraw_background(self, width: int, height: int, offset: int) -> None:
        self._canvas.delete("card-bg")
        radius = theme.px(theme.RADIUS_M)
        # 描边以路径为中心向两侧各扩半像素。路径压在画布边界上时外侧那半会
        # 被裁掉，四条边里只有上边看着完整、下边成一条虚线，所以让开半像素。
        edge = 0.5
        # 一圈浅灰描边当阴影：Tk 没有半透明，`-alpha` 会把整个窗口（含文字）
        # 一起变淡，所以只能用「比背景略深一点的边」暗示层次。
        round_rect(
            self._canvas,
            offset + edge,
            offset + edge,
            width - offset - edge,
            height - offset - edge,
            radius,
            fill=theme.SURFACE,
            outline=theme.BORDER_STRONG,
            width=1,
            tags="card-bg",
        )
        self._canvas.tag_lower("card-bg")

    def _fit_size(self) -> None:
        self._resize()

    # ------------------------------------------------------------------
    # 定时
    # ------------------------------------------------------------------

    def _schedule(self) -> None:
        if self._destroyed:
            return
        if self._timer is not None:
            try:
                self.after_cancel(self._timer)
            except tk.TclError:
                pass
            self._timer = None

        if self._pool is None or not self._pool.cards:
            return

        remaining = rotation.seconds_remaining(time.time(), self._pool)
        wait = min(max(1.0, remaining), MAX_SLEEP_SECONDS)
        self._timer = self.after(int(wait * 1000), self._tick)

    def _tick(self) -> None:
        self._timer = None
        if self._destroyed:
            return

        now = time.time()
        current = rotation.slot_at(now, self._pool) if self._pool else None
        changed = current is None or self._slot is None or current.index != self._slot.index

        if changed:
            # 换卡时重新读一遍牌组：用户可能刚新建/删除了牌组。轮换间隔
            # 至少 15 分钟，这个代价可以忽略。
            self.refresh()
        else:
            self._foot_label.configure(text=_format_remaining(rotation.seconds_remaining(now, self._pool)))
            self._schedule()

    # ------------------------------------------------------------------
    # 显示 / 隐藏 / 关闭
    # ------------------------------------------------------------------

    def show(self) -> None:
        if self._destroyed:
            return
        self.deiconify()
        self.lift()

    def hide(self) -> None:
        if self._destroyed:
            return
        self.withdraw()

    def _open_main(self) -> None:
        if self._on_open_main is not None:
            self._on_open_main()

    def _quit(self) -> None:
        """右键「退出」：边下沉边淡出，然后真的结束。

        `_on_quit` 通常是 `root.destroy`，它会把整个进程连同这张卡一起收掉，
        所以要先等动画播完再交出去；否则窗口是「啪」地一下没了。
        """
        if self._destroyed:
            return
        if self._on_quit is not None:
            anim.slide_fade_out(self, self._on_quit)
        else:
            anim.slide_fade_out(self, self.destroy)

    def destroy(self) -> None:  # noqa: D401 - 覆盖 tkinter 的方法
        if self._destroyed:
            return
        self._destroyed = True
        if self._timer is not None:
            try:
                self.after_cancel(self._timer)
            except tk.TclError:
                pass
            self._timer = None
        super().destroy()


def _format_remaining(seconds: float) -> str:
    """把「还有多少秒」说成人话。"""
    if seconds <= 1:
        return "正在换下一张"
    minutes = int(seconds // 60)
    if minutes < 1:
        return "马上换下一张"
    if minutes < 60:
        return f"{minutes} 分钟后换下一张"
    hours, rest = divmod(minutes, 60)
    if rest:
        return f"{hours} 小时 {rest} 分钟后换下一张"
    return f"{hours} 小时后换下一张"


__all__ = ["DesktopCardWindow", "CARD_WIDTH"]
