"""HID ゲームコントローラーのボタンを、テンキー 0 / 1 のキー入力に変換する

コントローラーは Windows 標準のジョイスティック API (winmm) で読むので、ゲーム画面が前面でも読める。
キー入力は SendInput で送る。ボタンを押している間はキーを押したままにし、離すとキーも離す
(1 回の操作に 1 回の入力だけを送る。連打や自動操作はしない)。

割り当ては {"numpad0": {"vendor": VID, "product": PID, "button": ボタン番号 (1 始まり)}, ...} の形で扱う。
ジョイスティックの番号は抜き差しで変わるため、VID / PID で機器を見分ける。
"""
from __future__ import annotations

import ctypes
import threading
import time
import traceback
from ctypes import wintypes
from typing import Callable, NamedTuple

from src.logger import get_logger

logger = get_logger(__name__)

# 割り当て先のキー: 名前 → (仮想キーコード, スキャンコード)
TARGET_KEYS = {
    "numpad0": (0x60, 0x52),
    "numpad1": (0x61, 0x4F),
}
MAX_BUTTONS = 32

_POLL_INTERVAL = 0.005      # ボタンを読む間隔 (秒)
_RESCAN_INTERVAL = 2.0      # 接続されている機器を調べ直す間隔 (秒)。未接続の番号を読むのは遅い
_JOY_RETURNBUTTONS = 0x80
_KEYEVENTF_KEYUP = 0x0002
_INPUT_KEYBOARD = 1


class PadState(NamedTuple):
    """コントローラー 1 台分の読み取り結果"""
    device_id: int      # winmm のジョイスティック番号
    vendor: int
    product: int
    buttons: int        # 押されているボタンのビット列 (bit0 = ボタン 1)


def normalize_assignments(value) -> dict:
    """設定ファイルから読んだ割り当てのうち、正しい形のものだけを返す。"""
    result: dict = {}
    if not isinstance(value, dict):
        return result
    for key in TARGET_KEYS:
        entry = value.get(key)
        if not isinstance(entry, dict):
            continue
        numbers = [entry.get(name) for name in ("vendor", "product", "button")]
        if any(type(n) is not int for n in numbers):
            continue
        vendor, product, button = numbers
        if 0 <= vendor <= 0xFFFF and 0 <= product <= 0xFFFF and 1 <= button <= MAX_BUTTONS:
            result[key] = {"vendor": vendor, "product": product, "button": button}
    return result


# ----------------------------------------------------------------------
# Windows API
# ----------------------------------------------------------------------

class _JOYINFOEX(ctypes.Structure):
    _fields_ = [(name, wintypes.DWORD) for name in (
        "dwSize", "dwFlags", "dwXpos", "dwYpos", "dwZpos", "dwRpos", "dwUpos", "dwVpos",
        "dwButtons", "dwButtonNumber", "dwPOV", "dwReserved1", "dwReserved2",
    )]


class _JOYCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("szPname", wintypes.WCHAR * 32),
        ("ranges", wintypes.UINT * 19),     # 軸の範囲・ボタン数など (使わない)
        ("szRegKey", wintypes.WCHAR * 32),
        ("szOEMVxD", wintypes.WCHAR * 260),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUTUNION(ctypes.Union):
    # INPUT の大きさは一番大きい MOUSEINPUT で決まるので、使わなくても含める
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class JoystickReader:
    """接続されているコントローラーのボタンの状態を読む。"""

    def __init__(self):
        # 他モジュールの argtypes 設定と干渉しないよう、専用のインスタンスを使う
        self._winmm = ctypes.WinDLL("winmm")
        self._devices: dict[int, tuple[int, int]] = {}  # ジョイスティック番号 → (VID, PID)
        self._next_scan = 0.0

    def _read_buttons(self, device_id: int) -> int | None:
        info = _JOYINFOEX()
        info.dwSize = ctypes.sizeof(info)
        info.dwFlags = _JOY_RETURNBUTTONS
        if self._winmm.joyGetPosEx(device_id, ctypes.byref(info)) != 0:
            return None
        return info.dwButtons

    def _scan(self) -> None:
        devices = {}
        for device_id in range(self._winmm.joyGetNumDevs()):
            if self._read_buttons(device_id) is None:
                continue
            caps = _JOYCAPSW()
            if self._winmm.joyGetDevCapsW(
                    ctypes.c_size_t(device_id), ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                devices[device_id] = (caps.wMid, caps.wPid)
        self._devices = devices

    def read(self, wanted: set[tuple[int, int]] | None = None) -> list[PadState]:
        """接続中のコントローラーの状態を返す。

        wanted (VID, PID の組) を指定すると、すべて見つかっている間は機器を調べ直さない。
        """
        now = time.monotonic()
        missing = wanted is None or not wanted <= set(self._devices.values())
        if missing and now >= self._next_scan:
            self._scan()
            self._next_scan = now + _RESCAN_INTERVAL
        states = []
        for device_id, (vendor, product) in list(self._devices.items()):
            buttons = self._read_buttons(device_id)
            if buttons is None:     # 抜かれた
                del self._devices[device_id]
                continue
            states.append(PadState(device_id, vendor, product, buttons))
        return states


def send_key(name: str, down: bool) -> None:
    """テンキーの押下 / 解放を送る。

    仮想キーコードとスキャンコードの両方を指定し、どちらを読むアプリでもテンキーとして扱われるようにする。
    管理者権限で動いているアプリには、このツールも管理者権限でないと届かない。
    """
    vk, scan = TARGET_KEYS[name]
    event = _INPUT(type=_INPUT_KEYBOARD)
    event.u.ki = _KEYBDINPUT(vk, scan, 0 if down else _KEYEVENTF_KEYUP, 0, 0)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    if user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(event)) != 1:
        logger.warning("キー入力を送れませんでした: %s (error=%s)", name, ctypes.get_last_error())


# ----------------------------------------------------------------------
# 割り当ての取得と、キー入力への変換
# ----------------------------------------------------------------------

class ButtonCapture:
    """割り当ての入力待ち。待ち始めてから新しく押されたボタンを 1 つ返す。"""

    def __init__(self):
        self._held: dict[int, int] = {}  # ジョイスティック番号 → 前から押されたままのボタン

    def feed(self, states: list[PadState]) -> dict | None:
        """読み取り結果を渡す。新しく押されたボタンがあれば、その割り当てを返す。"""
        for state in states:
            held = self._held.get(state.device_id, state.buttons)
            pressed = state.buttons & ~held
            self._held[state.device_id] = held & state.buttons
            if pressed:
                button = (pressed & -pressed).bit_length()  # 一番小さい番号
                return {"vendor": state.vendor, "product": state.product, "button": button}
        return None


class KeyTranslator:
    """ボタンの状態から、テンキーの押下 / 解放を決める。"""

    def __init__(self, send: Callable[[str, bool], None]):
        self._send = send
        self._down: set[str] = set()      # 押下を送ってまだ離していないキー
        self._blocked: set[str] = set()   # ボタンがいったん離されるまで反応しないキー
        self._assignments: dict | None = None

    def update(self, assignments: dict, states: list[PadState], paused: bool = False) -> None:
        pressed = {
            key for key, entry in assignments.items()
            if any(
                (s.vendor, s.product) == (entry["vendor"], entry["product"])
                and s.buttons & (1 << (entry["button"] - 1))
                for s in states
            )
        }
        # 停止中や割り当ての変更直後に押されているボタンは、離すまで入力にしない
        # (割り当てに使ったボタンが、そのまま入力されないように)
        changed = assignments != self._assignments
        self._assignments = assignments
        if paused or changed:
            self._blocked |= pressed
        self._blocked &= pressed
        wanted = set() if paused else pressed - self._blocked
        for key in sorted(self._down - wanted):
            self._send(key, False)
        for key in sorted(wanted - self._down):
            self._send(key, True)
        self._down = wanted

    def release_all(self) -> None:
        for key in sorted(self._down):
            self._send(key, False)
        self._down = set()


class ControllerKeyMapper:
    """別スレッドでコントローラーを読み、割り当てに従ってテンキーを入力する。

    割り当てが無い間はスレッドを動かさない。
    """

    def __init__(self):
        self._assignments: dict = {}
        self._paused = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def set_assignments(self, assignments) -> None:
        self._assignments = normalize_assignments(assignments)
        if not self._assignments:
            self.stop()
        elif self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="controller-key", daemon=True)
            self._thread.start()

    def set_paused(self, paused: bool) -> None:
        """入力の変換を一時停止する (割り当ての設定中など)。"""
        self._paused = paused

    def stop(self) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._thread = None

    def _run(self) -> None:
        translator = KeyTranslator(send_key)
        try:
            reader = JoystickReader()
            while not self._stop.is_set():
                assignments = self._assignments
                wanted = {(e["vendor"], e["product"]) for e in assignments.values()}
                translator.update(assignments, reader.read(wanted), self._paused)
                time.sleep(_POLL_INTERVAL)
        except Exception:
            logger.error(traceback.format_exc())
        finally:
            translator.release_all()
