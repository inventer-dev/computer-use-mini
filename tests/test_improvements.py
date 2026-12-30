#!/usr/bin/env python3
"""Offline tests for the 2026 improvement pass."""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cu_mini
import fast_tools

_spec = importlib.util.spec_from_file_location(
    "dsh_validate", ROOT / "dsh-plugin" / "validate.py")
dsh_validate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dsh_validate)

CONFIRMED_CLICK = {
    "content": [{"type": "text", "text": "ok"}],
    "structuredContent": {"result": {"effect": "confirmed"}},
}


class ScreenOptionsTests(unittest.TestCase):
    def test_screen_schema_and_payload_include_image_options(self):
        schema = next(t for t in cu_mini.TOOLS if t["name"] == "screen")["inputSchema"]
        for key in ("screenshot_format", "screenshot_quality", "max_image_dimension"):
            self.assertIn(key, schema["properties"])
        state = {"snapshot_id": "s1234abcd", "tree_markdown": ""}
        with patch.object(cu_mini, "resolve_pid", return_value=42):
            with patch.object(cu_mini, "cua_call", return_value=state) as driver:
                result = cu_mini.call_tool("screen", {
                    "window_id": 12, "image": True,
                    "screenshot_format": "jpeg", "screenshot_quality": 80,
                    "max_image_dimension": 1024,
                })
        self.assertFalse(result.get("isError"))
        payload = driver.call_args.args[1]
        self.assertEqual(payload["screenshot_format"], "jpeg")
        self.assertEqual(payload["screenshot_quality"], 80)
        self.assertEqual(payload["max_image_dimension"], 1024)
        self.assertTrue(payload["include_screenshot"])
        self.assertEqual(payload["pid"], 42)

    def test_invalid_image_options_never_reach_driver(self):
        cases = [
            {"screenshot_format": "gif"},
            {"screenshot_quality": 0},
            {"screenshot_quality": 96},
            {"screenshot_quality": True},
            {"max_image_dimension": -1},
            {"max_image_dimension": True},
        ]
        for extra in cases:
            with self.subTest(extra=extra):
                with patch.object(cu_mini, "cua_call") as driver:
                    result = cu_mini.call_tool("screen", dict({"window_id": 12}, **extra))
                self.assertTrue(result["isError"])
                self.assertIn("error", result["structuredContent"])
                driver.assert_not_called()

    def test_mcp_boundary_adds_structured_error(self):
        response = cu_mini.handle({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "no_such_tool", "arguments": {}},
        })
        result = response["result"]
        self.assertTrue(result["isError"])
        self.assertIn("error", result["structuredContent"])


class NativeBatchTests(unittest.TestCase):
    def setUp(self):
        self.steps = [
            {"name": "click", "arguments": {"element": "s1234abcd:3"}},
            {"name": "type", "arguments": {"text": "hello"}},
        ]

    def test_native_batch_maps_steps_and_reports_completion(self):
        driver_result = {
            "ok": True, "executed": 2,
            "steps": [{"ok": True, "message": "clicked"},
                      {"ok": True, "message": "Seen: the field shows the text"}],
        }
        with patch.object(cu_mini, "resolve_pid", return_value=42):
            with patch.object(cu_mini, "cua_call", return_value=driver_result) as driver:
                result = cu_mini.call_tool("execute_batch", {
                    "window_id": 12, "steps": self.steps, "native": True,
                })
        self.assertFalse(result.get("isError"))
        self.assertEqual(result["structuredContent"]["completed"], 2)
        self.assertTrue(result["structuredContent"]["native"])
        payload = driver.call_args.args[1]
        self.assertEqual(payload["pid"], 42)
        self.assertEqual(payload["window_id"], 12)
        self.assertEqual(payload["observe"], {})
        self.assertEqual(payload["steps"][0],
                         {"tool": "click", "args": {"element_token": "s1234abcd:3"}})
        self.assertEqual(payload["steps"][1],
                         {"tool": "type_text", "args": {"text": "hello"}})

    def test_unknown_run_steps_falls_back_before_execution(self):
        sentinel = {"structuredContent": {"completed": 2}}
        with patch.object(cu_mini, "resolve_pid", return_value=42):
            with patch.object(cu_mini, "cua_call", side_effect=RuntimeError("unknown tool: run_steps")):
                with patch.object(fast_tools, "execute_batch", return_value=sentinel) as fallback:
                    result = cu_mini.call_tool("execute_batch", {
                        "window_id": 12, "steps": self.steps, "native": True,
                    })
        self.assertIs(result, sentinel)
        fallback.assert_called_once()

    def test_execution_failure_never_falls_back_or_retries(self):
        driver_result = {"ok": False, "executed": 1, "failed_step": 0,
                         "detail": "denied", "isError": True}
        with patch.object(cu_mini, "resolve_pid", return_value=42):
            with patch.object(cu_mini, "cua_call", return_value=driver_result):
                with patch.object(fast_tools, "execute_batch") as fallback:
                    result = cu_mini.call_tool("execute_batch", {
                        "window_id": 12, "steps": self.steps, "native": True,
                    })
        self.assertTrue(result["isError"])
        self.assertIn("denied", result["structuredContent"]["error"])
        fallback.assert_not_called()

    def test_unconfirmed_native_step_is_an_error(self):
        driver_result = {"ok": True, "executed": 1,
                         "steps": [{"ok": True, "message": "Sent, effect not verified"}]}
        with patch.object(cu_mini, "resolve_pid", return_value=42):
            with patch.object(cu_mini, "cua_call", return_value=driver_result):
                result = cu_mini.call_tool("execute_batch", {
                    "window_id": 12, "steps": self.steps[:1], "native": True,
                })
        self.assertTrue(result["isError"])
        self.assertIn("unconfirmed", result["structuredContent"]["error"])

    def test_incomplete_or_unconfirmed_native_results_are_errors(self):
        results = [
            {"ok": True, "executed": 1, "steps": []},
            {"ok": True, "executed": 1, "steps": [{"message": "missing ok"}]},
        ]
        for driver_result in results:
            with self.subTest(driver_result=driver_result):
                with patch.object(cu_mini, "resolve_pid", return_value=42):
                    with patch.object(cu_mini, "cua_call", return_value=driver_result):
                        result = cu_mini.call_tool("execute_batch", {
                            "window_id": 12, "steps": self.steps[:1], "native": True,
                        })
                self.assertTrue(result["isError"])

    def test_polling_step_uses_safe_local_executor(self):
        sentinel = {"structuredContent": {"completed": 1}}
        steps = [{"name": "wait_for", "arguments": {"text": "ready"}}]
        with patch.object(cu_mini, "cua_call") as driver:
            with patch.object(fast_tools, "execute_batch", return_value=sentinel) as fallback:
                result = cu_mini.call_tool("execute_batch", {
                    "window_id": 12, "steps": steps, "native": True,
                })
        self.assertIs(result, sentinel)
        fallback.assert_called_once()
        driver.assert_not_called()

    def test_native_flag_must_be_boolean(self):
        with patch.object(cu_mini, "cua_call") as driver:
            result = cu_mini.call_tool("execute_batch", {
                "window_id": 12, "steps": self.steps, "native": "yes",
            })
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["error"], "native must be boolean")
        driver.assert_not_called()


class ClickRereadTests(unittest.TestCase):
    def test_fresh_capture_rereads_and_uses_new_capture_id(self):
        access = {"snapshot_id": "s1234abcd", "tree_markdown": ""}
        truncated = {"snapshot_id": "s1234abcd", "tree_markdown": "", "truncated": True,
                     "capture_id": "old", "screenshot_png_b64": "old-image",
                     "screenshot_width": 1000, "screenshot_height": 500}
        complete = {"snapshot_id": "s1234abcd", "tree_markdown": "", "truncated": False,
                    "capture_id": "new", "screenshot_png_b64": "new-image",
                    "screenshot_width": 1000, "screenshot_height": 500}
        with patch.object(cu_mini.sys, "platform", "darwin"):
            with patch.object(cu_mini, "resolve_pid", return_value=42):
                with patch.object(cu_mini, "cua_call", side_effect=[access, truncated, complete]) as driver:
                    with patch.object(cu_mini, "local_vision_ocr", return_value=[
                        {"text": "Save", "box": {"x": 0.1, "y": 0.2,
                                                  "width": 0.2, "height": 0.1}},
                    ]) as ocr:
                        with patch.object(cu_mini, "call_tool", return_value=CONFIRMED_CLICK) as click:
                            result = cu_mini._click_text({"window_id": 12, "text": "Save"})
        self.assertFalse(result.get("isError"))
        self.assertEqual(result["structuredContent"]["source"], "vision")
        self.assertEqual(result["structuredContent"]["capture_id"], "new")
        self.assertEqual(driver.call_count, 3)
        ocr.assert_called_once_with("new-image", "Save", False)
        click.assert_called_once_with("click", {
            "window_id": 12, "x": 200, "y": 375, "capture_id": "new",
        })


class CoordinateSpaceTests(unittest.TestCase):
    def test_screen_exposes_coordinate_metadata(self):
        state = {"snapshot_id": "s1234abcd", "tree_markdown": "",
                 "coordinate_space": {"width": 639, "height": 401},
                 "screenshot_width": 639, "screenshot_height": 401}
        with patch.object(cu_mini, "resolve_pid", return_value=42):
            with patch.object(cu_mini, "cua_call", return_value=state):
                result = cu_mini.call_tool("screen", {"window_id": 12, "image": False})
        structured = result["structuredContent"]
        self.assertEqual(structured["coordinate_space"], {"width": 639, "height": 401})
        self.assertEqual(structured["screenshot_width"], 639)
        self.assertEqual(structured["screenshot_height"], 401)

    def test_click_forwards_coordinate_space_and_float_coordinates(self):
        with patch.object(cu_mini, "resolve_pid", return_value=42):
            with patch.object(cu_mini, "cua_call", return_value={}) as driver:
                result = cu_mini.call_tool("click", {
                    "window_id": 12, "x": 1.5, "y": 2.5,
                    "coordinate_space": {"width": 639, "height": 401},
                })
        self.assertFalse(result.get("isError"))
        payload = driver.call_args.args[1]
        self.assertEqual(payload["x"], 1.5)
        self.assertEqual(payload["y"], 2.5)
        self.assertEqual(payload["coordinate_space"], {"width": 639, "height": 401})

    def test_batch_accepts_float_coordinates_and_coordinate_space(self):
        catalog = {t["name"]: t["inputSchema"] for t in cu_mini.TOOLS}
        step = {"name": "click", "arguments": {
            "x": 1.5, "y": 2.5, "coordinate_space": {"width": 639, "height": 401},
        }}
        self.assertTrue(fast_tools.valid_step(step, catalog))

    def test_swipe_forwards_capture_and_coordinate_space(self):
        state = {"snapshot_id": "s1234abcd", "tree_markdown": "",
                 "capture_id": "capture", "screenshot_width": 100, "screenshot_height": 200,
                 "coordinate_space": {"width": 100, "height": 200}}
        with patch.object(cu_mini, "resolve_pid", return_value=42):
            with patch.object(cu_mini, "cua_call", side_effect=[state, {}]) as driver:
                result = cu_mini.call_tool("swipe", {
                    "window_id": 12, "direction": "up", "duration_ms": 50, "distance": 0.1,
                })
        self.assertFalse(result.get("isError"))
        payload = driver.call_args_list[1].args[1]
        self.assertEqual(payload["capture_id"], "capture")
        self.assertEqual(payload["coordinate_space"], {"width": 100, "height": 200})


class PortabilityDocumentationTests(unittest.TestCase):
    def test_native_macos_limitations_are_explicit(self):
        readme = (ROOT / "README.md").read_text()
        self.assertIn("macOS es la plataforma con soporte completo", readme)
        self.assertIn("`displays`, `screenshot`, `scroll_smooth`", readme)
        for name in ("displays", "screenshot", "scroll_smooth"):
            tool = next(t for t in cu_mini.TOOLS if t["name"] == name)
            self.assertIn("Solo macOS", tool["description"])

    def test_ci_runs_offline_tests_on_macos_and_linux(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
        self.assertIn("macos-13", workflow)
        self.assertIn("ubuntu-22.04", workflow)
        self.assertIn("python -m unittest discover -s tests -p 'test*.py'", workflow)
        self.assertIn("dsh-plugin/validate.py", workflow)


class DshValidatorTests(unittest.TestCase):
    def _fixture(self, root: Path, driver_version: str = "0.90.0"):
        root.mkdir()
        (root / "cu_mini.py").write_text("# test\n")
        (root / "start-daemon.sh").write_text("#!/bin/sh\n")
        driver = root.parent / "cua-driver"
        driver.write_text(f"#!/bin/sh\necho 'cua-driver {driver_version}'\n")
        driver.chmod(0o755)
        return driver

    def test_valid_configuration_passes(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "repo"
            driver = self._fixture(root)
            env = {
                "COMPUTER_USE_MINI_ROOT": str(root),
                "PYTHON": sys.executable,
                "CU_DRIVER": str(driver),
                "CU_SOCKET": str(base / "cu.sock"),
                "HOME": str(base),
            }
            self.assertEqual(dsh_validate.validate(env), [])

    def test_missing_files_old_driver_and_relative_socket_are_reported(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "missing"
            driver = self._fixture(base / "fixture", "0.52.0")
            env = {
                "COMPUTER_USE_MINI_ROOT": str(root),
                "PYTHON": sys.executable,
                "CU_DRIVER": str(driver),
                "CU_SOCKET": "relative.sock",
                "HOME": str(base),
            }
            errors = dsh_validate.validate(env)
            self.assertTrue(any("cu_mini.py" in error for error in errors))
            self.assertTrue(any("start-daemon.sh" in error for error in errors))
            self.assertTrue(any("0.88" in error for error in errors))
            self.assertTrue(any("ruta absoluta" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
