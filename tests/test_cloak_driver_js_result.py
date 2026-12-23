# -*- coding: utf-8 -*-
import unittest

from core.cloakbrowser_driver import CloakElement, CloakSeleniumDriver


class _FakeElementHandle:
    def __init__(self, element_id="el"):
        self.element_id = element_id
        self.disposed = False

    def as_element(self):
        return self

    def dispose(self):
        self.disposed = True


class _FakeJSHandle:
    def __init__(self, kind="other", json_value=None, props=None, element=None):
        self.kind = kind
        self.json_value_data = json_value
        self.props = props or {}
        self.element = element
        self.disposed = False

    def as_element(self):
        return self.element

    def evaluate(self, expression):
        return self.kind

    def get_properties(self):
        return self.props

    def json_value(self):
        return self.json_value_data

    def dispose(self):
        self.disposed = True


class CloakJSResultUnwrapTests(unittest.TestCase):
    def test_nested_dom_elements_become_cloak_elements(self):
        page = object()
        button = _FakeElementHandle("button")
        input_el = _FakeElementHandle("input")
        plain = _FakeJSHandle(json_value=3)
        array_handle = _FakeJSHandle(
            kind="array",
            props={
                "0": _FakeJSHandle(element=input_el),
                "1": plain,
            },
            json_value=["ref: <Node>", 3],
        )
        root = _FakeJSHandle(
            kind="object",
            props={
                "ok": _FakeJSHandle(json_value=True),
                "button": _FakeJSHandle(element=button),
                "arr": array_handle,
            },
            json_value={"ok": True, "button": "ref: <Node>", "arr": ["ref: <Node>", 3]},
        )

        result = CloakSeleniumDriver._unwrap_js_result(page, root)

        self.assertTrue(result["ok"])
        self.assertIsInstance(result["button"], CloakElement)
        self.assertIs(result["button"].handle, button)
        self.assertIsInstance(result["arr"][0], CloakElement)
        self.assertIs(result["arr"][0].handle, input_el)
        self.assertEqual(result["arr"][1], 3)
        self.assertTrue(root.disposed)
        self.assertFalse(button.disposed)
        self.assertFalse(input_el.disposed)
        self.assertTrue(plain.disposed)

    def test_top_level_dom_element_is_retained(self):
        page = object()
        button = _FakeElementHandle("button")
        root = _FakeJSHandle(element=button)
        result = CloakSeleniumDriver._unwrap_js_result(page, root)
        self.assertIsInstance(result, CloakElement)
        self.assertIs(result.handle, button)
        self.assertFalse(root.disposed)

    def test_plain_json_result_uses_fast_path(self):
        page = object()
        root = _FakeJSHandle(
            kind="object",
            json_value={"ok": True, "items": [1, 2, 3]},
            props={"unexpected": _FakeJSHandle(json_value="never")},
        )
        result = CloakSeleniumDriver._unwrap_js_result(page, root)
        self.assertEqual(result, {"ok": True, "items": [1, 2, 3]})
        self.assertTrue(root.disposed)


if __name__ == "__main__":
    unittest.main()
