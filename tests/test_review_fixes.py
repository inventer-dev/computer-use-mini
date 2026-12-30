#!/usr/bin/env python3
"""Offline regression tests for the review findings."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "benchmarks"))

import cu_mini
import fast_tools
from benchmark_local_model import stream_completion


class ClickTextSafetyTests(unittest.TestCase):
    def test_accessibility_error_with_partial_tree_never_clicks_or_ocr(self):
        state = {
            "isError": True,
            "text": "read failed",
            "snapshot_id": "s1234abcd",
            "tree_markdown": '[3] AXButton "Save"',
        }
        with patch.object(cu_mini, "resolve_pid", return_value=42):
            with patch.object(cu_mini, "cua_call", return_value=state):
                with patch.object(cu_mini, "call_tool") as click:
                    with patch.object(cu_mini, "local_vision_ocr") as ocr:
                        result = cu_mini._click_text({"window_id": 12, "text": "Save"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["status"], "error")
        click.assert_not_called()
        ocr.assert_not_called()

    def test_accessibility_refusal_with_partial_tree_never_clicks(self):
        state = {
            "refusal": {"message": "target_occluded"},
            "snapshot_id": "s1234abcd",
            "tree_markdown": '[3] AXButton "Save"',
        }
        with patch.object(cu_mini, "resolve_pid", return_value=42):
            with patch.object(cu_mini, "cua_call", return_value=state):
                with patch.object(cu_mini, "call_tool") as click:
                    result = cu_mini._click_text({"window_id": 12, "text": "Save"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["message"], "target_occluded")
        click.assert_not_called()

    def test_screenshot_error_with_partial_capture_never_ocr_or_clicks(self):
        access = {"snapshot_id": "s1234abcd", "tree_markdown": ""}
        fresh = {
            "isError": True,
            "text": "capture failed",
            "capture_id": "capture-partial",
            "screenshot_png_b64": "image",
            "screenshot_width": 1000,
            "screenshot_height": 500,
        }
        with patch.object(cu_mini.sys, "platform", "darwin"):
            with patch.object(cu_mini, "resolve_pid", return_value=42):
                with patch.object(cu_mini, "cua_call", side_effect=[access, fresh]):
                    with patch.object(cu_mini, "local_vision_ocr") as ocr:
                        with patch.object(cu_mini, "call_tool") as click:
                            result = cu_mini._click_text({"window_id": 12, "text": "Save"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["status"], "error")
        ocr.assert_not_called()
        click.assert_not_called()

    def test_screenshot_refusal_with_partial_capture_is_also_rejected(self):
        access = {"snapshot_id": "s1234abcd", "tree_markdown": ""}
        fresh = {
            "refusal": {"message": "capture_unavailable"},
            "capture_id": "capture-partial",
            "screenshot_png_b64": "image",
            "screenshot_width": 1000,
            "screenshot_height": 500,
        }
        with patch.object(cu_mini.sys, "platform", "darwin"):
            with patch.object(cu_mini, "resolve_pid", return_value=42):
                with patch.object(cu_mini, "cua_call", side_effect=[access, fresh]):
                    with patch.object(cu_mini, "local_vision_ocr") as ocr:
                        with patch.object(cu_mini, "call_tool") as click:
                            result = cu_mini._click_text({"window_id": 12, "text": "Save"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["message"], "capture_unavailable")
        ocr.assert_not_called()
        click.assert_not_called()


class AccessibilityParsingTests(unittest.TestCase):
    def test_serialized_row_body_is_not_a_visible_label(self):
        tree = '[3] AXButton "Save" [id=button actions=[press]]'
        self.assertEqual(cu_mini.exact_accessibility_matches(
            tree, "s1234abcd", 'AXButton "Save"'), [])
        self.assertEqual(cu_mini.exact_accessibility_matches(
            tree, "s1234abcd", "Save")[0]["token"], "s1234abcd:3")

    def test_help_and_action_metadata_are_not_labels(self):
        tree = '[3] AXButton [help="Save" actions=[press]]'
        for target in ("Save", '[help="Save"', "[actions=[press]]"):
            with self.subTest(target=target):
                self.assertEqual(cu_mini.exact_accessibility_matches(
                    tree, "s1234abcd", target), [])

    def test_bare_label_is_supported_without_accepting_metadata(self):
        tree = "[3] AXButton Save [actions=[press]]"
        self.assertEqual(cu_mini.exact_accessibility_matches(
            tree, "s1234abcd", "Save")[0]["token"], "s1234abcd:3")
        self.assertEqual(cu_mini.exact_accessibility_matches(
            tree, "s1234abcd", "[actions=[press]]"), [])

    def test_bracket_in_bare_label_does_not_truncate_the_label(self):
        bare = "[3] AXButton Save [draft]"
        self.assertEqual(cu_mini.exact_accessibility_matches(
            bare, "s1234abcd", "Save"), [])
        quoted = '[3] AXButton "Save [draft]" [id=button]'
        self.assertEqual(cu_mini.exact_accessibility_matches(
            quoted, "s1234abcd", "Save [draft]")[0]["token"], "s1234abcd:3")


class WaitForTests(unittest.TestCase):
    def test_wait_for_searches_full_tree_and_screen_marks_local_truncation(self):
        tree = "x" * 20050 + "\nready"
        state = {"snapshot_id": "s1234abcd", "tree_markdown": tree}
        with patch.object(cu_mini, "resolve_pid", return_value=1):
            with patch.object(cu_mini, "cua_call", return_value=state):
                result = cu_mini.call_tool("wait_for", {
                    "window_id": 1, "text": "ready", "timeout_ms": 0,
                })
                screen = cu_mini.call_tool("screen", {"window_id": 1, "image": False})
        self.assertTrue(result["structuredContent"]["found"])
        self.assertTrue(screen["structuredContent"]["truncated"])
        self.assertLessEqual(len(screen["structuredContent"]["tree"]), 20000)

    def test_wait_for_still_accepts_structured_only_results(self):
        response = {"structuredContent": {
            "snapshot_id": "s1234abcd", "tree": "ready",
        }}
        result = fast_tools.wait_for(1, "ready", 0, lambda *_: response)
        self.assertTrue(result["structuredContent"]["found"])


class GuideShapeTests(unittest.TestCase):
    def setUp(self):
        cu_mini._GUIDE_CACHE.update({"t": 0.0, "v": None})

    def test_invalid_documents_return_structured_errors(self):
        payloads = [[], None, {"tools": {}}, {"tools": [None]},
                    {"tools": [{"name": 1}]}]
        for payload in payloads:
            with self.subTest(payload=payload):
                cu_mini._GUIDE_CACHE.update({"t": 0.0, "v": None})
                fake = Mock(returncode=0, stdout=json.dumps(payload), stderr="")
                with patch.object(cu_mini.subprocess, "run", return_value=fake):
                    result = cu_mini.call_tool("guide", {})
                self.assertTrue(result["isError"])
                self.assertIn("documentación inválida", result["content"][0]["text"])

    def test_invalid_cached_document_is_not_dereferenced(self):
        cu_mini._GUIDE_CACHE.update({"t": cu_mini.time.time(), "v": []})
        with patch.object(cu_mini.subprocess, "run") as run:
            result = cu_mini.call_tool("guide", {})
        self.assertTrue(result["isError"])
        run.assert_not_called()


class BenchmarkStreamTests(unittest.TestCase):
    def test_done_stops_reads_and_optional_whitespace_and_multiline_are_supported(self):
        lines = [
            b'data:{"choices": [\n',
            b'data: {"delta": {"content": "OK"}}]}\n',
            b'\n',
            b'data: {"usage": {"prompt_tokens": 2, "completion_tokens": 3}}\n',
            b'\n',
            b'data: [DONE]\n',
            b'data: {"choices": [{"delta": {"content": "late"}}]}\n',
        ]

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                for index, line in enumerate(lines):
                    if index > 5:
                        raise AssertionError("read after DONE")
                    yield line

        with patch("benchmark_local_model.urllib.request.urlopen", return_value=Response()):
            result = stream_completion("http://local/v1/chat/completions", "m", "p", 10, {})
        self.assertEqual(result["content_chunks"], 1)
        self.assertEqual(result["prompt_tokens"], 2)
        self.assertEqual(result["completion_tokens"], 3)
        self.assertIsNotNone(result["ttft_seconds"])

    def test_stream_read_errors_become_runtime_error(self):
        class BrokenResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                yield b'data: {"choices": []}\n'
                raise OSError("read failed")

        with patch("benchmark_local_model.urllib.request.urlopen", return_value=BrokenResponse()):
            with self.assertRaises(RuntimeError) as caught:
                stream_completion("http://local/v1/chat/completions", "m", "p", 10, {})
        self.assertIn("endpoint stream failed", str(caught.exception))


class PortabilityAndCompatibilityDocumentationTests(unittest.TestCase):
    def test_dsh_bundle_has_no_machine_specific_paths_or_forced_driver_socket(self):
        config = (ROOT / "dsh-plugin" / "cordis.patch.yml").read_text()
        for forbidden in ("/Users/", "/opt/", "CU_DRIVER:", "CU_SOCKET:"):
            self.assertNotIn(forbidden, config)
        self.assertIn("process.env.COMPUTER_USE_MINI_ROOT", config)
        self.assertIn('process.env.PYTHON || "python3"', config)
        readme = (ROOT / "dsh-plugin" / "README.md").read_text()
        self.assertNotIn("/Users/", readme)
        self.assertNotIn("Documents/Inventer", readme)
        self.assertIn("COMPUTER_USE_MINI_ROOT", readme)

    def test_minimum_driver_version_is_explicit(self):
        readme = (ROOT / "README.md").read_text()
        self.assertIn("0.88 o posterior", readme)
        self.assertIn("requisito mínimo", readme)
        self.assertIn("mcp --legacy-mcp", readme)
        self.assertIn("dump-docs --type mcp", readme)


class SecondReviewSafetyTests(unittest.TestCase):
    def test_truncated_single_match_rereads_and_clicks(self):
        truncated = {"snapshot_id": "s1234abcd",
                     "tree_markdown": '[3] AXButton "Save"', "truncated": True}
        complete = {"snapshot_id": "s1234abcd",
                    "tree_markdown": '[3] AXButton "Save"', "truncated": False}
        confirmed = {"content": [{"type": "text", "text": "ok"}],
                     "structuredContent": {"result": {"effect": "confirmed"}}}
        with patch.object(cu_mini, "resolve_pid", return_value=42):
            with patch.object(cu_mini, "cua_call", side_effect=[truncated, complete]) as driver:
                with patch.object(cu_mini, "call_tool", return_value=confirmed) as click:
                    with patch.object(cu_mini, "local_vision_ocr") as ocr:
                        result = cu_mini._click_text({"window_id": 12, "text": "Save"})
        self.assertFalse(result.get("isError"))
        self.assertEqual(result["structuredContent"]["status"], "clicked")
        self.assertEqual(driver.call_count, 2)
        click.assert_called_once()
        ocr.assert_not_called()

    def test_truncated_after_reread_never_falls_through_to_ocr(self):
        state = {"snapshot_id": "s1234abcd", "tree_markdown": "", "truncated": True}
        with patch.object(cu_mini.sys, "platform", "darwin"):
            with patch.object(cu_mini, "resolve_pid", return_value=42):
                with patch.object(cu_mini, "cua_call", side_effect=[state, state]) as driver:
                    with patch.object(cu_mini, "local_vision_ocr") as ocr:
                        with patch.object(cu_mini, "call_tool") as click:
                            result = cu_mini._click_text({"window_id": 12, "text": "Save"})
        self.assertTrue(result["isError"])
        self.assertEqual(driver.call_count, 2)
        ocr.assert_not_called()
        click.assert_not_called()

    def test_truncated_fresh_capture_never_ocr_after_reread(self):
        access = {"snapshot_id": "s1234abcd", "tree_markdown": ""}
        fresh = {"snapshot_id": "s1234abcd", "tree_markdown": "", "truncated": True,
                 "capture_id": "capture", "screenshot_png_b64": "image"}
        with patch.object(cu_mini.sys, "platform", "darwin"):
            with patch.object(cu_mini, "resolve_pid", return_value=42):
                with patch.object(cu_mini, "cua_call", side_effect=[access, fresh, fresh]) as driver:
                    with patch.object(cu_mini, "local_vision_ocr") as ocr:
                        with patch.object(cu_mini, "call_tool") as click:
                            result = cu_mini._click_text({"window_id": 12, "text": "Save"})
        self.assertTrue(result["isError"])
        self.assertEqual(driver.call_count, 3)
        ocr.assert_not_called()
        click.assert_not_called()

    def test_cua_call_normalizes_nested_envelope_and_empty_errors(self):
        class FakeSession:
            def __init__(self, response):
                self.response = response

            def alive(self):
                return True

            def request(self, *args):
                return self.response

        results = [
            {"structuredContent": {"error": {"message": "denied"}}},
            {"error": {"message": "envelope denied"}, "structuredContent": {}},
            {"refusal": {}, "structuredContent": {}},
        ]
        for result in results:
            with self.subTest(result=result):
                session = FakeSession({"result": result})
                with patch.object(cu_mini, "_DRIVER", session):
                    out = cu_mini.cua_call("click", {})
                self.assertTrue(out["isError"])
                reply = cu_mini.as_content("click", out)
                self.assertTrue(reply["isError"])
                self.assertIn("error", reply["structuredContent"])
        for envelope in ({"error": {}, "result": {}},
                         {"refusal": {}, "result": {}}):
            session = FakeSession(envelope)
            with patch.object(cu_mini, "_DRIVER", session):
                with self.assertRaises(RuntimeError):
                    cu_mini.cua_call("click", {})

    def test_read_guard_uses_presence_not_truthiness(self):
        for error in ({}, "", [], False):
            with self.subTest(error=error):
                result = cu_mini._click_text_read_error({"error": error}, "fallback")
                self.assertTrue(result["isError"])
                self.assertEqual(result["structuredContent"]["status"], "error")

    def test_click_text_rejects_nested_error_and_unconfirmed_click(self):
        state = {"snapshot_id": "s1234abcd", "tree_markdown": '[3] AXButton "Save"'}
        replies = [
            {"content": [{"type": "text", "text": "ERROR: denied"}],
             "structuredContent": {"result": {"error": {"message": "denied"}}}},
            {"content": [{"type": "text", "text": "unverifiable"}],
             "structuredContent": {"result": {"effect": "unverifiable"}}},
        ]
        for reply in replies:
            with self.subTest(reply=reply):
                with patch.object(cu_mini, "resolve_pid", return_value=42):
                    with patch.object(cu_mini, "cua_call", return_value=state):
                        with patch.object(cu_mini, "call_tool", return_value=reply):
                            result = cu_mini._click_text({"window_id": 12, "text": "Save"})
                self.assertTrue(result["isError"])
                self.assertEqual(result["structuredContent"]["status"], "error")

    def test_batch_stops_on_nested_error_or_unconfirmed_click(self):
        replies = [
            {"content": [], "structuredContent": {"result": {"error": {}}}},
            {"content": [], "structuredContent": {"result": {"effect": "unverifiable"}}},
        ]
        for reply in replies:
            with self.subTest(reply=reply):
                calls = []

                def fake_call(name, args):
                    calls.append(name)
                    return reply

                steps = [{"name": "click", "arguments": {"element": "s1234abcd:3"}},
                         {"name": "type", "arguments": {"text": "x"}}]
                result = fast_tools.execute_batch(1, steps, fake_call, cu_mini.TOOLS)
                self.assertTrue(result["isError"])
                self.assertEqual(result["structuredContent"]["completed"], 0)
                self.assertEqual(calls, ["click"])


class SecondReviewParsingTests(unittest.TestCase):
    def test_metadata_without_brackets_is_not_a_label(self):
        tree = '[3] AXButton help="Save" actions=[press]'
        for target in ("Save", 'help="Save"', "actions=[press]"):
            with self.subTest(target=target):
                self.assertEqual(cu_mini.exact_accessibility_matches(
                    tree, "s1234abcd", target), [])

    def test_escaped_quoted_label_is_unescaped_without_fragment_matches(self):
        tree = r'[3] AXButton "Save \"Now\"" [id=button]'
        matches = cu_mini.exact_accessibility_matches(
            tree, "s1234abcd", 'Save "Now"')
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["token"], "s1234abcd:3")
        for fragment in ("Save \\", "Now"):
            with self.subTest(fragment=fragment):
                self.assertEqual(cu_mini.exact_accessibility_matches(
                    tree, "s1234abcd", fragment), [])

    def test_quoted_fragment_after_bare_text_is_not_a_label(self):
        tree = '[3] AXButton Save = "Now"'
        for target in ("Now", 'Save = "Now"', "Save"):
            with self.subTest(target=target):
                self.assertEqual(cu_mini.exact_accessibility_matches(
                    tree, "s1234abcd", target), [])


class SecondReviewGuideTests(unittest.TestCase):
    def test_guide_errors_include_structured_content(self):
        unknown = cu_mini.call_tool("guide", {"topic": "nope"})
        self.assertTrue(unknown["isError"])
        self.assertIn("error", unknown["structuredContent"])
        cu_mini._GUIDE_CACHE.update({"t": 0.0, "v": None})
        fake = Mock(returncode=1, stdout="", stderr="boom")
        with patch.object(cu_mini.subprocess, "run", return_value=fake):
            failed = cu_mini.call_tool("guide", {})
        self.assertTrue(failed["isError"])
        self.assertIn("boom", failed["structuredContent"]["error"])
        cu_mini._GUIDE_CACHE.update({"t": 0.0, "v": None})
        fake = Mock(returncode=0, stdout="null", stderr="")
        with patch.object(cu_mini.subprocess, "run", return_value=fake):
            invalid = cu_mini.call_tool("guide", {})
        self.assertTrue(invalid["isError"])
        self.assertIn("error", invalid["structuredContent"])


if __name__ == "__main__":
    unittest.main()
