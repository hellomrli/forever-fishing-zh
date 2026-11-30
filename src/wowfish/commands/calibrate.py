"""`wowfish calibrate SCREENSHOT`: measure the interact icon's on-screen size once."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Annotated

import typer

from wowfish import paths
from wowfish.commands._common import fail, load_config_or_fail
from wowfish.config import update_config


def calibrate(
    screenshot: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, help="带有浮漂金色齿轮的游戏截图。"),
    ],
    save: bool = typer.Option(False, "--save", help="将校准结果保存到配置文件。"),
) -> None:
    """在截图中校准金色齿轮的大小、位置和识别阈值。"""

    from wowfish.vision.calibrate import calibrate_icon_scale
    from wowfish.vision.imageio import read_image
    from wowfish.vision.region import Region
    from wowfish.vision.template import load_icon_templates

    cfg = load_config_or_fail()
    frame = read_image(screenshot)
    if frame is None:
        fail(f"无法读取图片：{screenshot}")
    vision = cfg.vision
    region = Region(
        vision.search_left, vision.search_top, vision.search_right, vision.search_bottom
    )
    cal = calibrate_icon_scale(
        frame, load_icon_templates(), match_width=vision.match_width, search_region=region
    )
    h, w = frame.shape[:2]
    typer.echo(
        f"icon_size_px={cal.icon_size_px} native={cal.native_size} score={cal.score:.3f} "
        f"at ({cal.x}, {cal.y}) in {w}x{h}"
    )
    if not cal.valid:
        typer.echo(
            "提示：识别范围内未找到金色齿轮，请检查水面选区、互动距离和交互图标。",
            err=True,
        )
        if save:
            typer.echo("校准未保存", err=True)
            raise typer.Exit(code=1)
        return
    threshold = cal.suggested_threshold()
    typer.echo(f"建议图标阈值：{threshold:.2f}")
    if save:
        update_config(
            lambda current: replace(
                current,
                vision=replace(
                    current.vision,
                    icon_size_px=cal.icon_size_px,
                    icon_native_size=cal.native_size,
                    icon_threshold=threshold,
                ),
            )
        )
        typer.echo(f"已保存到：{paths.config_file()}")


def register(app: typer.Typer) -> None:
    app.command("calibrate")(calibrate)
