"""Chinese settings with atomic saves, timed keypresses, background fishing and unsaved markers."""

from __future__ import annotations

import sys
from dataclasses import replace
from typing import Any

from wowfish.gui.keypress_rows import KeypressRows
from wowfish.gui.lure_macros import LureMacrosWindow
from wowfish.gui.presenter import Presenter, View
from wowfish.gui.unsaved import SaveButton
from wowfish.gui.widgets import ScrollFrame, set_entry, wrapped_label
from wowfish.input.keys import normalize_key
from wowfish.messages import error_text


class SetupPage:
    def __init__(self, parent: Any, presenter: Presenter) -> None:
        from tkinter import font as tkfont

        import ttkbootstrap as tb

        self.p = presenter
        self._save_buttons: list[SaveButton] = []
        self._macros: LureMacrosWindow | None = None
        self.scroll = ScrollFrame(parent)
        self.frame, f = self.scroll.frame, self.scroll.content
        wrapped_label(f, "设置保存后，在下一次点击“开始钓鱼”时生效。", bootstyle="info").pack(
            fill="x", pady=(0, 10)
        )

        game = tb.Labelframe(f, text="游戏与按键", padding=12)
        game.pack(fill="x", pady=6)
        game.columnconfigure(1, weight=1)
        game.columnconfigure(3, weight=1)
        g = presenter.cfg.game
        self.cast = self._entry(game, "抛竿键", g.cast_key, 0, 0)
        self.interact = self._entry(game, "拾取 / 起杆键", g.interact_key, 0, 2)
        self.quit = self._entry(game, "退出宏键（可留空）", g.quit_key, 1, 0)
        self.minutes = self._entry(game, "钓鱼时限（分钟）", g.session_minutes, 1, 2)
        self.pause_key = self._entry(game, "暂停 / 继续快捷键", g.pause_hotkey.upper(), 2, 0)
        self.stop_key = self._entry(game, "停止快捷键", g.stop_hotkey.upper(), 2, 2)
        tb.Label(game, text="窗口标题筛选").grid(row=3, column=0, sticky="w", pady=6)
        self.title = tb.Entry(game)
        set_entry(self.title, g.window_title)
        self.title.grid(row=3, column=1, columnspan=3, sticky="ew", padx=(8, 0), pady=6)
        hint = (
            "窗口标题留空时自动查找“魔兽世界”和“World of Warcraft”；多个客户端请在钓鱼页选择。\n"
            "时限 0 表示不限时。退出键仅在填入后使用，请先在游戏中配置 /quit 宏。\n"
            "操作键支持字母、数字、F1–F12、space、enter 等单键。Windows 全局快捷键支持 F1–F12，"
            "留空可关闭；工具打开期间占用这些键。"
        )
        wrapped_label(game, hint, bootstyle="secondary").grid(
            row=4, column=0, columnspan=4, sticky="ew", pady=(8, 10)
        )
        self.save_game = tb.Button(
            game, text="保存游戏设置", command=self._save_game, bootstyle="success"
        )
        self.save_game.grid(row=5, column=0, sticky="w")
        self._watch(
            self.save_game,
            "success",
            lambda: (
                normalize_key(self.cast.get()),
                normalize_key(self.interact.get()),
                normalize_key(self.quit.get()),
                int(self.minutes.get()),
                normalize_key(self.pause_key.get()),
                normalize_key(self.stop_key.get()),
                self.title.get().strip(),
            ),
            lambda: (
                normalize_key(self.p.cfg.game.cast_key),
                normalize_key(self.p.cfg.game.interact_key),
                normalize_key(self.p.cfg.game.quit_key),
                self.p.cfg.game.session_minutes,
                normalize_key(self.p.cfg.game.pause_hotkey),
                normalize_key(self.p.cfg.game.stop_hotkey),
                self.p.cfg.game.window_title,
            ),
        )
        self.game_note = wrapped_label(game)
        self.game_note.grid(row=6, column=0, columnspan=4, sticky="ew", pady=(6, 0))

        buffs = tb.Labelframe(f, text="鱼饵与食物（定时按键）", padding=12)
        buffs.pack(fill="x", pady=6)
        wrapped_label(
            buffs,
            "可添加任意数量的鱼饵宏或钓鱼食物按键，每项按自己的周期独立计时，仅在两竿之间执行。"
            "鱼饵常用等待 6 秒，钓鱼食物常用等待 11 秒。",
            bootstyle="secondary",
        ).pack(fill="x")
        link_font = tkfont.nametofont("TkDefaultFont").copy()
        link_font.configure(underline=True)
        link = tb.Label(
            buffs, text="鱼饵宏参考（中 / 英文）↗", bootstyle="info", cursor="hand2", font=link_font
        )
        link.pack(anchor="w", pady=(4, 4))
        link.bind("<Button-1>", lambda _e: self._show_macros())
        self.keypresses = KeypressRows(buffs, presenter.cfg.game.keypress)
        self.keypresses.frame.pack(anchor="w", pady=(4, 6))
        buffs_row = tb.Frame(buffs)
        buffs_row.pack(fill="x", pady=(4, 0))
        self.add_keypress = tb.Button(
            buffs_row, text="添加一行", command=self.keypresses.add_row, bootstyle="secondary"
        )
        self.add_keypress.pack(side="left")
        self.save_keypresses = tb.Button(
            buffs_row, text="保存定时按键", command=self._save_keypresses, bootstyle="success"
        )
        self.save_keypresses.pack(side="left", padx=8)
        self._watch(
            self.save_keypresses,
            "success",
            lambda: self.p.parse_keypresses(self.keypresses.rows()),
            lambda: tuple(
                replace(kp, key=normalize_key(kp.key)) for kp in self.p.cfg.game.keypress
            ),
        )
        self.keypress_note = wrapped_label(buffs)
        self.keypress_note.pack(fill="x", pady=(6, 0))

        mode = tb.Labelframe(f, text="后台钓鱼（Windows）", padding=12)
        mode.pack(fill="x", pady=6)
        self.background = tb.BooleanVar(value=presenter.cfg.run.background)
        bg_label = "后台钓鱼：允许游戏被其他窗口遮挡时继续钓鱼（实验性）"
        self.background_check = tb.Checkbutton(
            mode, text=bg_label, variable=self.background, bootstyle="info-round-toggle"
        )
        self.background_check.pack(anchor="w")
        bg_hint = (
            "开启后，游戏被浏览器或其他窗口盖住时仍会通过窗口捕获监控金色齿轮并监听游戏音频；"
            "需要起杆、补饵或抛竿时短暂将游戏切到前台，抛竿后再切回原窗口。"
            "请在游戏声音设置中开启“后台声音”，且不要最小化游戏窗口。"
        )
        if sys.platform != "win32":
            bg_hint += "（此选项在 Windows 原生环境下生效）"
        wrapped_label(mode, bg_hint, bootstyle="secondary").pack(fill="x", pady=(6, 8))
        self.save_run = tb.Button(
            mode, text="保存后台设置", command=self._save_run, bootstyle="success"
        )
        self.save_run.pack(anchor="w")
        self._watch(
            self.save_run,
            "success",
            lambda: bool(self.background.get()),
            lambda: bool(self.p.cfg.run.background),
        )
        self.run_note = wrapped_label(mode)
        self.run_note.pack(fill="x", pady=(6, 0))

        vision = tb.Labelframe(f, text="金色齿轮监控", padding=12)
        vision.pack(fill="x", pady=6)
        self.icon_threshold = self._entry(
            vision, "图标匹配阈值", presenter.cfg.vision.icon_threshold, 0, 0
        )
        wrapped_label(
            vision,
            "金色齿轮不存在时抛竿，存在时等待；识别到咬钩声音立即按拾取 / 起杆键。"
            "起杆后等待 0.5 秒完成拾取，接着抛竿；默认 30 秒没有咬钩声音就重新抛竿。"
            "图标阈值越高，要求齿轮匹配越准确。识别范围、图标校准和声音阈值可在诊断页调整。",
            bootstyle="secondary",
        ).grid(row=2, column=0, columnspan=4, sticky="ew", pady=10)
        self.save_vision = tb.Button(
            vision, text="保存识别设置", command=self._save_vision, bootstyle="success"
        )
        self.save_vision.grid(row=3, column=0, sticky="w")
        self._watch(
            self.save_vision,
            "success",
            lambda: float(self.icon_threshold.get()),
            lambda: self.p.cfg.vision.icon_threshold,
        )
        self.vision_note = wrapped_label(vision)
        self.vision_note.grid(row=4, column=0, columnspan=4, sticky="ew", pady=(6, 0))

        config = tb.Labelframe(f, text="配置文件", padding=12)
        config.pack(fill="x", pady=6)
        from wowfish import paths

        wrapped_label(config, str(paths.config_file()), bootstyle="secondary").pack(fill="x")
        wrapped_label(
            config,
            "配置无法读取时，可先备份原文件再恢复默认值。自定义字段和注释会在正常保存时保留。",
        ).pack(fill="x", pady=8)
        self.recover = tb.Button(
            config, text="备份并恢复默认配置", command=self._recover, bootstyle="warning"
        )
        self.recover.pack(anchor="w")
        self.config_note = wrapped_label(config)
        self.config_note.pack(fill="x", pady=(6, 0))

    @staticmethod
    def _entry(parent: Any, label: str, value: object, row: int, column: int) -> Any:
        import ttkbootstrap as tb

        tb.Label(parent, text=label).grid(row=row, column=column, sticky="w", pady=6)
        entry = tb.Entry(parent, width=12)
        set_entry(entry, value)
        entry.grid(row=row, column=column + 1, sticky="ew", padx=(8, 16), pady=6)
        return entry

    def _watch(self, button: Any, bootstyle: str, current: Any, saved: Any) -> None:
        self._save_buttons.append(SaveButton(button, bootstyle, current, saved))

    def _show_macros(self) -> None:
        if self._macros is None or not self._macros.alive():
            self._macros = LureMacrosWindow(self.frame)
        self._macros.raise_()

    def _save_game(self) -> None:
        try:
            self.p.save_game_settings(
                cast_key=normalize_key(self.cast.get()),
                interact_key=normalize_key(self.interact.get()),
                quit_key=normalize_key(self.quit.get()),
                session_minutes=int(self.minutes.get()),
                window_title=self.title.get().strip(),
                pause_hotkey=normalize_key(self.pause_key.get()),
                stop_hotkey=normalize_key(self.stop_key.get()),
            )
        except Exception as e:
            self.game_note.configure(text=f"保存失败：{error_text(str(e))}", bootstyle="danger")
            return
        self.p.clear_selected_window()
        self.game_note.configure(text="已保存；下一次开始钓鱼时生效。", bootstyle="success")

    def _save_keypresses(self) -> None:
        try:
            saved = self.p.save_keypresses(self.keypresses.rows())
        except Exception as e:
            self.keypress_note.configure(text=f"保存失败：{error_text(str(e))}", bootstyle="danger")
            return
        self.keypress_note.configure(
            text=f"已保存 {len(saved)} 条定时按键；下一次开始钓鱼时生效。", bootstyle="success"
        )

    def _save_run(self) -> None:
        try:
            self.p.save_run_settings(background=bool(self.background.get()))
        except Exception as e:
            self.run_note.configure(text=f"保存失败：{error_text(str(e))}", bootstyle="danger")
            return
        self.run_note.configure(text="已保存；下一次开始钓鱼时生效。", bootstyle="success")

    def _save_vision(self) -> None:
        try:
            self.p.save_vision_settings(
                icon_threshold=float(self.icon_threshold.get()),
            )
        except Exception as e:
            self.vision_note.configure(text=f"保存失败：{error_text(str(e))}", bootstyle="danger")
            return
        self.vision_note.configure(text="已保存；下一次开始钓鱼时生效。", bootstyle="success")

    def _recover(self) -> None:
        try:
            if self.p.running or self.p.working:
                raise ValueError("请先停止钓鱼并取消校准任务")
            backup = self.p.restore_config()
            g = self.p.cfg.game
            for entry, value in (
                (self.cast, g.cast_key),
                (self.interact, g.interact_key),
                (self.quit, g.quit_key),
                (self.minutes, g.session_minutes),
                (self.pause_key, g.pause_hotkey.upper()),
                (self.stop_key, g.stop_hotkey.upper()),
                (self.title, g.window_title),
                (self.icon_threshold, self.p.cfg.vision.icon_threshold),
            ):
                set_entry(entry, value)
            self.keypresses.reset(g.keypress)
            self.background.set(self.p.cfg.run.background)
            self.config_note.configure(
                text=f"已恢复默认配置，原文件备份为：{backup}", bootstyle="success"
            )
        except Exception as e:
            self.config_note.configure(text=error_text(str(e)), bootstyle="danger")

    def render(self, view: View) -> None:
        self.recover.configure(state="disabled" if view.running or view.working else "normal")
        for save in self._save_buttons:
            save.refresh()
