"""左边那一列牌组列表。

用自绘的行而不是 `ttk.Treeview`：Treeview 的行高、选中色、字体都能改，
但选中时那整条蓝色（`vista` 主题下还会带上系统高亮）跟这套配色冲突，
而且它不支持「整行做成一块圆角高亮」这种画法。一屏最多几十个牌组，
逐个画 Frame 的开销可以忽略。

所有尺寸都是设计像素，落笔前过 `theme.px()`。
"""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from typing import Callable, Optional

from core.project import DeckEntry

from . import anim, theme
from .widgets import RoundSurface, ScrollArea, bind_recursive

#: 相邻两行淡入的间隔。全列一起冒出来会显得很吵。
_ROW_STAGGER_MS = 26


class DeckRow(RoundSurface):
    """一行：标题 + 「N 张 · 时间」。选中/悬停时整行圆角高亮。

    早先这里是「直角 Frame + 左边一条 3px 竖线」表示选中，整块方方正正
    地压在白色面板上。改成圆角块之后，选中不再是竖线加底色，而是这一行
    自己变成一块浅蓝的圆角块——竖线在圆角里会露出一个尖角，所以去掉了。
    """

    def __init__(
        self,
        master: tk.Misc,
        entry: DeckEntry,
        fonts: dict[str, tkfont.Font],
        on_click: Callable[[], None],
        on_double_click: Callable[[], None],
    ) -> None:
        super().__init__(
            master,
            radius=theme.px(theme.RADIUS_S),
            background=theme.SURFACE,
            # 边框平时与底色同色，等于看不见；选中时才显出来。
            border=theme.SURFACE,
            border_width=1,
            autosize=False,
            parent_background=theme.SURFACE,
        )
        # 行高固定。`autosize=False` 时画布高度就是这里的请求高度，行不会
        # 因为标题换行而忽高忽低。
        self.canvas.configure(height=theme.px(theme.ROW_HEIGHT))

        self._entry = entry
        self._on_click = on_click
        self._on_double_click = on_double_click
        self._selected = False
        self._hover = False
        #: 当前底色（动画过程中的中间值）。选中/悬停前先用它画，
        #: 动画再把它推过去。
        self._fill_now = theme.SURFACE

        body = tk.Frame(self.inner, background=theme.SURFACE)
        body.pack(
            fill="both",
            expand=True,
            padx=(theme.px(12), theme.px(12)),
            pady=theme.px(5),
        )
        self._body = body

        self._title_label = tk.Label(
            body,
            text=entry.meta.title or entry.folder.name,
            background=theme.SURFACE,
            foreground=theme.TEXT,
            font=fonts["body_bold"],
            anchor="w",
            justify="left",
        )
        self._title_label.pack(fill="x")

        meta = self._meta_text(entry)
        self._meta_label = tk.Label(
            body,
            text=meta,
            background=theme.SURFACE,
            foreground=theme.MUTED,
            font=fonts["small"],
            anchor="w",
        )
        self._meta_label.pack(fill="x", pady=(theme.px(1), 0))

        bind_recursive(self, "<Enter>", self._on_enter)
        bind_recursive(self, "<Leave>", self._on_leave)
        bind_recursive(self, "<Button-1>", self._on_press)
        bind_recursive(self, "<Double-Button-1>", self._on_double)

    # -- 对外 ------------------------------------------------------------

    @property
    def entry(self) -> DeckEntry:
        return self._entry

    def set_selected(self, selected: bool) -> None:
        if selected == self._selected:
            return
        self._selected = selected
        self._repaint()

    def fade_in(self, delay_ms: int) -> None:
        """从「比底色略深」过渡到当前该有的颜色。

        用底色模拟淡入：Tk 的 Frame 不支持 alpha，而在这么小的一块上
        贴一层半透明遮罩又太贵。浅灰到本色之间过一下，观感上就是「落下」。

        目标色必须每帧现读 `_target()`，不能在开头存一份：`set_entries`
        先排好淡入、再调 `select`，等这里真正跑起来时选中态已经变了，
        存下来的旧目标会把刚点亮的那一行又涂回白底。
        """
        if anim.reduce_motion():
            return
        start = theme.BORDER

        def begin() -> None:
            if not self.winfo_exists():
                return

            def frame(t: float) -> None:
                target, border = self._target()
                self._apply(
                    anim.lerp_color(start, target, t),
                    anim.lerp_color(theme.SURFACE, border, t),
                )

            def done() -> None:
                # 别忘了同步 `_fill_now`：之后的悬停/选中动画是从它
                # 出发插值的，不同步的话下一次过渡会从旧的灰色跳一下。
                target, border = self._target()
                self._fill_now = target
                self._apply(target, border)

            self._apply(start, theme.SURFACE)
            anim.animate(self, 180, frame, on_done=done)

        self.after(delay_ms, begin)

    # -- 内部 ------------------------------------------------------------

    @staticmethod
    def _meta_text(entry: DeckEntry) -> str:
        stamp = entry.meta.updated_at.replace("T", " ")[:16] if entry.meta.updated_at else "—"
        return f"{entry.card_count} 张  ·  {stamp}"

    def _target(self) -> tuple[str, str]:
        """当前状态该有的 (底色, 边框色)。"""
        if self._selected:
            return theme.SELECTED, theme.ACCENT
        if self._hover:
            return theme.HOVER, theme.HOVER
        return theme.SURFACE, theme.SURFACE

    def _repaint(self) -> None:
        target, border = self._target()
        if target == self._fill_now or anim.reduce_motion():
            self._fill_now = target
            self._apply(target, border)
            return

        start = self._fill_now
        start_border = self._border

        def frame(t: float) -> None:
            self._apply(
                anim.lerp_color(start, target, t),
                anim.lerp_color(start_border, border, t),
            )

        def done() -> None:
            self._fill_now = target
            self._apply(target, border)

        anim.animate(self, 110, frame, on_done=done)

    def _apply(self, background: str, border: str) -> None:
        # 圆角块本身：底色铺在画布上，边框只在选中时才看得见。
        self.set_colors(background=background, border=border)
        for widget in (self._body, self._title_label, self._meta_label):
            widget.configure(background=background)
        self._title_label.configure(
            foreground=theme.ACCENT_DARK if self._selected else theme.TEXT
        )

    # -- 事件 ------------------------------------------------------------

    def _on_enter(self, _event: tk.Event) -> None:
        if self._selected:
            return
        self._hover = True
        self._repaint()

    def _on_leave(self, _event: tk.Event) -> None:
        if not self._hover:
            return
        self._hover = False
        self._repaint()

    def _on_press(self, _event: tk.Event) -> None:
        self._on_click()

    def _on_double(self, _event: tk.Event) -> None:
        # 双击也会先触发单击，所以选中已经发生过了；这里只补导出。
        self._on_double_click()


class DeckList(tk.Frame):
    """滚动区 + 若干 `DeckRow`。选中态由外面控制（`select`）。"""

    def __init__(
        self,
        master: tk.Misc,
        fonts: dict[str, tkfont.Font],
        on_select: Callable[[Optional[DeckEntry]], None],
        on_export: Callable[[DeckEntry], None],
    ) -> None:
        super().__init__(master, background=theme.SURFACE, highlightthickness=0, bd=0)

        self._fonts = fonts
        self._on_select = on_select
        self._on_export = on_export
        self._rows: dict[str, DeckRow] = {}
        self._selected: Optional[str] = None
        self._entries: list[DeckEntry] = []

        # 顶部小标题：让「这是一列牌组」这件事明确，也顺便把高度撑开一点
        head = tk.Frame(self, background=theme.SURFACE)
        head.pack(
            fill="x", padx=theme.px(14), pady=(theme.px(10), theme.px(6))
        )
        tk.Label(
            head,
            text="牌组",
            background=theme.SURFACE,
            foreground=theme.MUTED,
            font=fonts["small"],
            anchor="w",
        ).pack(side="left")
        self._count_label = tk.Label(
            head,
            text="",
            background=theme.SURFACE,
            foreground=theme.MUTED,
            font=fonts["small"],
        )
        self._count_label.pack(side="right")

        self._scroll = ScrollArea(self, background=theme.SURFACE)
        self._scroll.pack(fill="both", expand=True)

    # -- 对外 ------------------------------------------------------------

    def set_entries(self, entries: list[DeckEntry], keep: Optional[Path]) -> Optional[DeckEntry]:
        """重建列表，尽量保住原来选中的那个。返回最终选中的项。"""
        self._scroll.clear()
        self._rows.clear()
        self._entries = entries
        self._count_label.configure(text=f"{len(entries)} 个")

        for entry in entries:
            key = str(entry.folder)
            row = DeckRow(
                self._scroll.inner,
                entry,
                self._fonts,
                on_click=lambda k=key: self._click(k),
                on_double_click=lambda k=key: self._double(k),
            )
            # 圆角块之间要留缝，否则相邻两行的高亮会连成一片。
            row.pack(fill="x", padx=theme.px(6), pady=theme.px(2))
            self._rows[key] = row

        self._fade_in_rows()

        target: Optional[str] = None
        if keep is not None and str(keep) in self._rows:
            target = str(keep)
        elif entries:
            target = str(entries[0].folder)

        self.select(target)
        return self.selected_entry

    def select(self, key: Optional[str]) -> None:
        if key == self._selected:
            # 仍然要把回调走一遍：重建列表后外部需要重新载入文档
            self._on_select(self.selected_entry)
            return

        old = self._rows.get(self._selected or "")
        if old is not None:
            old.set_selected(False)

        self._selected = key
        new = self._rows.get(key or "")
        if new is not None:
            new.set_selected(True)

        self._on_select(self.selected_entry)

    @property
    def selected_entry(self) -> Optional[DeckEntry]:
        if self._selected is None:
            return None
        row = self._rows.get(self._selected)
        return row.entry if row is not None else None

    @property
    def count(self) -> int:
        return len(self._entries)

    # -- 事件 ------------------------------------------------------------

    def _fade_in_rows(self) -> None:
        """新建出来的行从浅到实「落」下来。

        列表是整块重建的（`set_entries`），重建后所有行同时出现会像刷了
        一下屏。让它们按顺序淡入，眼睛能跟上是「换了内容」而不是「闪了」。

        这里淡的不是透明度（Tk 的 Frame 没有 alpha），而是背景色：
        从比底色略深一点的灰过渡到本来的颜色。
        """
        if anim.reduce_motion():
            return
        for order, row in enumerate(self._rows.values()):
            row.fade_in(order * _ROW_STAGGER_MS)

    def _click(self, key: str) -> None:
        self.select(key)

    def _double(self, key: str) -> None:
        row = self._rows.get(key)
        if row is not None:
            self._on_export(row.entry)
