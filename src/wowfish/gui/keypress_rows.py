"""Setup tab widget: one row per timed keypress (key, interval, wait), with Add and Remove."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from wowfish.config import Keypress

HEADERS = ("按键", "周期（分钟）", "施法等待（秒）")
PRESETS = (("食物 11s", "11"), ("鱼饵 6s", "6"))
ON, OFF = "secondary", "secondary-outline"


@dataclass
class _Row:
    key: Any
    minutes: Any
    presets: tuple[Any, ...]
    cast_s: Any
    remove: Any

    def widgets(self) -> tuple[Any, ...]:
        return (self.key, self.minutes, *self.presets, self.cast_s, self.remove)


class KeypressRows:
    """A grid of entry rows over a parent frame. `rows()` returns typed text in order."""

    def __init__(self, parent: Any, entries: tuple[Keypress, ...]) -> None:
        import ttkbootstrap as tb

        self._tb = tb
        self.frame = tb.Frame(parent)
        spans = (1, 1, len(PRESETS) + 1)
        col = 0
        for text, span in zip(HEADERS, spans, strict=True):
            tb.Label(self.frame, text=text).grid(
                row=0, column=col, columnspan=span, sticky="w", padx=(0, 6)
            )
            col += span
        self._rows: list[_Row] = []
        self.reset(entries)

    def reset(self, entries: tuple[Keypress, ...]) -> None:
        for row in list(self._rows):
            for widget in row.widgets():
                widget.destroy()
        self._rows.clear()
        for kp in entries:
            self.add_row(kp.key, f"{kp.every_minutes:g}", f"{kp.cast_s:g}")

    def add_row(self, key: str = "", minutes: str = "10", cast_s: str = "6") -> None:
        tb = self._tb
        key_entry, minutes_entry = (tb.Entry(self.frame, width=w) for w in (8, 10))
        wait = tb.StringVar(value=cast_s)
        cast_entry = tb.Entry(self.frame, width=6, textvariable=wait)
        cast_entry.var = wait
        for entry, text in ((key_entry, key), (minutes_entry, minutes)):
            entry.insert(0, text)
        presets = tuple(tb.Button(self.frame, text=text, bootstyle=OFF) for text, _ in PRESETS)
        remove = tb.Button(self.frame, text="删除")
        row = _Row(key_entry, minutes_entry, presets, cast_entry, remove)
        for button, (_, value) in zip(presets, PRESETS, strict=True):
            button.configure(command=lambda v=value, r=row: self._set_wait(r, v))
        wait.trace_add("write", lambda *_a, r=row: self._highlight(r))
        row.remove.configure(bootstyle=OFF, command=lambda: self._remove(row))
        self._rows.append(row)
        self._highlight(row)
        self._place()

    def rows(self) -> list[tuple[str, str, str]]:
        return [(r.key.get(), r.minutes.get(), r.cast_s.get()) for r in self._rows]

    def _set_wait(self, row: _Row, value: str) -> None:
        row.cast_s.var.set(value)

    def _highlight(self, row: _Row) -> None:
        if not row.cast_s.winfo_exists():
            return
        typed = row.cast_s.var.get().strip()
        for button, (_, value) in zip(row.presets, PRESETS, strict=True):
            button.configure(bootstyle=ON if typed == value else OFF)

    def _remove(self, row: _Row) -> None:
        self._rows.remove(row)
        for widget in row.widgets():
            widget.destroy()
        self._place()

    def _place(self) -> None:
        for r, row in enumerate(self._rows, 1):
            for col, widget in enumerate(row.widgets()):
                pad = (0, 2) if widget in row.presets else (0, 6)
                widget.grid(row=r, column=col, sticky="w", padx=pad, pady=(4, 0))
