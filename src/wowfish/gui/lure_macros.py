"""A popup listing Forever lure macros (Chinese and English) with one-click Copy."""

from __future__ import annotations

from typing import Any

from wowfish.gui.lures import LURES, Lure, macro
from wowfish.gui.widgets import copy_text

INTRO = (
    "复制下方宏到游戏内 /macro 新建宏，拖到动作条并绑定按键。"
    "/use 16 表示将鱼饵涂到主手鱼竿上；中文客户端请复制中文宏，英文客户端请复制英文宏。"
)
COPIED_MS = 2000


class LureMacrosWindow:
    def __init__(self, parent: Any) -> None:
        import ttkbootstrap as tb

        top = self.top = tb.Toplevel(title="鱼饵宏参考（中 / 英文）")
        top.transient(parent.winfo_toplevel())
        top.bind("<Escape>", lambda _e: top.destroy())
        tb.Label(top, text=INTRO, wraplength=680, justify="left").grid(
            row=0, column=0, columnspan=5, sticky="w", padx=12, pady=(12, 8)
        )
        for r, lure in enumerate(LURES, 1):
            self._row(tb, r, lure)
        top.grid_columnconfigure(1, weight=1)

    def _row(self, tb: Any, r: int, lure: Lure) -> None:
        top = self.top
        tb.Label(top, text=f"{lure.zh_name}\n{lure.en_name}", justify="left").grid(
            row=r, column=0, sticky="nw", padx=(12, 6), pady=4
        )
        tb.Label(top, text=f"+{lure.bonus} 钓鱼，{lure.minutes} 分钟", bootstyle="secondary").grid(
            row=r, column=1, sticky="nw", padx=6, pady=4
        )
        zh_text = macro(lure, english=False)
        en_text = macro(lure, english=True)
        box = tb.Text(top, height=3, width=28, wrap="none")
        box.insert("1.0", zh_text)
        box.configure(state="disabled")
        box.grid(row=r, column=2, sticky="w", padx=6, pady=4)
        actions = tb.Frame(top)
        actions.grid(row=r, column=3, sticky="nw", padx=(6, 0), pady=4)
        note = tb.Label(top, text="", width=8, bootstyle="success")
        tb.Button(
            actions,
            text="复制中文宏",
            bootstyle="secondary-outline",
            command=lambda: self._copy(zh_text, note, "已复制中文"),
        ).pack(side="left", padx=(0, 4))
        tb.Button(
            actions,
            text="复制英文宏",
            bootstyle="secondary-outline",
            command=lambda: self._copy(en_text, note, "已复制英文"),
        ).pack(side="left")
        note.grid(row=r, column=4, sticky="w", padx=(6, 12), pady=4)

    def _copy(self, text: str, note: Any, label: str) -> None:
        copy_text(self.top, text)
        note.configure(text=label)
        self.top.after(COPIED_MS, lambda: note.winfo_exists() and note.configure(text=""))

    def raise_(self) -> None:
        self.top.deiconify()
        self.top.lift()
        self.top.focus_force()

    def alive(self) -> bool:
        return bool(self.top.winfo_exists())
