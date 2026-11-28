"""设置窗口：接口地址、模型、API Key、每块卡片上限、桌面复习卡。

API Key 落地是 DPAPI 加密的（见 `core/settings.py`），所以这里可以放心
让用户填真实的 key —— 文件被拷到别的机器上也解不开。

尺寸都是设计像素，落笔前过 `theme.px()`。
"""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from tkinter import messagebox
from typing import Optional

from core import ai, limits, settings as settings_mod

from . import anim, theme
from .widgets import Checkbox, Divider, RoundedButton, RoundedEntry, ScrollArea, Stepper


class _Field:
    """一行输入：标签 + 输入框 + 灰色说明。

    单独抽出来是因为三段几乎一样、只有标签和提示不同；写在 `_build()`
    里会变成三层嵌套循环，改个间距要数行号。
    """

    def __init__(
        self,
        parent: tk.Misc,
        fonts: dict[str, tkfont.Font],
        label: str,
        variable: tk.StringVar,
        hint: str,
        secret: bool = False,
    ) -> None:
        self.frame = tk.Frame(parent, background=theme.SURFACE)
        self.frame.pack(fill="x", pady=(0, theme.px(theme.PAD_M)))

        tk.Label(
            self.frame,
            text=label,
            font=fonts["small"],
            foreground=theme.TEXT_SOFT,
            background=theme.SURFACE,
            anchor="w",
        ).pack(fill="x", pady=(0, theme.px(4)))

        self.entry = RoundedEntry(
            self.frame,
            variable,
            fonts["body"],
            parent_background=theme.SURFACE,
        )
        self.entry.pack(fill="x")
        if secret:
            self.entry.entry.configure(show="•")

        tk.Label(
            self.frame,
            text=hint,
            font=fonts["small"],
            foreground=theme.MUTED,
            background=theme.SURFACE,
            anchor="w",
            justify="left",
        ).pack(fill="x", pady=(theme.px(4), 0))


class SettingsDialog(tk.Toplevel):
    """模态对话框。关掉之后 `saved` 为 True 表示用户点了保存。"""

    def __init__(self, master: tk.Misc, fonts: dict[str, tkfont.Font], current: settings_mod.Settings) -> None:
        super().__init__(master)
        self.title("设置")
        self.configure(background=theme.SURFACE)
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()

        self.saved = False
        self._fonts = fonts
        self._original = current

        self._base_url = tk.StringVar(value=current.base_url)
        self._model = tk.StringVar(value=current.model)
        self._api_key = tk.StringVar(value=current.api_key)
        self._cards = tk.IntVar(value=current.cards_per_chunk)
        self._status = tk.StringVar(value="")

        # 桌面卡窗（需求 A）
        self._desktop_enabled = tk.BooleanVar(value=current.desktop_enabled)
        self._desktop_interval = tk.DoubleVar(value=current.desktop_interval_hours)
        self._desktop_slots = tk.IntVar(value=current.desktop_cards_per_slot)
        self._desktop_show_answer = tk.BooleanVar(value=current.desktop_show_answer)
        self._desktop_on_top = tk.BooleanVar(value=current.desktop_always_on_top)

        self._build()
        self._center_on(master)

        if current.key_error:
            self._status.set("上次保存的 Key 解不开了（可能换过 Windows 账户），请重新填一次。")

        self.protocol("WM_DELETE_WINDOW", self._on_cancel)
        self.bind("<Escape>", lambda _e: self._on_cancel())
        self.bind("<Return>", lambda _e: self._on_save())

        # 打开就把光标放到最需要填的那一格
        target_name = "base" if current.api_key else "key"
        self.after(80, lambda: self._focus(target_name))
        # 入场要等窗口已经映射到屏幕上，否则 Tk 可能忽略 -alpha，也会拿不到
        # 窗口位置（从左上角滑进来会很怪）
        self.after(10, lambda: anim.slide_fade_in(self))

    # -- 构建 ------------------------------------------------------------

    def _build(self) -> None:
        # 设置项会长：AI 接口三项 + 每块上限 + 桌面复习卡四项。125% 缩放的
        # 笔记本上已经顶到 940 物理像素，150% 就会超出 1080p 的可用高度。
        # 套一层滚动区，两个缩放档都不会出现「保存按钮在屏幕外」。
        self._scroll = ScrollArea(self, background=theme.SURFACE)
        self._scroll.pack(fill="both", expand=True)

        body = tk.Frame(
            self._scroll.inner,
            background=theme.SURFACE,
            padx=theme.px(theme.PAD_XL),
            pady=theme.px(theme.PAD_L),
        )
        body.pack(fill="both", expand=True)

        tk.Label(
            body,
            text="AI 接口",
            font=self._fonts["h2"],
            foreground=theme.TEXT,
            background=theme.SURFACE,
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            body,
            text="填的是 OpenAI 兼容接口。DeepSeek、通义、本地 Ollama 都按这个格式填。",
            font=self._fonts["small"],
            foreground=theme.MUTED,
            background=theme.SURFACE,
            anchor="w",
        ).pack(fill="x", pady=(theme.px(4), theme.px(theme.PAD_L)))

        self._base_field = _Field(
            body,
            self._fonts,
            "接口地址",
            self._base_url,
            "填到 /v1 为止，不要带 /chat/completions",
        )
        self._model_field = _Field(
            body,
            self._fonts,
            "模型名",
            self._model,
            "例如 gpt-4o-mini、deepseek-chat",
        )
        self._key_field = _Field(
            body,
            self._fonts,
            "API Key",
            self._api_key,
            "只保存在这台电脑上，用 Windows 账户加密",
            secret=True,
        )
        self._entries_by_name: dict[str, RoundedEntry] = {
            "base": self._base_field.entry,
            "model": self._model_field.entry,
            "key": self._key_field.entry,
        }

        self._test_button = RoundedButton(
            body,
            text="测试连接",
            variant="secondary",
            fonts=self._fonts,
            background=theme.SURFACE,
            command=self._on_test,
        )
        self._test_button.pack(anchor="w", pady=(theme.px(theme.PAD_M), 0))

        tk.Label(
            body,
            textvariable=self._status,
            font=self._fonts["small"],
            foreground=theme.MUTED,
            background=theme.SURFACE,
            anchor="w",
            justify="left",
            wraplength=theme.px(440),
        ).pack(fill="x", pady=(theme.px(theme.PAD_S), 0))

        divider = Divider(body)
        divider.pack(fill="x", pady=(theme.px(theme.PAD_XS), theme.px(theme.PAD_M)))

        cards_row = tk.Frame(body, background=theme.SURFACE)
        cards_row.pack(fill="x")
        tk.Label(
            cards_row,
            text="每块卡片上限",
            font=self._fonts["small"],
            foreground=theme.TEXT_SOFT,
            background=theme.SURFACE,
        ).pack(side="left")
        self._cards_stepper = Stepper(
            cards_row,
            value=float(self._cards.get() or 6),
            minimum=1,
            maximum=limits.CARDS_PER_CHUNK_MAX,
            font=self._fonts["body"],
            background=theme.SURFACE,
            parent_background=theme.SURFACE,
            on_change=lambda value: self._cards.set(int(value)),
        )
        self._cards_stepper.pack(
            side="left", padx=(theme.px(theme.PAD_S), theme.px(theme.PAD_S))
        )
        tk.Label(
            cards_row,
            text=f"{limits.CARDS_PER_CHUNK_MAX} 是上限，实际张数看内容有多少知识点",
            font=self._fonts["small"],
            foreground=theme.MUTED,
            background=theme.SURFACE,
        ).pack(side="left")

        tk.Label(
            body,
            text="每份文件会被切成若干块，一块问一次模型。卡片按知识点出，"
            "内容密就出得多、内容稀疏就出得少，所以同一份文件跑两次张数会有些出入。",
            font=self._fonts["small"],
            foreground=theme.MUTED,
            background=theme.SURFACE,
            anchor="w",
            justify="left",
            wraplength=theme.px(420),
        ).pack(fill="x", pady=(theme.px(4), 0))

        self._build_desktop_section(body)

        Divider(self).pack(fill="x")

        footer = tk.Frame(
            self,
            background=theme.SURFACE,
            padx=theme.px(theme.PAD_XL),
            pady=theme.px(theme.PAD_M),
        )
        footer.pack(fill="x")
        self._footer = footer
        RoundedButton(
            footer,
            text="保存",
            variant="primary",
            fonts=self._fonts,
            background=theme.SURFACE,
            command=self._on_save,
        ).pack(side="right")
        RoundedButton(
            footer,
            text="取消",
            variant="ghost",
            fonts=self._fonts,
            background=theme.SURFACE,
            command=self._on_cancel,
        ).pack(side="right", padx=(0, theme.px(theme.PAD_S)))

    def _build_desktop_section(self, body: tk.Frame) -> None:
        """桌面复习卡（需求 A）。

        这几项只在 PC 版有，iOS 那边是小组件在做同一件事。放在设置里而不是
        主窗口按钮上，是因为它属于「配一次就不动」的偏好，不该占着主界面。
        """
        Divider(body).pack(
            fill="x", pady=(theme.px(theme.PAD_L), theme.px(theme.PAD_M))
        )

        tk.Label(
            body,
            text="桌面复习卡",
            font=self._fonts["body_bold"],
            foreground=theme.TEXT,
            background=theme.SURFACE,
            anchor="w",
        ).pack(fill="x")

        tk.Label(
            body,
            text="打开后桌面上常驻一张复习卡，到点自动换下一张。"
            "在卡片上按住左键可以拖动，右键有「换一张」和「退出」。",
            font=self._fonts["small"],
            foreground=theme.MUTED,
            background=theme.SURFACE,
            anchor="w",
            justify="left",
            wraplength=theme.px(420),
        ).pack(fill="x", pady=(theme.px(4), theme.px(theme.PAD_M)))

        Checkbox(
            body,
            "在桌面上显示复习卡",
            self._desktop_enabled,
            self._fonts["small"],
            background=theme.SURFACE,
        ).pack(anchor="w")

        row = tk.Frame(body, background=theme.SURFACE)
        row.pack(fill="x", pady=(theme.px(theme.PAD_S), 0))

        tk.Label(
            row,
            text="每轮",
            font=self._fonts["small"],
            foreground=theme.TEXT_SOFT,
            background=theme.SURFACE,
        ).pack(side="left")
        self._slots_stepper = Stepper(
            row,
            value=float(self._desktop_slots.get() or 1),
            minimum=1,
            maximum=10,
            font=self._fonts["body"],
            background=theme.SURFACE,
            parent_background=theme.SURFACE,
            on_change=lambda value: self._desktop_slots.set(int(value)),
        )
        self._slots_stepper.pack(side="left", padx=(theme.px(6), theme.px(4)))
        tk.Label(
            row,
            text="张",
            font=self._fonts["small"],
            foreground=theme.TEXT_SOFT,
            background=theme.SURFACE,
        ).pack(side="left")

        tk.Label(
            row,
            text="每",
            font=self._fonts["small"],
            foreground=theme.TEXT_SOFT,
            background=theme.SURFACE,
        ).pack(side="left", padx=(theme.px(theme.PAD_M), 0))
        self._interval_stepper = Stepper(
            row,
            value=float(self._desktop_interval.get() or 3.0),
            minimum=0.25,
            maximum=24.0,
            font=self._fonts["body"],
            step=0.25,
            integer=False,
            background=theme.SURFACE,
            parent_background=theme.SURFACE,
            on_change=lambda value: self._desktop_interval.set(value),
        )
        self._interval_stepper.pack(side="left", padx=(theme.px(6), theme.px(4)))
        tk.Label(
            row,
            text="小时换一次",
            font=self._fonts["small"],
            foreground=theme.TEXT_SOFT,
            background=theme.SURFACE,
        ).pack(side="left")

        Checkbox(
            body,
            "直接显示答案（不勾就只显示题面，点一下才展开）",
            self._desktop_show_answer,
            self._fonts["small"],
            background=theme.SURFACE,
        ).pack(anchor="w", pady=(theme.px(theme.PAD_S), 0))

        Checkbox(
            body,
            "窗口始终置顶，不被其他窗口盖住",
            self._desktop_on_top,
            self._fonts["small"],
            background=theme.SURFACE,
        ).pack(anchor="w", pady=(theme.px(4), 0))

        tk.Label(
            body,
            text="保存后立即生效。关掉主窗口不会关掉桌面卡，要从卡片右键退出。",
            font=self._fonts["small"],
            foreground=theme.MUTED,
            background=theme.SURFACE,
            anchor="w",
            justify="left",
            wraplength=theme.px(420),
        ).pack(fill="x", pady=(theme.px(theme.PAD_S), 0))

    def _focus(self, name: str) -> None:
        """把光标放到某一格。窗口可能已经被关掉了，所以要防一手。"""
        entry = self._entries_by_name.get(name)
        if entry is None or not entry.winfo_exists():
            return
        entry.focus_set()
        entry.select_range(0, "end")

    def _center_on(self, master: tk.Misc) -> None:
        """按内容算出窗口高度，摆到主窗口中间偏上。

        高度不能靠 `winfo_reqheight()`：内容在 `ScrollArea` 里，滚动区的请求
        高度是「最小可用」（画布的 80 像素），跟里面装了多少东西无关。所以
        这里直接量滚动区内容的请求高度，再加上底部按钮栏。

        上限是屏幕可用高度的 82%：设置项一共近 700 设计像素，125% 缩放下
        约 870 物理像素，1080p 笔记本加上标题栏会顶出屏幕。超出的部分由
        `ScrollArea` 滚，保存按钮始终留在底部看得见的地方。
        """
        self.update_idletasks()
        content = self._scroll.inner
        width = content.winfo_reqwidth() + theme.px(12)  # 12 给滚动条留位置
        height = content.winfo_reqheight() + self._footer.winfo_reqheight() + theme.px(2)
        max_height = int(self.winfo_screenheight() * 0.82)
        height = min(height, max_height)
        x = master.winfo_rootx() + (master.winfo_width() - width) // 2
        y = master.winfo_rooty() + (master.winfo_height() - height) // 3
        self.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")

    # -- 动作 ------------------------------------------------------------

    def _collect(self) -> settings_mod.Settings:
        # 数字框允许用户手打，可能超出范围或根本不是数字。这里不弹错，
        # 夹回合法区间就好——`validate()` 会兜住剩余问题，用户看到的
        # 是「保存后值变了」而不是一个打了也存不进去的框。
        try:
            cards = int(self._cards.get())
        except (tk.TclError, ValueError):
            cards = limits.CARDS_PER_CHUNK_MAX
        try:
            slots = int(self._desktop_slots.get())
        except (tk.TclError, ValueError):
            slots = self._original.desktop_cards_per_slot
        interval = self._desktop_interval.get()
        if not isinstance(interval, float) or interval != interval:  # NaN
            interval = self._original.desktop_interval_hours

        return settings_mod.Settings(
            base_url=self._base_url.get().strip(),
            model=self._model.get().strip(),
            api_key=self._api_key.get().strip(),
            cards_per_chunk=max(1, min(limits.CARDS_PER_CHUNK_MAX, cards)),
            last_project=self._original.last_project,
            desktop_enabled=bool(self._desktop_enabled.get()),
            desktop_interval_hours=max(0.25, min(24.0, interval)),
            desktop_cards_per_slot=max(1, min(10, slots)),
            desktop_show_answer=bool(self._desktop_show_answer.get()),
            desktop_always_on_top=bool(self._desktop_on_top.get()),
        )

    def _on_test(self) -> None:
        candidate = self._collect()
        problems = candidate.validate()
        if problems:
            self._status.set("先补全：" + "；".join(problems))
            return

        self._status.set("正在连接…")
        self._test_button.set_enabled(False)
        self.update_idletasks()

        # 连网在主线程里做会卡住窗口；这里用一个小线程，测完用 after 回主线程。
        # 只在设置窗口里这么干——它是一次性的短请求，不值得为此引入整个 Worker。
        import threading

        def run() -> None:
            try:
                reply = ai.test_connection(ai.AIConfig.from_settings(candidate))
            except BaseException as exc:  # noqa: BLE001
                message = str(exc)
                self.after(0, lambda: self._finish_test(None, message))
            else:
                self.after(0, lambda: self._finish_test(reply, None))

        threading.Thread(target=run, daemon=True).start()

    def _finish_test(self, reply: Optional[str], error: Optional[str]) -> None:
        if not self.winfo_exists():
            return
        self._test_button.set_enabled(True)
        if error:
            self._status.set(f"连接失败：{error}")
        else:
            snippet = (reply or "").strip().replace("\n", " ")[:40]
            self._status.set(f"连接成功，模型回了：{snippet or '（空）'}")

    def _on_save(self) -> None:
        candidate = self._collect()
        problems = candidate.validate()
        if problems:
            messagebox.showwarning("还没填完", "\n".join(problems), parent=self)
            return
        try:
            settings_mod.save_settings(candidate)
        except OSError as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)
            return
        self.saved = True
        self._close_with_fade()

    def _on_cancel(self) -> None:
        self.saved = False
        self._close_with_fade()

    def _close_with_fade(self) -> None:
        """边下沉边淡出，然后销毁。

        先把 grab 放掉：淡出期间窗口还在，抓着 grab 会让底下主窗口的
        点击全被吃掉一百多毫秒，感觉像程序卡了一下。
        """
        try:
            self.grab_release()
        except Exception:  # noqa: BLE001 - 没 grab 过时会抛
            pass
        anim.slide_fade_out(self, self.destroy)
