# -*- coding: utf-8 -*-
import unittest

from core.cloakbrowser_driver import CloakElement


class _FakeKeyboard:
    def __init__(self):
        self.calls = []

    def down(self, key):
        self.calls.append(("down", key))

    def up(self, key):
        self.calls.append(("up", key))

    def press(self, key):
        self.calls.append(("press", key))

    def type(self, text):
        self.calls.append(("type", text))


class _FakePage:
    def __init__(self):
        self.keyboard = _FakeKeyboard()


class _FakeLocator:
    def __init__(self, focus_state="range_end"):
        self.focus_state = focus_state
        self.fill_calls = []

    def evaluate(self, expression, arg=None, timeout=None):
        return self.focus_state

    def fill(self, value, timeout=None):
        self.fill_calls.append(value)


class CloakElementSendKeysTests(unittest.TestCase):
    def _element(self, focus_state="range_end"):
        page = _FakePage()
        locator = _FakeLocator(focus_state=focus_state)
        return page, locator, CloakElement(page, locator=locator)

    def test_humanized_chunks_append_in_order_without_fill(self):
        page, locator, el = self._element()
        for chunk in ("cr83", "ab10@", "outlook", ".com"):
            el.send_keys(chunk)
        self.assertEqual(
            page.keyboard.calls,
            [
                ("type", "cr83"),
                ("type", "ab10@"),
                ("type", "outlook"),
                ("type", ".com"),
            ],
        )
        self.assertEqual(locator.fill_calls, [])

    def test_control_a_and_backspace_are_sent_as_real_keys(self):
        page, _, el = self._element(focus_state="active")
        el.send_keys("\ue009", "a")
        el.send_keys("\ue003")
        self.assertEqual(
            page.keyboard.calls,
            [
                ("down", "Control"),
                ("press", "a"),
                ("up", "Control"),
                ("press", "Backspace"),
            ],
        )

    def test_literal_word_control_is_typed_not_treated_as_modifier(self):
        page, _, el = self._element(focus_state="active")
        el.send_keys("control")
        self.assertEqual(page.keyboard.calls, [("type", "control")])

    def test_email_focus_falls_back_to_end_key(self):
        page, _, el = self._element(focus_state="plain")
        el.send_keys("x")
        self.assertEqual(page.keyboard.calls, [("press", "End"), ("type", "x")])

    def test_enter_newline_maps_to_enter_key(self):
        page, _, el = self._element(focus_state="active")
        el.send_keys("a\nb")
        self.assertEqual(
            page.keyboard.calls,
            [("type", "a"), ("press", "Enter"), ("type", "b")],
        )


if __name__ == "__main__":
    unittest.main()
