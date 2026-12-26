"""World of Warcraft: Forever fishing lures and ready-made Chinese/English macros. No Tk."""

from __future__ import annotations

from dataclasses import dataclass

POLE_SLOT = 16  # Main-hand inventory slot where the fishing pole is equipped.


@dataclass(frozen=True)
class Lure:
    zh_name: str
    en_name: str
    bonus: int  # Fishing skill bonus while active.
    minutes: int  # Duration in minutes; matches every_minutes.


LURES: tuple[Lure, ...] = (
    Lure("闪光的小珠", "Shiny Bauble", 25, 10),
    Lure("夜色虫", "Nightcrawlers", 50, 10),
    Lure("水下诱鱼透镜", "Aquadynamic Fish Lens", 50, 10),
    Lure("明亮的小珠", "Bright Baubles", 75, 10),
    Lure("食肉虫", "Flesh Eating Worm", 75, 10),
    Lure("水下诱鱼器", "Aquadynamic Fish Attractor", 100, 5),
)


def macro(lure: Lure, *, english: bool = False) -> str:
    """In-game macro: show the lure tooltip, use the item, and apply it to the pole."""
    name = lure.en_name if english else lure.zh_name
    return f"#showtooltip\n/use {name}\n/use {POLE_SLOT}"
