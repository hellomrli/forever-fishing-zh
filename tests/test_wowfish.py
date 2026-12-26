"""
Everything here runs on bundled files and synthetic signals. No screen, audio device, window
system, or Tk is touched, so a failure means the code or the assets changed, not the machine.
"""

from __future__ import annotations

import itertools
import queue
import random
import re
import subprocess
import sys
import tomllib
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import tomlkit
from loguru import logger
from typer.testing import CliRunner

from wowfish import capture
from wowfish.assets import CLIP_NAMES, ICON_SIZES, default_config_path
from wowfish.audio import AudioChunk, devices
from wowfish.audio.clips import build_fingerprints, load_reference_clips
from wowfish.audio.detector import BiteDetector, BiteEvent, detector_for
from wowfish.audio.features import DEFAULT_MEL
from wowfish.capture import WindowRef, _quartz, _wayland, _x11
from wowfish.capture._own import WindowPixelsCapturer
from wowfish.capture._quartz import frontmost_pid, pick_quartz_window
from wowfish.capture._wayland import pick_hyprland_window
from wowfish.cli import _setup_logging, app
from wowfish.config import (
    AudioConfig,
    BehaviorConfig,
    Config,
    ConfigError,
    GameConfig,
    Keypress,
    RunConfig,
    VisionConfig,
    add_missing_settings,
    ensure_config_file,
    load_config,
    save_config,
)
from wowfish.engine.engine import FishingEngine, unsupported_platform
from wowfish.engine.state import State
from wowfish.errors import PermissionMissing
from wowfish.gui.lures import LURES, macro
from wowfish.gui.presenter import Presenter, describe
from wowfish.input import _quartz as input_quartz
from wowfish.input import get_input_device
from wowfish.input._wayland import keycodes_from_keymap
from wowfish.input.keys import MAC_KEYCODES, SUPPORTED_KEYS
from wowfish.vision.calibrate import Calibration
from wowfish.vision.matcher import IconMatch, IconMatcher
from wowfish.vision.template import load_icon_templates, template_for_size

REPO_ROOT = Path(__file__).resolve().parents[1]
RATE = DEFAULT_MEL.sample_rate


def test_bundled_assets_load():
    """Every sprite and clip the code expects is shipped and readable; the release check agrees."""
    check = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_release.py")],
        capture_output=True,
        text=True,
    )
    assert check.returncode == 0, check.stderr
    assert tuple(t.native_size for t in load_icon_templates()) == ICON_SIZES
    assert tuple(fp.name for fp in build_fingerprints()) == CLIP_NAMES


def test_default_config_matches_code_defaults(tmp_path):
    """The shipped default_config file and the dataclass defaults describe the same settings,
    and a config survives a save/load round trip unchanged."""
    path = tmp_path / "config.toml"
    assert ensure_config_file(path) is True
    assert ensure_config_file(path) is False  # never overwrites an existing file

    from_file, warnings = load_config(path)
    assert warnings == []
    assert from_file == Config(game=GameConfig(), vision=VisionConfig(), audio=AudioConfig())

    save_config(from_file, path)
    assert load_config(path) == (from_file, [])


def test_older_config_gains_new_settings_at_launch(tmp_path, monkeypatch):
    """A config from an older release gets every setting added since, with its comment from
    default_config, the next time wowfish starts. The user's values, comments and unknown keys
    stay, a second start leaves the file alone, a file that does not parse is left for
    load_config to report, no file is created where there was none, and nothing is written if
    the merge would change a value already there."""
    monkeypatch.setenv("FOREVERFISH_HOME", str(tmp_path))
    path = tmp_path / "config" / "config.toml"
    path.parent.mkdir()

    def launch() -> str:
        try:
            result = CliRunner().invoke(app, ["config", "--path"])
        finally:
            logger.remove()  # closes the log file so tmp_path can be deleted on Windows
        assert result.exit_code == 0, result.output
        return path.read_text(encoding="utf-8") if path.exists() else ""

    assert launch() == ""  # no config yet: launching does not create one

    old = (
        "# my own note\n"
        "[vision]\n"
        "icon_size_px = 53\n"
        "legacy_key = 1\n"
        "\n"
        "[game]\n"
        "# Keybind for the Fishing ability on your action bar.\n"
        'cast_key = "7"'  # no newline at the end
    )
    path.write_text(old)
    merged = launch()

    expected = tomllib.loads(default_config_path().read_text(encoding="utf-8"))
    expected["game"]["cast_key"] = "7"
    expected["vision"].update(icon_size_px=53, legacy_key=1)
    assert tomllib.loads(merged) == expected
    for line in old.splitlines():
        assert line in merged.splitlines(), line
    assert "# 可选：动作条上包含 /quit 的宏键。" in merged
    assert "# 以下可选行为默认关闭。" in merged
    assert load_config(path)[1] == ["unknown key vision.legacy_key ignored"]

    assert launch() == merged  # nothing new to add: the file is not touched

    broken = "[game\ncast_key = 1\n"
    path.write_text(broken)
    assert launch() == broken

    path.write_text(old)  # if the merge ever changed a value already there, nothing is written
    monkeypatch.setattr(tomlkit, "dumps", lambda doc: 'cast_key = "7"\n')
    assert launch() == old


def test_logging_works_without_stderr(tmp_path, monkeypatch):
    """wowfish-gui.exe is built without a console, so on Windows Python sets sys.stderr to None.
    Logging setup must not crash there, and the log file must still be written."""
    monkeypatch.setenv("FOREVERFISH_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "stderr", None)
    try:
        log_path = _setup_logging()
        logger.info("started without a console")
    finally:
        logger.remove()  # closes the file sink so tmp_path can be deleted on Windows
    assert "started without a console" in log_path.read_text(encoding="utf-8")


def _hear(stream: np.ndarray) -> tuple[list[BiteEvent], BiteDetector]:
    """Run a stream through the detector the bot builds from the default config, in modest
    chunks like the live loop does."""
    det = detector_for(AudioConfig())
    events: list[BiteEvent] = []
    chunk = 2048
    for i in range(0, len(stream), chunk):
        part = stream[i : i + chunk]
        events += det.feed(AudioChunk(part, RATE, (i + len(part)) / RATE))
    return events, det


def test_bite_detector_hears_each_clip_once():
    """Each of the four bundled splashes, padded with silence, yields exactly one bite naming
    that clip, above the shipped threshold, timed inside the clip, and the "best match" the
    status line reports and the peak the Scores graph plots are that same peak. Two splashes
    well apart yield two."""
    threshold = AudioConfig().bite_threshold
    gap = np.zeros(RATE, dtype=np.float32)  # 1 s
    for name, clip in load_reference_clips(RATE).items():
        events, det = _hear(np.concatenate([gap, clip, gap]))
        assert [e.clip for e in events] == [name], name
        assert events[0].score >= threshold, (name, events[0].score)
        assert 1.0 - 0.1 <= events[0].t <= 1.0 + len(clip) / RATE, (name, events[0].t)
        best = det.best_heard
        assert (best.name, best.score) == (name, events[0].score), (name, best)
        assert det.take_peaks()[name] == events[0].score, name  # what the Scores graph plots
        assert det.take_peaks()[name] == -1.0, name  # taking the peaks clears them

    clip = load_reference_clips(RATE)[CLIP_NAMES[0]]
    apart = np.zeros(4 * RATE, dtype=np.float32)  # longer than the default refractory period
    assert len(_hear(np.concatenate([gap, clip, apart, clip, gap]))[0]) == 2


def test_bite_detector_stays_quiet_on_silence_and_noise():
    """Nothing fires on silence or broadband noise, and the scores stay well under threshold."""
    threshold = AudioConfig().bite_threshold
    rng = np.random.default_rng(0)
    silence = np.zeros(3 * RATE, dtype=np.float32)
    noise = (rng.standard_normal(3 * RATE) * 0.1).astype(np.float32)
    for stream in (silence, noise):
        det = detector_for(AudioConfig())
        events: list[BiteEvent] = []
        for i in range(0, len(stream), 2048):
            part = stream[i : i + 2048]
            events += det.feed(AudioChunk(part, RATE, (i + len(part)) / RATE))
        assert events == []
        assert max(s.score for s in det.last_scores) < threshold - 0.2


def test_icon_matcher_finds_sprite_and_rejects_water():
    """Every sprite pasted onto noisy blue water is found at the right spot, at 1080p and on a
    4K-wide frame that the matcher downscales. The same water without a sprite is rejected."""
    threshold = VisionConfig().icon_threshold
    templates = load_icon_templates()
    rng = np.random.default_rng(0)
    for frame_w, frame_h in ((1920, 1080), (3840, 2160)):
        water = np.full((frame_h, frame_w, 3), (90, 60, 30), np.uint8)  # BGR: bluish
        water += rng.integers(0, 20, water.shape, dtype=np.uint8)
        for size in ICON_SIZES:
            t = template_for_size(templates, size)
            x, y = frame_w // 3, frame_h // 3
            frame = water.copy()
            frame[y : y + size, x : x + size][t.mask > 0] = t.bgr[t.mask > 0]

            hit = IconMatcher(t).match(frame)
            assert hit.accepted(threshold), (frame_w, size, hit)
            assert abs(hit.x - (x + size / 2)) <= 2 and abs(hit.y - (y + size / 2)) <= 2

            miss = IconMatcher(t).match(water)
            assert not miss.accepted(threshold), (frame_w, size, miss)


KEYMAP = """xkb_keymap {
xkb_keycodes "evdev" {
	minimum = 8;
	maximum = 255;
	<AE01> = 10;
	<AC04> = 41;
	<RTRN> = 36;
	<FK01> = 67;
	alias <LatF> = <AC04>;
};
xkb_types "complete" { type "ONE_LEVEL" { modifiers= none; }; };
xkb_symbols "pc+fr" {
%s};
};
"""
NAMED_SYMBOLS = """\tkey <AE01> {\t[ ampersand, 1 ] };
\tkey <LatF> {\t[ f, F ] };
\tkey <RTRN> {\t[ Return ] };
\tkey <FK01> {
\t\ttype= "CTRL+ALT",
\t\tsymbols[Group1]= [ F1, F1, F1, F1, XF86Switch_VT_1 ]
\t};
"""
HEX_SYMBOLS = """\tkey <AE01> {\t[ 0x26, 0x31 ] };
\tkey <LatF> {\t[ 0x66, 0x46 ] };
\tkey <RTRN> {\t[ 0xff0d ] };
\tkey <FK01> {
\t\ttype= "CTRL+ALT",
\t\tsymbols[1]= [ 0xffbe, 0xffbe, 0xffbe, 0xffbe, 0x1008fe01 ]
\t};
"""


def test_wayland_window_and_keys_from_compositor_replies(monkeypatch):
    """Hyprland reports logical geometry for native and Xwayland windows alike; the window comes
    back sized in its output's pixels, and the largest title match wins whichever kind it is. An
    Xwayland winner is then looked up through X11 by its pid. Each key resolves to its evdev
    keycode (xkb code - 8) whether the keymap names keysyms (xkbcommon) or writes them in hex
    (Hyprland), through aliases and from a shifted level (the digits on AZERTY)."""

    def client(address, title, at, size, monitor, pid=42, xwayland=False):
        return {"address": address, "title": title, "pid": pid, "at": at, "size": size,
                "monitor": monitor, "mapped": True, "hidden": False,
                "xwayland": xwayland}  # fmt: skip

    clients = [
        client("0x1f", "World of Warcraft - Wowhead", [0, 0], [800, 600], 0),
        client("0x2a", "World of Warcraft", [2560, 0], [3200, 1800], 1),
        client("0x3b", "Discord", [0, 0], [3840, 2160], 0),
        client("0x4c", "World of Warcraft", [0, 0], [3000, 1700], 0, 7, xwayland=True),
    ]
    monitors = [{"id": 0, "scale": 1.0}, {"id": 1, "scale": 1.2}, {"id": 2, "scale": 2.0}]
    w = pick_hyprland_window(clients, monitors, "world of warcraft")
    assert w is not None
    assert (w.title, w.pid, w.left, w.top, w.width, w.height) == (
        "World of Warcraft", 42, 2560, 0, 3840, 2160,
    )  # fmt: skip
    assert (w.handle, w.compositor, w.scale) == (0x2A, "hyprland", 1.2)
    assert pick_hyprland_window(clients, monitors, "Hearthstone") is None

    clients.append(client("0x5d", "World of Warcraft", [0, 0], [2560, 1440], 2, 7, xwayland=True))
    x = pick_hyprland_window(clients, monitors, "world of warcraft")
    assert x is not None
    assert (x.pid, x.width, x.height, x.handle, x.compositor) == (7, 5120, 2880, None, None)

    asked: list[int | None] = []
    monkeypatch.setattr(capture, "linux_hyprland", lambda: True)
    monkeypatch.setattr(capture, "linux_x11", lambda: True)
    monkeypatch.setattr(_x11, "find_window_x11", lambda _, pid: asked.append(pid))
    for winner, x11_asked in ((w, []), (x, [7])):
        monkeypatch.setattr(_wayland, "find_window_hyprland", lambda _, found=winner: found)
        capture.find_window("World of Warcraft")
        assert asked == x11_asked

    for symbols in (NAMED_SYMBOLS, HEX_SYMBOLS):
        codes = keycodes_from_keymap(KEYMAP % symbols)
        assert codes == {"1": 2, "f": 33, "enter": 28, "f1": 59}, symbols


def test_macos_window_focus_and_keys(monkeypatch):
    """CoreGraphics lists windows front to back, in points. The largest visible title match wins;
    when macOS withholds titles (Screen Recording off) the app's name stands in. The front-most
    visible app window owns the keyboard, whatever floats above it. On macOS the window lookup,
    the platform check, and the input device all go through Quartz, every supported key has its
    own keycode, and a key press without the Accessibility permission says so instead of being
    dropped."""

    def win(number, name, owner, pid, bounds, layer=0, alpha=1.0):
        return {"number": number, "name": name, "owner": owner, "pid": pid, "layer": layer,
                "alpha": alpha, "bounds": bounds}  # fmt: skip

    infos = [
        win(1, "", "Window Server", 90, (0, 0, 1512, 33), layer=25),  # the menu bar
        win(2, None, "Terminal", 50, (100, 100, 800, 500)),
        win(3, "World of Warcraft", "World of Warcraft", 77, (0, 33, 1512, 949)),
        win(4, "World of Warcraft - Wowhead", "Safari", 60, (0, 0, 600, 400)),
        win(5, "World of Warcraft", "World of Warcraft", 77, (0, 0, 4000, 3000), alpha=0.0),
    ]
    w = pick_quartz_window(infos, "world of warcraft")
    assert w is not None
    assert (w.title, w.pid, w.left, w.top, w.width, w.height, w.handle, w.scale) == (
        "World of Warcraft", 77, 0, 33, 1512, 949, 3, 1.0,
    )  # fmt: skip
    hidden = pick_quartz_window([{**i, "name": None} for i in infos], "World of Warcraft")
    assert hidden is not None and (hidden.title, hidden.handle) == ("World of Warcraft", 3)
    assert pick_quartz_window(infos, "Hearthstone") is None
    assert (frontmost_pid(infos), frontmost_pid(infos[2:])) == (50, 77)

    assert set(MAC_KEYCODES) == set(SUPPORTED_KEYS)
    assert len(set(MAC_KEYCODES.values())) == len(MAC_KEYCODES)
    assert (MAC_KEYCODES["1"], MAC_KEYCODES["f"], MAC_KEYCODES["f1"]) == (0x12, 0x03, 0x7A)

    posted: list[tuple[int, bool]] = []
    cg = SimpleNamespace(
        CGEventSourceCreate=lambda state: 1,
        CGEventCreateKeyboardEvent=lambda source, code, down: (code, down),
        CGEventSetFlags=lambda event, flags: None,
        CGEventPost=lambda tap, event: posted.append(event),
    )
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(_quartz, "window_infos", lambda: infos)
    monkeypatch.setattr(_quartz, "frameworks", lambda: (cg, SimpleNamespace(CFRelease=id)))
    assert capture.find_window() == w
    assert unsupported_platform() == ""
    keyboard = get_input_device(w)
    assert isinstance(keyboard, input_quartz.QuartzInputDevice)
    assert keyboard.is_game_focused(w) is False  # Terminal is in front
    monkeypatch.setattr(input_quartz, "accessibility_available", lambda: (False, "Accessibility"))
    try:
        keyboard.press_key("f", 0)
    except PermissionMissing as e:
        assert str(e) == "Accessibility"
    else:
        raise AssertionError("pressed a key without the Accessibility permission")
    monkeypatch.setattr(input_quartz, "accessibility_available", lambda: (True, ""))
    keyboard.press_key("F", 0)
    assert posted == [(0x03, True), (0x03, False)]


def test_macos_listens_to_blackhole(monkeypatch, tmp_path):
    """macOS has no loopback capture, so the bot listens to an input device: BlackHole is listed
    first and is the default, under its name (CoreAudio ids change across reboots), and an exact
    id or name wins over one it is part of. It records with CoreAudio's own buffer size, since a
    device such as BlackHole refuses the 1024 frames used elsewhere. The GUI offers no "game
    only" choice there, and Start names the missing permission and the audio setting until both
    are fixed."""
    asked: list[dict] = []

    def mic(id_, name):
        return SimpleNamespace(id=id_, name=name, isloopback=False,
                               recorder=lambda **kw: asked.append(kw) or nullcontext())  # fmt: skip

    mics = [mic(4, "MacBook Pro Microphone"), mic(42, "BlackHole 16ch"), mic(43, "BlackHole 2ch")]
    soundcard = SimpleNamespace(all_microphones=lambda: list(mics), default_speaker=lambda: None)
    monkeypatch.setenv("FOREVERFISH_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(devices, "_soundcard", lambda: soundcard)
    found = [(d.id, d.is_default) for d in devices.list_loopback_devices()]
    assert found == [("BlackHole 16ch", True), ("BlackHole 2ch", True),
                     ("MacBook Pro Microphone", False)]  # fmt: skip
    assert devices.open_loopback("BlackHole 2ch").mic is mics[2]
    assert devices.open_loopback("blackhole").mic is mics[1]
    assert devices.open_loopback("4").mic is mics[0]  # not BlackHole 16ch, whose id is 42
    with devices.open_loopback("blackhole"):
        assert asked == [{"samplerate": 22050, "channels": 1, "blocksize": None}]

    monkeypatch.setattr(_quartz, "screen_capture_available", lambda request: (True, ""))
    monkeypatch.setattr(input_quartz, "accessibility_available", lambda request: (False, "AX off"))
    p = Presenter(find_window=lambda _: None)
    assert [d.id for d in p.audio_devices()] == [m.name for m in mics[1:] + mics[:1]]
    assert p.prerequisites()[:2] == ["AX off", devices.MAC_NO_GAME_AUDIO]
    p.save_audio_device(p.default_device().id)
    assert (p.cfg.audio.capture, p.cfg.audio.device) == ("device", "BlackHole 16ch")
    assert devices.MAC_NO_GAME_AUDIO not in p.prerequisites()


class _Pond:
    """A game in which every cast lands a bobber that bites `bite_after_s` later and Interact
    clears it. The quit key "0" closes the window 20 s after a press, once `ignored_quits`
    presses have gone unanswered. Fills in for the clock, window lookup, capturer, keyboard,
    matcher, audio, and detector; time moves when the engine sleeps, and 10 ms per audio read
    (one pass of the loop)."""

    def __init__(self, bite_after_s: float = 0.0, ignored_quits: int = 0) -> None:
        self.t = 0.0
        self.sample_rate = RATE
        self.bobber = False
        self.cast_at = 0.0
        self.bite_after_s = bite_after_s
        self.ignored_quits = ignored_quits
        self.closes_at = float("inf")
        self.window = WindowRef("World of Warcraft", None, 0, 0, 10, 10)
        self.focused = True
        self.pressed: list[tuple[float, str, float]] = []  # time, key, hold
        self.bites: list[float] = []
        self.cleared: list[float] = []  # when the engine dropped the buffered audio

    def clock(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s

    def open(self, window) -> None:
        pass

    def close(self) -> None:
        pass

    def grab(self, box=None) -> np.ndarray:
        frame = np.zeros((10, 10, 3), np.uint8)
        frame[0, 0, 0] = 255 if self.bobber else 0
        return frame

    def match(self, frame, region=None, full_width=None) -> IconMatch:
        return IconMatch(0.9 if frame[0, 0, 0] else 0.0, 5, 5, 4, 1.0)

    def press_key(self, key: str, hold_s: float) -> None:
        self.pressed.append((self.t, key, hold_s))
        if key in ("1", "f"):
            self.bobber = key == "1"
            self.cast_at = self.t
        if key == "0":
            self.ignored_quits -= 1
            if self.ignored_quits < 0:
                self.closes_at = min(self.closes_at, self.t + 20)

    def find(self, title: str) -> WindowRef | None:
        return None if self.t >= self.closes_at else self.window

    def is_game_focused(self, window) -> bool:
        return self.focused

    def read(self, n: int) -> np.ndarray:
        self.t += 0.01
        return np.zeros(n, np.float32)

    def clear(self) -> int:
        self.cleared.append(self.t)
        return 0

    def feed(self, chunk) -> list[BiteEvent]:
        if not self.bobber or self.t - self.cast_at < self.bite_after_s:
            return []
        self.bites.append(self.t)
        return [BiteEvent("fishingbobber_1", 0.9, 0.0)]

    def reset(self) -> None:
        pass


def _fish(
    behavior: BehaviorConfig,
    minutes: float,
    game: GameConfig | None = None,
    pond: _Pond | None = None,
) -> tuple[_Pond, list[str]]:
    """Fish for `minutes`, or until the session limit in `game` stops the engine."""
    pond = pond or _Pond()
    cfg = Config(
        game=game or GameConfig(),
        vision=VisionConfig(),
        audio=AudioConfig(),
        behavior=behavior,
    )
    engine = FishingEngine(
        cfg, pond.window,
        capturer=pond, input_device=pond, audio_source=pond, detector=pond, matcher=pond,
        find_window=pond.find, clock=pond.clock, sleep=pond.sleep, rng=random.Random(7),
    )  # fmt: skip
    while pond.t < minutes * 60 and engine.state is not State.STOPPED:
        engine.step()
    return pond, [describe(e) for e in engine.events.queue]


def test_fishing_loop_varies_its_rhythm_only_when_asked():
    """Out of the box every press holds run.key_hold_ms, nothing but cast and Interact is
    pressed, and each cast first drops the audio buffered while waiting, so the splash is heard
    when it happens. Each [behavior] setting, once filled in, shows in the presses:
    - breaks: after the fishing stretch the loop rests for the whole break
    - key holds: they vary within the jitter
    - jumps: every cast follows a jump, once the character has landed
    """
    pond, _ = _fish(BehaviorConfig(), 1)
    assert {k for _, k, _ in pond.pressed} == {"1", "f"}
    assert {h for *_, h in pond.pressed} == {RunConfig().key_hold_ms / 1000}
    assert pond.cleared == [t for t, k, _ in pond.pressed if k == "1"]

    behavior = BehaviorConfig(
        break_every_min_minutes=1,
        break_every_max_minutes=1,
        break_min_minutes=2,
        break_max_minutes=2,
        key_hold_jitter_ms=20,
        jump_chance=1,
    )
    pond, lines = _fish(behavior, 5)
    gaps = [b[0] - a[0] for a, b in zip(pond.pressed, pond.pressed[1:], strict=False)]
    assert max(gaps) >= 120
    assert any("休息 2.0 分钟" in line for line in lines)
    assert [t for t, key, _ in pond.pressed if key == "f"] == pond.bites
    holds = {h for *_, h in pond.pressed}
    assert len(holds) > 1 and all(0.04 <= h <= 0.08 for h in holds)
    assert pond.pressed[0][1] == "space"
    for (jumped_at, before, _), (t, key, _) in zip(pond.pressed, pond.pressed[1:], strict=False):
        if key == "1":
            assert before == "space" and t - jumped_at >= 1.0


def test_session_limit_quits_the_game_only_when_asked():
    """When the time limit runs out mid-cast with a quit key set, that cast still ends in
    Interact; only then is the key pressed, and the bot stops once the game window is gone. A
    press the game ignores is repeated, 3 presses at most. Without a quit key, or with the game
    not focused, the bot only stops."""
    game = GameConfig(session_minutes=1, quit_key="0")
    pond, lines = _fish(BehaviorConfig(), 5, game, _Pond(bite_after_s=15))
    keys = [k for _, k, _ in pond.pressed]
    (last_cast, *_), (interact, *_), (quit_at, *_) = pond.pressed[-3:]
    assert keys[-3:] == ["1", "f", "0"] and keys.count("0") == 1
    assert last_cast < 60 < interact <= quit_at
    assert "游戏窗口已关闭；正在停止" in lines and lines[-1] == "已停止：达到会话时限"

    pond, lines = _fish(BehaviorConfig(), 5, game, _Pond(ignored_quits=1))
    assert [k for _, k, _ in pond.pressed].count("0") == 2
    assert lines[-1] == "已停止：达到会话时限"
    pond, lines = _fish(BehaviorConfig(), 5, game, _Pond(ignored_quits=9))
    assert [k for _, k, _ in pond.pressed].count("0") == 3
    assert any("游戏仍未关闭" in line for line in lines)

    pond, _ = _fish(BehaviorConfig(), 5, GameConfig(session_minutes=1))
    assert "0" not in {k for _, k, _ in pond.pressed}

    pond = _Pond()
    pond.focused = False
    pond, lines = _fish(BehaviorConfig(), 5, game, pond)
    assert pond.pressed == []
    assert any("已保留游戏窗口" in line for line in lines)


def test_timed_keys_are_pressed_between_casts_and_obey_skip_toggle():
    """Every timed keypress runs before the first cast in order and renews on its own clock
    between casts. When skipped, timed keys pause until unticked, then overdue ones run in order."""
    game = GameConfig(keypress=(Keypress("3", 1.0, 6.0), Keypress("4", 2.0, 2.0)))
    pond, lines = _fish(BehaviorConfig(), 5, game)
    (t3, k3, _), (t4, k4, _), (t1, k1, _) = pond.pressed[:3]
    assert (k3, k4, k1) == ("3", "4", "1") and t3 < 1
    assert t4 - t3 >= 6.0 - 1e-6 and t1 - t4 >= 2.0 - 1e-6
    for key, every, slack in (("3", 60.0, 8.0), ("4", 120.0, 8.0)):
        presses = [t for t, k, _ in pond.pressed if k == key]
        assert len(presses) >= 2, key
        for before, after in itertools.pairwise(presses):
            assert every <= after - before <= every + slack + 10.0, (key, presses)
    assert any("已按 3 补充鱼饵 / 食物" in line for line in lines)
    pond, _ = _fish(BehaviorConfig(), 5)
    assert {k for _, k, _ in pond.pressed} == {"1", "f"}

    pond = _Pond()
    cfg = Config(game=game, vision=VisionConfig(), audio=AudioConfig())
    engine = FishingEngine(
        cfg,
        WindowRef("World of Warcraft", 1, 0, 0, 320, 200, handle=1),
        capturer=pond,
        input_device=pond,
        audio_source=pond,
        detector=pond,
        matcher=pond,
        clock=lambda: pond.t,
        sleep=pond.sleep,
        rng=random.Random(7),
    )
    engine.set_skip_keypresses(True)
    while pond.t < 180 and engine.state is not State.STOPPED:
        if engine.skip_keypresses and pond.t >= 120:
            engine.set_skip_keypresses(False)
        engine.step()
    renewals = [(t, k) for t, k, _ in pond.pressed if k in ("3", "4")]
    assert renewals and all(120 <= t < 155 for t, _ in renewals), renewals
    assert [k for _, k in renewals[:2]] == ["3", "4"]


def test_timed_keypresses_load_validate_and_migrate_legacy_lure(tmp_path):
    path = tmp_path / "config.toml"

    def load(text: str) -> tuple[Config, list[str]]:
        path.write_text(text, encoding="utf-8")
        return load_config(path)

    blocks = (
        '[game]\ncast_key = "1"\n\n'
        '[[game.keypress]]\nkey = "3"\nevery_minutes = 5\n\n'
        '[[game.keypress]]\nkey = "F4"\nevery_minutes = 30\ncast_s = 12\n'
    )
    cfg, warnings = load(blocks)
    assert warnings == []
    assert cfg.game.keypress == (Keypress("3", 5.0, 6.0), Keypress("F4", 30.0, 12.0))
    inline = (
        '[game]\nkeypress = [{ key = "3", every_minutes = 5 }, '
        '{ key = "F4", every_minutes = 30, cast_s = 12 }]\n'
    )
    assert load(inline) == (cfg, [])

    for body, message in (
        ('key = "ctrl"', "game.keypress[1].key must be a supported key name"),
        ('key = "3"\nevery_minutes = 0', "game.keypress[1].every_minutes must be positive"),
        ('key = "3"\ncast_s = -1', "game.keypress[1].cast_s must be 0 or positive"),
        ("every_minutes = 5", "game.keypress[1].key is required"),
        ('key = "3"\n[[game.keypress]]\nkey = "3"', "game.keypress[2].key is already used"),
        ('key = "f8"', "不能与游戏操作键冲突"),
    ):
        with pytest.raises(ConfigError, match=re.escape(message)):
            load(f"[[game.keypress]]\n{body}\n")

    legacy = (
        '[game]\nlure_key = "3"\nlure_minutes = 5\n\n'
        "[run]\nlure_cast_s = 8\n\n"
        '[[game.keypress]]\nkey = "4"\n'
    )
    cfg, warnings = load(legacy)
    assert cfg.game.keypress == (Keypress("3", 5.0, 8.0), Keypress("4", 10.0, 6.0))
    assert len(warnings) == 1 and "lure_key" in warnings[0]
    save_config(cfg, path)
    written = tomllib.loads(path.read_text(encoding="utf-8"))
    assert "lure_key" not in written["game"] and "lure_cast_s" not in written["run"]
    assert load_config(path) == (cfg, [])

    quiet = '[game]\nlure_key = ""\nlure_minutes = 10.0\n\n[run]\nlure_cast_s = 6.0\n'
    assert load(quiet)[0].game.keypress == ()
    assert load(quiet)[1] == []


def test_new_game_settings_land_before_the_keypress_blocks(tmp_path, monkeypatch):
    template = tmp_path / "default_config"
    template.write_text(
        default_config_path()
        .read_text(encoding="utf-8")
        .replace('cast_key = "1"\n', 'cast_key = "1"\n# A later setting.\nlater = 1\n'),
        encoding="utf-8",
    )
    monkeypatch.setattr("wowfish.config.default_config_path", lambda: template)
    path = tmp_path / "config.toml"
    path.write_text(
        '[game]\ncast_key = "7"\n\n[[game.keypress]]\nkey = "3"\n\n[vision]\nmatch_width = 1920\n',
        encoding="utf-8",
    )
    added = add_missing_settings(path)
    assert "game.later" in added
    merged = tomllib.loads(path.read_text(encoding="utf-8"))
    assert merged["game"]["later"] == 1
    assert merged["game"]["keypress"] == [{"key": "3"}]


def test_gui_log_lines_carry_the_time(monkeypatch, tmp_path):
    from wowfish.engine import events as ev

    monkeypatch.setenv("FOREVERFISH_HOME", str(tmp_path))
    p = Presenter(
        list_devices=lambda: [],
        find_window=lambda _: WindowRef("魔兽世界", 1, 0, 0, 320, 200, handle=1),
        build_engine=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no game")),
    )
    try:
        p.start()
        events: queue.Queue[ev.Event] = queue.Queue()
        events.put(ev.Caught(1.0))
        p._thread = SimpleNamespace(
            events=events,
            engine=SimpleNamespace(detector=SimpleNamespace(level_dbfs=-120.0, last_scores=())),
            is_alive=lambda: False,
        )
        debug: list[str] = []
        sink = logger.add(lambda m: debug.append(m.record["message"]), level="DEBUG")
        try:
            lines = p.poll().new_lines
        finally:
            logger.remove(sink)
        assert lines and all(re.match(r"^\d\d:\d\d:\d\d  ", line) for line in lines)
        assert any(line[10:] == describe(ev.Caught(1.0)) for line in lines)
        assert describe(ev.Caught(1.0)) in debug
    finally:
        p._thread = None
        p.shutdown()


def test_setup_tab_saves_timed_keypress_rows_and_names_bad_rows(monkeypatch, tmp_path):
    monkeypatch.setenv("FOREVERFISH_HOME", str(tmp_path))
    path = tmp_path / "config" / "config.toml"
    path.parent.mkdir()
    path.write_text('[game]\nlure_key = "3"\n', encoding="utf-8")
    p = Presenter(list_devices=lambda: [], find_window=lambda _: None)
    try:
        assert p.cfg.game.keypress == (Keypress("3", 10.0, 6.0),)
        saved = p.save_keypresses([("", "", ""), (" F4 ", "5", "6"), ("5", "30", "11")])
        assert saved == (Keypress("f4", 5.0, 6.0), Keypress("5", 30.0, 11.0))
        written = tomllib.loads(path.read_text(encoding="utf-8"))
        assert "lure_key" not in written["game"]
        for rows, message in (
            ([("3", "ten", "6")], "第 1 行"),
            ([("3", "10", "6"), ("ctrl", "10", "6")], "第 2 行"),
            ([("3", "0", "6")], "第 1 行"),
            ([("3", "10", "-1")], "第 1 行"),
            ([("3", "10", "6"), ("3", "5", "6")], "第 2 行"),
        ):
            with pytest.raises(ValueError, match=re.escape(message)):
                p.save_keypresses(rows)
        assert load_config(path)[0].game.keypress == saved
    finally:
        p.shutdown()


def test_calibration_shortfall_and_slow_scan_timeout_detail():
    bad = Calibration(40, 42, 0.70, 5, 5, gold=0.05, prominence=0.10)
    assert not bad.valid
    shortfall = bad.shortfall()
    assert "含金量" in shortfall and "匹配得分" in shortfall and "尺度区分度" in shortfall

    pond = _Pond()
    pond.bobber = False

    def slow_flat(frame, **_kw):
        pond.t += 4.5
        return Calibration(40, 42, 0.84, 5, 5, gold=0.3, prominence=0.10)

    cfg = Config(
        GameConfig(), VisionConfig(), AudioConfig(), RunConfig(pause_min_s=0, pause_max_s=0)
    )
    engine = FishingEngine(
        cfg,
        WindowRef("魔兽世界", 1, 0, 0, 320, 200, handle=1),
        capturer=pond,
        input_device=pond,
        audio_source=pond,
        detector=pond,
        matcher=None,
        calibrate=slow_flat,
        clock=lambda: pond.t,
        sleep=pond.sleep,
    )
    engine.step()  # initial presence check + cast
    pond.t = engine._t_cast + 1.6
    engine.step()  # slow scan finishes > 4.0 s after cast -> timeout with detail
    lines = [describe(e) for e in list(engine.events.queue)]
    assert any("尺度区分度 0.10 低于 0.25" in line and "缩小水面识别范围" in line for line in lines)


def test_background_fishing_borrows_returns_focus_and_uses_own_pixels(monkeypatch):
    class BgPond(_Pond):
        def __init__(self):
            super().__init__(bite_after_s=5.0)
            self.front = "editor"
            self.focus_log: list[object] = []

        def is_game_focused(self, window):
            return self.front == "game"

        def current_focus(self):
            return self.front

        def focus_window(self, window):
            self.front = "game"
            self.focus_log.append("game")

        def restore_focus(self, token):
            self.front = str(token)
            self.focus_log.append(token)

    pond = BgPond()
    cfg = Config(
        GameConfig(),
        VisionConfig(),
        AudioConfig(),
        RunConfig(background=True, pause_min_s=0, pause_max_s=0),
    )
    engine = FishingEngine(
        cfg,
        WindowRef("魔兽世界", 1, 0, 0, 320, 200, handle=1),
        capturer=pond,
        input_device=pond,
        audio_source=pond,
        detector=pond,
        matcher=pond,
        clock=lambda: pond.t,
        sleep=pond.sleep,
        rng=random.Random(7),
    )
    while pond.t < 20 and engine.state is not State.STOPPED:
        engine.step()
    assert any(k == "f" for _, k, _ in pond.pressed)
    assert "game" in pond.focus_log and "editor" in pond.focus_log
    assert pond.front == "editor"

    frame = np.arange(4 * 6 * 3, dtype=np.uint8).reshape(4, 6, 3)
    shots: list[np.ndarray | None] = [frame, frame, None]
    window = WindowRef("魔兽世界", 7, 0, 0, 6, 4, handle=42)
    cap = WindowPixelsCapturer(lambda w: shots.pop(0) if w is window else None)
    cap.open(window)
    assert np.array_equal(cap.grab(), frame)
    assert np.array_equal(cap.grab((1, 2, 3, 2)), frame[2:4, 1:4])
    with pytest.raises(RuntimeError, match="最小化"):
        cap.grab()

    monkeypatch.setattr(capture, "linux_x11", lambda: False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert isinstance(capture.get_capturer(window, own_pixels=True), WindowPixelsCapturer)
    assert not isinstance(capture.get_capturer(window), WindowPixelsCapturer)


def test_lure_macros_cover_chinese_and_english_names():
    assert len(LURES) == 6
    for lure in LURES:
        zh = macro(lure, english=False)
        en = macro(lure, english=True)
        assert f"/use {lure.zh_name}" in zh and "/use 16" in zh
        assert f"/use {lure.en_name}" in en and "/use 16" in en
