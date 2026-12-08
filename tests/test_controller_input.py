"""コントローラーのボタンをテンキーに割り当てる機能のテスト

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.makedirs(os.path.join(ROOT, "log"), exist_ok=True)

from src.controller_input import (  # noqa: E402
    ButtonCapture, KeyTranslator, PadState, normalize_assignments,
)

ENTRY = {"vendor": 0x1234, "product": 0x5678, "button": 3}
ASSIGN = {"numpad0": ENTRY}


def _pad(buttons: int, vendor: int = 0x1234, device_id: int = 0) -> PadState:
    return PadState(device_id, vendor, 0x5678, buttons)


class NormalizeTest(unittest.TestCase):
    def test_keeps_only_valid_entries(self):
        self.assertEqual(normalize_assignments(None), {})
        self.assertEqual(normalize_assignments({
            "numpad0": ENTRY,
            "numpad1": {"vendor": 1, "product": 2, "button": 33},
            "numpad9": ENTRY,
        }), ASSIGN)
        self.assertEqual(normalize_assignments({"numpad1": {"vendor": 1, "product": 2, "button": True}}), {})


class ButtonCaptureTest(unittest.TestCase):
    def test_returns_newly_pressed_button(self):
        capture = ButtonCapture()
        self.assertIsNone(capture.feed([_pad(0)]))
        self.assertEqual(capture.feed([_pad(0b100)]), ENTRY)

    def test_ignores_button_held_from_the_start_until_released(self):
        capture = ButtonCapture()
        self.assertIsNone(capture.feed([_pad(0b100)]))
        self.assertIsNone(capture.feed([_pad(0b100)]))
        self.assertIsNone(capture.feed([_pad(0)]))
        self.assertEqual(capture.feed([_pad(0b100)]), ENTRY)


class KeyTranslatorTest(unittest.TestCase):
    def setUp(self):
        self.sent: list = []
        self.translator = KeyTranslator(lambda key, down: self.sent.append((key, down)))
        self.translator.update(ASSIGN, [_pad(0)])

    def test_press_and_release_are_sent_once(self):
        for buttons in (0b100, 0b100, 0, 0):
            self.translator.update(ASSIGN, [_pad(buttons)])
        self.assertEqual(self.sent, [("numpad0", True), ("numpad0", False)])

    def test_other_button_and_other_device_are_ignored(self):
        self.translator.update(ASSIGN, [_pad(0b010), _pad(0b100, vendor=1, device_id=1)])
        self.assertEqual(self.sent, [])

    def test_pause_releases_and_waits_for_button_release(self):
        self.translator.update(ASSIGN, [_pad(0b100)])
        self.translator.update(ASSIGN, [_pad(0b100)], paused=True)
        self.translator.update(ASSIGN, [_pad(0b100)])
        self.assertEqual(self.sent, [("numpad0", True), ("numpad0", False)])
        self.translator.update(ASSIGN, [_pad(0)])
        self.translator.update(ASSIGN, [_pad(0b100)])
        self.assertEqual(self.sent[-1], ("numpad0", True))

    def test_button_held_while_assignment_changes_is_not_sent(self):
        self.translator.update({"numpad1": ENTRY}, [_pad(0b100)])
        self.translator.update({"numpad1": ENTRY}, [_pad(0b100)])
        self.assertEqual(self.sent, [])

    def test_unplug_releases_key(self):
        self.translator.update(ASSIGN, [_pad(0b100)])
        self.translator.update(ASSIGN, [])
        self.assertEqual(self.sent[-1], ("numpad0", False))

    def test_release_all(self):
        self.translator.update(ASSIGN, [_pad(0b100)])
        self.translator.release_all()
        self.assertEqual(self.sent[-1], ("numpad0", False))


if __name__ == "__main__":
    unittest.main()
