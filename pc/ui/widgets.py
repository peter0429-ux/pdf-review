"""自绘的小控件。

ttk 在 Windows 上只有 `vista` 一套像样的主题，而它把背景色、边框、圆角
全锁死了——改 style 也不生效（试过，`vista` 会覆盖回去）。想要圆角按钮、
卡片行、标签胶囊这类形状，只能自己用 Canvas 画。

这个文件里都是「画出来」的控件，没有业务含义。它们对外只暴露很少的方法，
免得把 Tk 的细节漏到界面代码里。

尺寸一律是「100% 屏幕下的设计像素」，真正落笔前过一遍 `theme.px()`。
构造函数里的高度/尺寸参数默认值不能写成 `theme.px(34)`——默认参数在
import 时就求值了，那时候还没量过屏幕。
"""

from __future__ import annotations

import math
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk
from typing import Callable, Optional

from . import anim, theme


def round_rect(
    canvas: tk.Canvas,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    radius: float,
    **kwargs: object,
) -> int:
    """在 Canvas 上画一个圆角矩形，返回 item id。

    Tk 没有原生圆角矩形。这里按圆弧采样顶点、再用 `smooth=False` 的多边形
    连起来——顶点直接落在圆弧上，四条边的位置由 `x1/y1/x2/y2` 决定，不会
    因为样条逼近而各边偏一点。

    注意：**贴边画时四条边不一定都看得见**。描边是以路径为中心向两侧各扩
    `width / 2` 的，路径落在画布最后一行的边界上时，外侧那一半会被裁掉，
    截图里就成了一条虚线。所以调用方要把矩形往里让开至少半个像素（见
    `RoundSurface._redraw` 的 `edge`），这不是本函数的职责。

    半径给到超过半宽时会被夹住，不会画歪。
    """
    r = max(0.0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    if r < 0.5:
        return canvas.create_polygon(
            [x1, y1, x2, y1, x2, y2, x1, y2], smooth=False, **kwargs
        )

    # 采样密度跟着半径走：半径大时格子宽，弧线上稀了会看出折角。
    steps = max(3, int(math.ceil(r / 2)))
    points: list[float] = []
    # 顺时针走一圈，四个角的圆心与起止角度（y 轴朝下，-90° 是正上方）
    for center_x, center_y, start, end in (
        (x2 - r, y1 + r, -90.0, 0.0),
        (x2 - r, y2 - r, 0.0, 90.0),
        (x1 + r, y2 - r, 90.0, 180.0),
        (x1 + r, y1 + r, 180.0, 270.0),
    ):
        for index in range(steps + 1):
            angle = math.radians(start + (end - start) * index / steps)
            points.append(center_x + r * math.cos(angle))
            points.append(center_y + r * math.sin(angle))
    return canvas.create_polygon(points, smooth=False, **kwargs)


def bind_recursive(widget: tk.Misc, sequence: str, callback: Callable) -> None:
    """把事件绑到 widget 和它所有子控件上。

    Tk 里事件先给最深的那个控件。一行卡片由好几个 Label 拼成，只绑外层
    的话鼠标压在文字上就收不到 Enter/Leave，悬停效果会一闪一闪。
    """
    widget.bind(sequence, callback)
    for child in widget.winfo_children():
        bind_recursive(child, sequence, callback)


class RoundSurface(tk.Frame):
    """圆角容器：画一圈圆角底，内容放 `.inner` 里。

    替代早先「外层 Frame 当边框色、内层 Frame 当白底」的两层直角结构。
    对外接口与它一致（`.inner` 是内容容器），所以调用点基本不用改。

    为什么用 Canvas：`tk.Frame` 画不出圆角，`ttk` 在 Windows 上又把外观
    锁死。Canvas 上画一个圆角多边形，再用 `create_window` 把普通 Frame
    摆进去承载真实控件——控件仍然是普通 Frame，pack、事件、字体都照常。

    两个必须自己处理的地方：

    1. **Canvas 不会跟着内容长高。** `create_window` 摆进去的 Frame 超出
       画布就被裁掉。`autosize=True` 时关掉几何传播，自己把内层的请求尺寸
       回写给外框。
    2. **画布被父容器拉大时要喂回内层。** 面板在 `PanedWindow` 里，尺寸
       由分隔条决定；不反向同步的话白底只画在左上角一小块。

    圆角外面那圈露出的是父容器的底色，所以 `parent_background` 要跟父容器
    一致，否则四角会露出白色小方块。

    **内容要缩进多少**：Tk 不会裁剪子控件，内层那个 Frame 是矩形的。只要
    它的方角落在弧线外侧，就会盖住弧线，看起来还是直角——这是圆角化最容
    易踩的坑。方角要落进弧线里，从画布边缘算起至少得缩
    `r * (1 - 1/√2) ≈ 0.293r`（再加上边框宽度的一半），`_corner_inset()`
    算的就是这个值。内层底色与圆角底同色，所以缩进去以后看不出接缝。

    Canvas 建出来时必须给一个很小的初始尺寸：Tk 的默认画布是 378x265，
    几何传播开着的话整个控件一上来就要求这么大，把它放进一行里会把别的
    控件挤没。
    """

    def __init__(
        self,
        master: tk.Misc,
        *,
        radius: Optional[int] = None,
        background: str = theme.SURFACE,
        border: str = theme.BORDER,
        border_width: int = 1,
        autosize: bool = False,
        parent_background: str = theme.BG,
    ) -> None:
        super().__init__(
            master, background=parent_background, highlightthickness=0, bd=0
        )
        self._radius = radius if radius is not None else theme.px(theme.RADIUS_L)
        self._fill = background
        self._border = border
        self._border_width = max(1, theme.px(border_width))
        self._autosize = autosize
        self._parent_background = parent_background
        self._fixed_height: Optional[int] = None
        self._last_height: Optional[int] = None
        self._last_size: Optional[tuple[int, int]] = None

        # 内层要缩到圆角弧线以内，否则它的方角会盖住弧线（见类文档）。
        # 这个量在画布建出来之前就要知道：画布的初始尺寸必须容得下内层，
        # 否则内层根本不会被映射（见下面的注释）。
        inset = self._corner_inset()

        self.canvas = tk.Canvas(
            self,
            # Tk 给 Canvas 的默认请求尺寸是 378x265，比这里任何一块内容都
            # 大得多。不压小的话，把控件放进一行里，父容器会按 378 宽去
            # 排，旁边的控件全被挤掉。
            #
            # 初始尺寸要**刚好容得下内层**（`inset * 2 + 2`）：画布小到放
            # 不下 `create_window` 摆进去的那个窗口时，Tk 根本不去映射它，
            # 内层永远停在 1x1，收不到 `<Configure>`，`autosize` 的高度回
            # 写就一直不触发——高度卡在初值上，再也长不高。留 2px 是为了
            # 避开 Tk 对「零尺寸窗口」的处理。
            width=inset * 2 + 2,
            height=inset * 2 + 2,
            background=parent_background,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack(fill="both", expand=True)

        self.inner = tk.Frame(self.canvas, background=background, highlightthickness=0, bd=0)
        self._window = self.canvas.create_window(
            inset, inset, anchor="nw", window=self.inner
        )

        self.canvas.bind("<Configure>", self._on_canvas_configure)
        if autosize:
            self.inner.bind("<Configure>", self._on_inner_configure)

    # -- 对外 ------------------------------------------------------------

    @property
    def border_color(self) -> str:
        """当前边框色。动画要从「现在的颜色」出发插值，得读得到。"""
        return self._border

    @property
    def fill_color(self) -> str:
        return self._fill

    def set_radius(self, radius: int) -> None:
        self._radius = radius
        # 半径变了，内层要缩进的量也跟着变，位置得挪。
        inset = self._corner_inset()
        self.canvas.coords(self._window, inset, inset)
        self._redraw()

    def set_colors(self, *, background: Optional[str] = None, border: Optional[str] = None) -> None:
        if background is not None:
            self._fill = background
            self.inner.configure(background=background)
        if border is not None:
            self._border = border
        self._redraw()

    def fit_content(self, *, height: Optional[int] = None) -> None:
        """按内层的请求尺寸定外框大小（不想被父容器拉伸时用）。

        画布的请求尺寸是 1x1，所以不显式给宽高的话它只会缩成一条。给
        `Stepper` 这种「宽度由内容定、高度写死」的控件用。
        """
        self.update_idletasks()
        inset = self._corner_inset()
        width = self.inner.winfo_reqwidth() + inset * 2
        if height is None:
            height = self.inner.winfo_reqheight() + inset * 2
        if (width, height) == self._last_size:
            return
        self._last_size = (width, height)
        self.canvas.configure(width=width, height=height)

    # -- 内部 ------------------------------------------------------------

    def _corner_inset(self) -> int:
        """内层 Frame 要从画布边缘缩进去多少。

        内层是矩形，方角落在弧线外侧就会盖住圆角。设圆角半径 r，弧心在
        `(r, r)`，方角在 `(inset, inset)`；要落进弧内就得
        `(r - inset) * √2 ≤ r`，即 `inset ≥ r * (1 - 1/√2) ≈ 0.293r`。
        再留出边框自身的宽度，否则边框会被内层压掉一半。
        """
        reach = self._radius * (1 - 1 / math.sqrt(2))
        return int(math.ceil(reach)) + self._border_width

    def _on_canvas_configure(self, event: tk.Event) -> None:
        inset = self._corner_inset()
        width = max(1, event.width - inset * 2)
        if self._autosize:
            # 高度由内容决定，这里只跟宽度；高度在 _on_inner_configure 里回写。
            self.canvas.coords(self._window, inset, inset)
            self.canvas.itemconfigure(self._window, width=width)
        else:
            height = max(1, event.height - inset * 2)
            self.canvas.coords(self._window, inset, inset)
            self.canvas.itemconfigure(self._window, width=width, height=height)
        self._redraw(event.width, event.height)

    def _on_inner_configure(self, _event: tk.Event) -> None:
        wanted = self.inner.winfo_reqheight() + self._corner_inset() * 2
        if wanted == self._last_height:
            return
        self._last_height = wanted
        self.canvas.configure(height=wanted)

    def _redraw(self, width: Optional[int] = None, height: Optional[int] = None) -> None:
        self.canvas.delete("_surface")
        w = width if width is not None else self.canvas.winfo_width()
        h = height if height is not None else self.canvas.winfo_height()
        if w <= 1 or h <= 1:
            return
        # 描边以路径为中心向两侧各扩 width/2。路径要是压在画布最后一行像素的
        # 边界上（比如 58 高、路径 y=57.5），外侧那一半就被裁掉，四条边里只有
        # 上边看着完整、下边成一条虚线。所以把路径往里让 half + 0.5：让出半个
        # 描边宽度，再落在一个像素的中心上（像素中心在 x.0 处）。
        edge = self._border_width / 2 + 0.5
        round_rect(
            self.canvas,
            edge,
            edge,
            w - edge,
            h - edge,
            self._radius,
            fill=self._fill,
            outline=self._border,
            width=self._border_width,
            tags="_surface",
        )
        self.canvas.tag_lower("_surface")


class RoundedEntry(tk.Frame):
    """圆角输入框：一圈圆角边框，里面是真的 `ttk.Entry`。

    为什么不自绘输入框：光标、选区、输入法候选窗、复制粘贴这些全要靠真正
    的 Entry，自己画一遍不可能画对。所以这里只负责外面那圈圆角——把
    Entry 自己的边框和底色都设成与圆角底一样的白，方形边角就看不见了；
    获得焦点时改的是外面那圈的边框色，于是焦点环也是圆的。
    """

    def __init__(
        self,
        master: tk.Misc,
        variable: tk.Variable,
        font: tkfont.Font,
        *,
        radius: Optional[int] = None,
        show: Optional[str] = None,
        state: Optional[str] = None,
        background: str = theme.SURFACE,
        parent_background: str = theme.SURFACE,
        padding: int = 9,
    ) -> None:
        super().__init__(
            master, background=parent_background, highlightthickness=0, bd=0
        )
        self.surface = RoundSurface(
            self,
            radius=radius if radius is not None else theme.px(theme.RADIUS_S),
            background=background,
            border=theme.BORDER_STRONG,
            border_width=1,
            autosize=True,
            parent_background=parent_background,
        )
        self.surface.pack(fill="x")

        self.entry = ttk.Entry(
            self.surface.inner,
            textvariable=variable,
            font=font,
            style="Field.TEntry",
        )
        self.entry.pack(
            fill="x",
            padx=theme.px(padding),
            pady=theme.px(5),
        )
        if show:
            self.entry.configure(show=show)
        if state:
            self.entry.configure(state=state)

        self.entry.bind("<FocusIn>", lambda _e: self._set_focused(True))
        self.entry.bind("<FocusOut>", lambda _e: self._set_focused(False))

    def _set_focused(self, focused: bool) -> None:
        if not self.surface.winfo_exists():
            return
        self.surface.set_colors(
            border=theme.ACCENT if focused else theme.BORDER_STRONG
        )

    #: 让调用点仍能像拿一个 Entry 那样用
    def focus_set(self) -> None:  # type: ignore[override]
        self.entry.focus_set()

    def select_range(self, start: int, end: int) -> None:
        self.entry.select_range(start, end)

    def configure_state(self, state: str) -> None:
        self.entry.configure(state=state)


class _StepButton(tk.Canvas):
    """步进器两端的 − / +。悬停时变成主色。"""

    def __init__(
        self,
        master: tk.Misc,
        glyph: str,
        font: tkfont.Font,
        command: Callable[[], None],
        background: str,
    ) -> None:
        size = theme.px(20)
        super().__init__(
            master,
            width=size,
            height=size,
            background=background,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self._glyph = glyph
        self._font = font
        self._command = command
        self._background = background
        self._hover = False
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", lambda _e: self._command())
        self.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    def _on_enter(self, _event: tk.Event) -> None:
        self._hover = True
        self._draw()

    def _on_leave(self, _event: tk.Event) -> None:
        self._hover = False
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        width = self.winfo_width() or theme.px(20)
        height = self.winfo_height() or theme.px(20)
        if width <= 1:
            return
        if self._hover:
            # 悬停时给一个浅底。用最小的那档圆角而不是「半径 = 半宽」的圆：
            # 圆形和输入框、按钮的圆角矩形是两套形状语言，并排放在一行里
            # 会显得加减号是贴上去的。
            round_rect(
                self,
                1,
                1,
                width - 1,
                height - 1,
                theme.px(theme.RADIUS_XS),
                fill=theme.ACCENT_SOFT,
                outline=theme.ACCENT_SOFT,
            )
        self.create_text(
            width / 2,
            height / 2,
            text=self._glyph,
            fill=theme.ACCENT if self._hover else theme.TEXT_SOFT,
            font=self._font,
        )


class Stepper(tk.Frame):
    """圆角数字步进器：− 值 +。

    替代 `ttk.Spinbox`。Spinbox 的两个箭头在 clam 主题下是两块方灰，
    跟这套界面不搭；而且它的上下箭头在 0.25 这种小数步长上会跳数。
    """

    def __init__(
        self,
        master: tk.Misc,
        value: float,
        *,
        minimum: float,
        maximum: float,
        font: tkfont.Font,
        step: float = 1.0,
        integer: bool = True,
        background: str = theme.SURFACE,
        parent_background: str = theme.SURFACE,
        on_change: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(
            master, background=parent_background, highlightthickness=0, bd=0
        )
        self._minimum = minimum
        self._maximum = maximum
        self._step = step
        self._integer = integer
        self._on_change = on_change
        self._value = self._clamp(value)

        self.surface = RoundSurface(
            self,
            radius=theme.px(theme.RADIUS_S),
            background=background,
            border=theme.BORDER_STRONG,
            border_width=1,
            autosize=False,
            parent_background=parent_background,
        )
        self.surface.pack()

        row = tk.Frame(self.surface.inner, background=background)
        row.pack(fill="both", expand=True, padx=theme.px(3))

        self._minus = _StepButton(
            row, "−", font, lambda: self._nudge(-1), background
        )
        self._minus.pack(side="left", pady=theme.px(1))

        # 位数按取值范围的字符宽度定，翻数字时框不会左右抖
        digits = max(len(self._format(minimum)), len(self._format(maximum))) + 1
        self._label = tk.Label(
            row,
            text=self._format(self._value),
            background=background,
            foreground=theme.TEXT,
            font=font,
            width=digits,
            anchor="center",
        )
        self._label.pack(side="left", expand=True, fill="x")

        self._plus = _StepButton(row, "+", font, lambda: self._nudge(1), background)
        self._plus.pack(side="right", pady=theme.px(1))

        # 宽度由内容定、高度写死。不调这一步的话画布的请求尺寸还是 1x1，
        # 整个控件会缩成一条。
        #
        # 高度用和按钮同一档（`BUTTON_HEIGHT`）。早先这里写的是 30px，比按钮
        # 矮 4px，设置窗口里步进器和旁边的「保存」「测试连接」并排时上下沿
        # 对不齐，看着像没做完。
        self.surface.fit_content(height=theme.px(theme.BUTTON_HEIGHT))

    # -- 对外 ------------------------------------------------------------

    def get(self) -> float:
        return self._value

    def set(self, value: float) -> None:
        clamped = self._clamp(value)
        if clamped == self._value:
            return
        self._value = clamped
        self._label.configure(text=self._format(self._value))
        if self._on_change is not None:
            self._on_change()

    # -- 内部 ------------------------------------------------------------

    def _format(self, value: float) -> str:
        if self._integer:
            return str(int(round(value)))
        return f"{value:g}"

    def _clamp(self, value: float) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = self._minimum
        number = max(self._minimum, min(self._maximum, number))
        if self._integer:
            return float(int(round(number)))
        # 按步长对齐，免得 0.30000000000000004 这种值显示出来
        steps = round((number - self._minimum) / self._step)
        return self._minimum + steps * self._step

    def _nudge(self, direction: int) -> None:
        self.set(self._value + direction * self._step)


class ProgressBar(tk.Canvas):
    """圆角进度条。`variable` 变了就重画。

    ttk.Progressbar 在 clam 下是一条方角的色块，宽度按整像素跳，在浅色
    面板上很像一块补丁。自绘之后两端是圆的，和按钮、面板是一套形状。
    """

    def __init__(
        self,
        master: tk.Misc,
        variable: tk.DoubleVar,
        *,
        height: Optional[int] = None,
        fill: str = theme.ACCENT,
        track: str = theme.BG,
        background: str = theme.SURFACE,
    ) -> None:
        self._height = height if height is not None else theme.px(8)
        super().__init__(
            master,
            height=self._height,
            background=background,
            highlightthickness=0,
            bd=0,
        )
        self._variable = variable
        self._fill = fill
        self._track = track
        self._trace = variable.trace_add("write", lambda *_: self._draw())
        self.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        width = self.winfo_width()
        height = self.winfo_height() or self._height
        if width <= 1 or height <= 1:
            return
        radius = height / 2
        round_rect(
            self, 0, 0, width, height, radius, fill=self._track, outline=self._track
        )
        try:
            value = float(self._variable.get())
        except (tk.TclError, ValueError):
            value = 0.0
        value = max(0.0, min(1.0, value))
        filled = value * width
        # 太短时圆角会把形状夹成一条竖线，干脆不画
        if filled >= height:
            round_rect(
                self, 0, 0, filled, height, radius, fill=self._fill, outline=self._fill
            )


class ScrollArea(tk.Frame):
    """带细滚动条的纵向滚动区。往 `.inner` 里塞内容。

    滚轮用 `bind_all` 注册，但每个实例都先判断指针是不是真在自己身上。
    不这么做的话，左边列表和右边预览会一起滚——用户滚的是列表，预览
    却在背后动，很难受。

    滚动本身是带缓动的：滚一格不是瞬间跳过去，而是在 ~140ms 内滑过去。
    鼠标滚轮一次通常连发好几格，直接跳会有「咔咔」的段落感。
    """

    def __init__(self, master: tk.Misc, background: str = theme.SURFACE) -> None:
        super().__init__(master, background=background, highlightthickness=0, bd=0)

        self._bg = background
        # width/height 给的是「最小请求尺寸」，真正的尺寸由 pack 决定。
        # 不给的话 Canvas 默认 378 宽，会把窗格撑得比窗口还宽。
        self.canvas = tk.Canvas(
            self,
            background=background,
            highlightthickness=0,
            bd=0,
            width=theme.px(80),
            height=theme.px(80),
        )
        self._bar = ttk.Scrollbar(
            self, orient="vertical", command=self.canvas.yview, style="Vertical.TScrollbar"
        )
        self.canvas.configure(yscrollcommand=self._bar.set)

        self._bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        self.inner = tk.Frame(self.canvas, background=background)
        self._window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")

        self.inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind_all("<MouseWheel>", self._on_wheel, add="+")

        #: 是否正在显示滚动条。内容装得下时藏起来——clam 主题的滚动条在
        #: 不需要滚动时滑块会占满整条槽，变成一道常驻的灰色竖杠，很难看。
        self._bar_visible = True
        #: 缓动滚动的目标位置（0..1 的分数）。None 表示没有正在进行的滚动。
        self._scroll_target: Optional[float] = None

    # -- 对外 ------------------------------------------------------------

    def scroll_to_top(self) -> None:
        self._scroll_target = None
        anim.stop(self.canvas)
        self.canvas.yview_moveto(0)

    def clear(self) -> None:
        anim.stop(self.canvas)
        self._scroll_target = None
        for child in self.inner.winfo_children():
            child.destroy()

    # -- 内部 ------------------------------------------------------------

    def _sync_bar(self) -> None:
        first, last = self.canvas.yview()
        needed = not (first <= 0.0 and last >= 1.0)
        if needed == self._bar_visible:
            return
        self._bar_visible = needed
        if needed:
            self._bar.pack(side="right", fill="y")
        else:
            self._bar.pack_forget()

    def _on_inner_configure(self, _event: tk.Event) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self._sync_bar()

    def _on_canvas_configure(self, event: tk.Event) -> None:
        # 内层跟着画布一起变宽，否则卡片只占左边一半
        self.canvas.itemconfigure(self._window, width=event.width)
        self._sync_bar()

    def _on_wheel(self, event: tk.Event) -> None:
        widget = self.canvas.winfo_containing(event.x_root, event.y_root)
        probe = widget
        while probe is not None:
            if probe is self.canvas or probe is self.inner:
                break
            probe = getattr(probe, "master", None)
        else:
            return

        if not event.delta:
            return
        # Windows 一格是 120；高精度触控板会给更小的值。
        steps = int(-event.delta / 120) or (-1 if event.delta > 0 else 1)
        steps = max(-3, min(3, steps))
        self._smooth_scroll(steps)

    def _smooth_scroll(self, steps: int) -> None:
        """滚 `steps` 行，带缓动。连续滚动时接着上一个目标继续加。"""
        if anim.reduce_motion():
            self.canvas.yview_scroll(steps, "units")
            return

        first, last = self.canvas.yview()
        span = max(1e-6, last - first)
        # 一「行」按 40 设计像素估。Tk 的 scroll unit 跟画布高度绑定，
        # 不直观，所以直接用「内容高度的百分比」算。
        content_height = max(1.0, float(self.inner.winfo_height()))
        delta = steps * (theme.px(40) / content_height)

        start = self._scroll_target if self._scroll_target is not None else first
        target = max(0.0, min(1.0 - span, start + delta))
        self._scroll_target = target

        # 从「当前实际位置」出发插值到目标。起点在动画开始时取一次，
        # 不在每帧里读——每帧读会让速度随帧序变化，看起来忽快忽慢。
        origin = first

        def frame(t: float) -> None:
            eased = anim.ease_out_cubic(t)
            self.canvas.yview_moveto(anim.lerp(origin, target, eased))

        def done() -> None:
            self.canvas.yview_moveto(target)
            self._scroll_target = None

        anim.animate(self.canvas, 140, frame, on_done=done)


class RoundedButton(tk.Canvas):
    """圆角按钮。四种样式：primary / secondary / danger / ghost。

    ttk.Button 在 clam 主题下是方的、灰的；在 vista 主题下不接受自定义
    颜色。想让「新建牌组」看起来像主操作，只能自己画。

    悬停与按下时填充色是渐变过去的，不是瞬间跳变——瞬间跳变会让人觉得
    界面在「闪」而不是「响应」。

    按下时整个按钮的内容往下沉 1px（`_press_offset`），松开弹回。这一点
    位移很小，但没有它，点击就完全没有触感。
    """

    _PADDING_X = 14

    def __init__(
        self,
        master: tk.Misc,
        text: str,
        command: Callable[[], None],
        fonts: dict[str, tkfont.Font],
        variant: str = "secondary",
        width: Optional[int] = None,
        height: Optional[int] = None,
        background: str = theme.BG,
    ) -> None:
        self._font = fonts["body"]
        self._text = text
        self._command = command
        self._variant = variant
        self._enabled = True
        self._hover = False
        self._pressed = False
        self._background = background
        #: 按下时的下沉量（像素）。按下 1px、松开 0。
        self._press_offset = 0.0

        pad = theme.px(self._PADDING_X)
        self._height = height if height is not None else theme.px(theme.BUTTON_HEIGHT)
        measured = self._font.measure(text) + pad * 2

        super().__init__(
            master,
            width=width or measured,
            height=self._height,
            background=background,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )

        #: 当前实际填充色。动画在它和 `_palette()` 给的目标色之间插值，
        #: 插值过程中 `_draw()` 就用这个值。
        self._fill = self._palette()[0]

        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    # -- 对外 ------------------------------------------------------------

    def set_text(self, text: str) -> None:
        if text == self._text:
            return
        self._text = text
        pad = theme.px(self._PADDING_X)
        self.configure(width=self._font.measure(text) + pad * 2)
        self._draw()

    def set_enabled(self, enabled: bool) -> None:
        if enabled == self._enabled:
            return
        self._enabled = enabled
        self.configure(cursor="hand2" if enabled else "arrow")
        self._refresh(animate=False)

    def set_variant(self, variant: str) -> None:
        if variant == self._variant:
            return
        self._variant = variant
        self._refresh(animate=False)

    # -- 外观 ------------------------------------------------------------

    def _palette(self) -> tuple[str, str, str, str]:
        """返回 (填充, 边框, 文字, 悬停时的填充)。"""
        disabled = not self._enabled
        if self._variant == "primary":
            if disabled:
                return theme.ACCENT_SOFT, theme.ACCENT_SOFT, "#9DAEE0", theme.ACCENT_SOFT
            fill = theme.ACCENT_DARK if (self._pressed or self._hover) else theme.ACCENT
            return fill, fill, "#FFFFFF", theme.ACCENT_DARK
        if self._variant == "danger":
            if disabled:
                return self._background, self._background, "#CDB4B0", self._background
            fill = theme.ERROR_SOFT if self._hover else self._background
            return fill, fill, theme.ERROR, theme.ERROR_SOFT
        if self._variant == "ghost":
            if disabled:
                return self._background, self._background, "#BFC4CF", self._background
            fill = theme.HOVER if self._hover else self._background
            return fill, fill, theme.TEXT_SOFT, theme.HOVER
        # secondary
        if disabled:
            return theme.SURFACE_ALT, theme.BORDER, "#BFC4CF", theme.SURFACE_ALT
        fill = theme.HOVER if self._hover else theme.SURFACE
        return fill, theme.BORDER_STRONG, theme.TEXT, theme.HOVER

    def _refresh(self, animate: bool = True) -> None:
        """把填充色挪到当前状态对应的目标色上。"""
        target, _, _, _ = self._palette()
        if target == self._fill:
            self._draw()
            return
        if not animate or anim.reduce_motion():
            self._fill = target
            self._draw()
            return

        start = self._fill

        def frame(t: float) -> None:
            self._fill = anim.lerp_color(start, target, t)
            self._draw()

        def finish() -> None:
            self._fill = target
            self._draw()

        anim.animate(self, 120, frame, on_done=finish)
        # 首帧要立刻画一次，否则等下一条 after 回调才有变化，看起来像卡了一下
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        width = self.winfo_width() or int(self["width"])
        height = self.winfo_height() or self._height
        if width <= 1 or height <= 1:
            return

        _, outline, text_color, _ = self._palette()
        fill = self._fill
        offset = self._press_offset
        round_rect(
            self,
            1,
            1 + offset,
            width - 1,
            height - 1 + offset,
            theme.px(theme.RADIUS_S),
            fill=fill,
            outline=outline,
            width=1,
        )
        self.create_text(
            width / 2,
            height / 2 + 1 + offset,
            text=self._text,
            fill=text_color,
            font=self._font,
        )

    def _animate_press(self, down: bool) -> None:
        """按下/松开时把内容下沉一点点。"""
        target = 1.0 if down else 0.0
        if anim.reduce_motion():
            self._press_offset = target
            self._draw()
            return
        start = self._press_offset

        def frame(t: float) -> None:
            self._press_offset = anim.lerp(start, target, t)
            self._draw()

        anim.animate(self, 90, frame, on_done=lambda: setattr(self, "_press_offset", target))

    # -- 事件 ------------------------------------------------------------

    def _on_enter(self, _event: tk.Event) -> None:
        self._hover = True
        self._refresh()

    def _on_leave(self, _event: tk.Event) -> None:
        self._hover = False
        if self._pressed:
            self._pressed = False
            self._animate_press(False)
        self._refresh()

    def _on_press(self, _event: tk.Event) -> None:
        if not self._enabled:
            return
        self._pressed = True
        self._animate_press(True)
        self._refresh()

    def _on_release(self, _event: tk.Event) -> None:
        was_pressed = self._pressed
        self._pressed = False
        self._animate_press(False)
        self._refresh()
        if self._enabled and was_pressed:
            self._command()


class Checkbox(tk.Frame):
    """自绘复选框：圆角方框 + 白色对勾。

    为什么不用 `ttk.Checkbutton`：clam 主题的 `Checkbutton.indicator` 元素
    在 Windows 上画的是「×」而不是对勾（`clamTheme.tcl` 只配了
    indicatorbackground / indicatormargin，没配图形），而 `vista` 主题把
    外观全锁死、不接受自定义颜色。想要圆角方框加对勾，只能自己画。

    对外接口与 `ttk.Checkbutton` 对齐：`variable` 双向绑定、点方框或文字
    都能切换、`<space>` 也能切换。
    """

    #: 方框边长（设计像素）。跟小字号的 x-height 差不多高。
    _BOX = 17

    def __init__(
        self,
        master: tk.Misc,
        text: str,
        variable: tk.BooleanVar,
        font: tkfont.Font,
        *,
        background: str = theme.SURFACE,
        wraplength: Optional[int] = None,
        on_change: Optional[Callable[[bool], None]] = None,
    ) -> None:
        super().__init__(master, background=background, highlightthickness=0, bd=0)
        self._variable = variable
        self._on_change = on_change
        self._background = background
        self._hover = False
        self._pressed = False
        self._enabled = True

        size = theme.px(self._BOX)
        self._box = tk.Canvas(
            self,
            width=size,
            height=size,
            background=background,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self._box.pack(side="left", anchor="n", pady=(theme.px(1), 0))

        self._label = tk.Label(
            self,
            text=text,
            font=font,
            foreground=theme.TEXT_SOFT,
            background=background,
            anchor="w",
            justify="left",
            cursor="hand2",
        )
        if wraplength is not None:
            self._label.configure(wraplength=wraplength)
        self._label.pack(side="left", padx=(theme.px(8), 0))

        self._trace = variable.trace_add("write", lambda *_: self._draw())
        self._box.bind("<Configure>", lambda _e: self._draw())
        for target in (self._box, self._label):
            target.bind("<Enter>", self._on_enter)
            target.bind("<Leave>", self._on_leave)
            target.bind("<Button-1>", self._on_press)
            target.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<space>", lambda _e: self._toggle())
        self._draw()

    # -- 对外 ------------------------------------------------------------

    def set_enabled(self, enabled: bool) -> None:
        if enabled == self._enabled:
            return
        self._enabled = enabled
        cursor = "hand2" if enabled else "arrow"
        self._box.configure(cursor=cursor)
        self._label.configure(cursor=cursor)
        self._draw()

    # -- 外观 ------------------------------------------------------------

    def _draw(self) -> None:
        self._box.delete("all")
        size = theme.px(self._BOX)
        checked = bool(self._variable.get())
        if not self._enabled:
            border, fill = theme.BORDER, theme.SURFACE_ALT
        elif checked:
            border = fill = theme.ACCENT_DARK if self._pressed else theme.ACCENT
        elif self._hover:
            border, fill = theme.ACCENT, theme.SURFACE
        else:
            border, fill = theme.BORDER_STRONG, theme.SURFACE

        # 描边中心让开半像素，否则外侧那一半会被画布边界裁掉（同 RoundSurface）
        edge = 0.5
        round_rect(
            self._box,
            edge,
            edge,
            size - edge,
            size - edge,
            theme.px(theme.RADIUS_XS),
            fill=fill,
            outline=border,
            width=max(1, theme.px(1)),
        )
        if checked:
            # 对勾：从左下到中点再到右上，三个点连成一条折线
            self._box.create_line(
                size * 0.28,
                size * 0.52,
                size * 0.44,
                size * 0.68,
                size * 0.73,
                size * 0.34,
                fill="#FFFFFF" if self._enabled else theme.MUTED,
                width=max(2, theme.px(2)),
                capstyle="round",
                joinstyle="round",
            )
        self._label.configure(
            foreground=theme.TEXT_SOFT if self._enabled else theme.MUTED
        )

    # -- 事件 ------------------------------------------------------------

    def _on_enter(self, _event: tk.Event) -> None:
        if not self._enabled:
            return
        self._hover = True
        self._draw()

    def _on_leave(self, _event: tk.Event) -> None:
        self._hover = False
        self._pressed = False
        self._draw()

    def _on_press(self, _event: tk.Event) -> None:
        if not self._enabled:
            return
        self._pressed = True
        self._draw()

    def _on_release(self, event: tk.Event) -> None:
        if not self._enabled:
            return
        was_pressed = self._pressed
        self._pressed = False
        self._draw()
        # 只在指针还落在控件上时才算一次点击：按下去拖到外面松手是「取消」，
        # 与系统复选框的行为一致。
        if not was_pressed:
            return
        try:
            inside = 0 <= event.x_root - self.winfo_rootx() < self.winfo_width() and (
                0 <= event.y_root - self.winfo_rooty() < self.winfo_height()
            )
        except tk.TclError:
            inside = True
        if inside:
            self._toggle()

    def _toggle(self) -> None:
        if not self._enabled:
            return
        value = not bool(self._variable.get())
        self._variable.set(value)
        if self._on_change is not None:
            self._on_change(value)


class Chip(tk.Canvas):
    """标签胶囊。宽度按文字算，高度固定。"""

    def __init__(
        self,
        master: tk.Misc,
        text: str,
        font: tkfont.Font,
        foreground: str = theme.TEXT_SOFT,
        background: str = theme.SURFACE_ALT,
        parent_background: str = theme.SURFACE,
        height: Optional[int] = None,
    ) -> None:
        self._font = font
        self._text = text
        self._height = height if height is not None else theme.px(21)
        width = font.measure(text) + theme.px(16)
        super().__init__(
            master,
            width=width,
            height=self._height,
            background=parent_background,
            highlightthickness=0,
            bd=0,
        )
        self._foreground = foreground
        self._chip_background = background
        self.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        width = self.winfo_width() or int(self["width"])
        height = self.winfo_height() or self._height
        if width <= 1:
            return
        round_rect(
            self,
            0.5,
            0.5,
            width - 0.5,
            height - 0.5,
            height / 2,
            fill=self._chip_background,
            outline=self._chip_background,
        )
        self.create_text(
            width / 2, height / 2 + 1, text=self._text, fill=self._foreground, font=self._font
        )


class IndexBadge(tk.Canvas):
    """卡片前的圆形序号。"""

    def __init__(
        self,
        master: tk.Misc,
        number: int,
        font: tkfont.Font,
        parent_background: str = theme.SURFACE,
        size: Optional[int] = None,
    ) -> None:
        self._size = size if size is not None else theme.px(24)
        super().__init__(
            master,
            width=self._size,
            height=self._size,
            background=parent_background,
            highlightthickness=0,
            bd=0,
        )
        self._number = number
        self._font = font
        self.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        size = self.winfo_width() or self._size
        if size <= 1:
            return
        self.create_oval(0.5, 0.5, size - 0.5, size - 0.5, fill=theme.ACCENT_SOFT, outline="")
        self.create_text(
            size / 2,
            size / 2 + 1,
            text=str(self._number),
            fill=theme.ACCENT,
            font=self._font,
        )


class Spinner(tk.Canvas):
    """转圈的三段弧。用在「正在请求模型」这种没有确定进度的地方。

    四段弧、透明度递减、每帧旋转 12°，看起来就像在转。
    系统关掉动画时画一个静止的弧，仍然能表达「在忙」。
    """

    def __init__(
        self,
        master: tk.Misc,
        size: Optional[int] = None,
        color: str = theme.ACCENT,
        background: str = theme.SURFACE,
        thickness: int = 2,
    ) -> None:
        self._size = size if size is not None else theme.px(18)
        super().__init__(
            master,
            width=self._size,
            height=self._size,
            background=background,
            highlightthickness=0,
            bd=0,
        )
        self._color = color
        self._thickness = max(1, theme.px(thickness))
        self._angle = 0.0
        self._running = False
        self.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        # 系统关掉动画时画一个静止的弧就够了：仍然能表达「在忙」，
        # 又不会给晕动症用户添麻烦。
        self._draw()
        if anim.reduce_motion():
            return
        self._tick()

    def _tick(self) -> None:
        if not self._running or not self.winfo_exists():
            return
        self._angle = (self._angle + 12.0) % 360.0
        self._draw()
        self.after(anim.FRAME_MS, self._tick)

    def stop(self) -> None:
        self._running = False

    def _draw(self) -> None:
        self.delete("all")
        size = self.winfo_width() or self._size
        if size <= 1:
            return
        inset = self._thickness / 2 + 1
        box = (inset, inset, size - inset, size - inset)

        # 底圈
        self.create_oval(*box, outline=theme.BORDER, width=self._thickness)
        # 四段短弧，透明度递减，构成「拖尾」
        for index in range(4):
            extent = 22
            start = self._angle + index * 26
            shade = anim.lerp_color(theme.BORDER, self._color, 1.0 - index * 0.22)
            self.create_arc(
                *box,
                start=start,
                extent=extent,
                style="arc",
                outline=shade,
                width=self._thickness,
            )


class Divider(tk.Frame):
    """一条淡分隔线。Tk 的 Separator 在 clam 下是凹槽，看着脏。"""

    def __init__(self, master: tk.Misc, background: str = theme.BORDER) -> None:
        super().__init__(
            master,
            background=background,
            height=max(1, theme.px(1)),
            bd=0,
            highlightthickness=0,
        )
