#!/usr/bin/env python3
"""Offline unit checks for local text matching and benchmark statistics."""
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
from benchmark_local_model import _summary
from metrics import percentile, summarize


CONFIRMED_CLICK = {
    "content": [{"type": "text", "text": "ok"}],
    "structuredContent": {"result": {"effect": "confirmed"}},
}


class DriverCompatibilityTests(unittest.TestCase):
    def test_session_requests_full_registry_and_current_protocol(self):
        process = Mock()
        process.poll.return_value = None
        with patch.object(cu_mini.subprocess, "Popen", return_value=process) as popen, \
                patch.object(cu_mini._DriverSession, "request", return_value={}) as request, \
                patch.object(cu_mini._DriverSession, "notify"):
            cu_mini._DriverSession()
        command = popen.call_args.args[0]
        self.assertEqual(command[:3], [cu_mini.CUA, "mcp", "--legacy-mcp"])
        self.assertEqual(request.call_args.args[0], "initialize")
        self.assertEqual(request.call_args.args[1]["protocolVersion"],
                         cu_mini.PROTOCOL_FALLBACK)

    def test_initialize_negotiates_a_protocol_supported_by_the_driver(self):
        for requested in ("2024-11-05", "2025-06-18"):
            response = cu_mini.handle({"jsonrpc": "2.0", "id": 1,
                                       "method": "initialize",
                                       "params": {"protocolVersion": requested}})
            self.assertEqual(response["result"]["protocolVersion"], requested)
        response = cu_mini.handle({"jsonrpc": "2.0", "id": 1,
                                   "method": "initialize",
                                   "params": {"protocolVersion": "2026-07-28"}})
        self.assertEqual(response["result"]["protocolVersion"],
                         cu_mini.PROTOCOL_FALLBACK)

    def test_public_element_is_sent_as_driver_element_token(self):
        state = {"snapshot_id": "s1234abcd", "tree_markdown": ""}
        with patch.object(cu_mini, "resolve_pid", return_value=42), \
                patch.object(cu_mini, "cua_call", return_value=state) as driver:
            cu_mini.call_tool("click", {"window_id": 12,
                                        "element": "s1234abcd:3"})
        payload = driver.call_args.args[1]
        self.assertEqual(payload["element_token"], "s1234abcd:3")
        self.assertNotIn("element", payload)
        self.assertEqual(payload["pid"], 42)


class TextMatchingTests(unittest.TestCase):
    def test_accessibility_matching_is_exact_and_whitespace_normalized(self):
        tree = '\n'.join([
            '[3] AXButton "Save"',
            '[4] AXButton "Save As"',
        ])
        matches = cu_mini.exact_accessibility_matches(tree, "s1234abcd", "  save  ")
        self.assertEqual([row["token"] for row in matches], ["s1234abcd:3"])

    def test_duplicate_accessibility_matches_are_preserved_as_ambiguous(self):
        tree = '[3] AXButton "Save"\n[4] AXMenuItem "Save"'
        matches = cu_mini.exact_accessibility_matches(tree, "s1234abcd", "Save")
        self.assertEqual(len(matches), 2)

    def test_invalid_snapshot_token_is_never_constructed(self):
        rows = cu_mini.accessibility_rows('[3] AXButton "Save"', "invalid")
        self.assertEqual(rows, [])

    def test_ocr_match_uses_exact_text_not_substring(self):
        items = [{"text": "Save As"}, {"text": "Save"}]
        self.assertEqual(cu_mini.exact_ocr_matches(items, "save"), [items[1]])

    def test_ambiguous_accessibility_match_never_calls_click(self):
        state = {"snapshot_id": "s1234abcd",
                 "tree_markdown": '[3] AXButton "Save"\n[4] AXMenuItem "Save"'}
        with patch.object(cu_mini, "resolve_pid", return_value=42), \
                patch.object(cu_mini, "cua_call", return_value=state), \
                patch.object(cu_mini, "call_tool") as click:
            result = cu_mini._click_text({"window_id": 12, "text": "Save"})
        self.assertEqual(result["structuredContent"]["status"], "ambiguous")
        click.assert_not_called()

    def test_unique_accessibility_match_uses_existing_click_route(self):
        state = {"snapshot_id": "s1234abcd", "tree_markdown": '[3] AXButton "Save"'}
        with patch.object(cu_mini, "resolve_pid", return_value=42), \
                patch.object(cu_mini, "cua_call", return_value=state), \
                patch.object(cu_mini, "call_tool", return_value=CONFIRMED_CLICK) as click:
            result = cu_mini._click_text({"window_id": 12, "text": "Save"})
        click.assert_called_once_with("click", {"window_id": 12, "element": "s1234abcd:3"})
        self.assertEqual(result["structuredContent"]["status"], "clicked")

    def test_vision_path_click_uses_the_capture_id_from_its_own_frame(self):
        access = {"snapshot_id": "s1234abcd", "tree_markdown": ""}
        fresh = {"capture_id": "capture-fresh", "screenshot_png_b64": "image",
                 "screenshot_width": 1000, "screenshot_height": 500}
        with patch.object(cu_mini.sys, "platform", "darwin"), \
                patch.object(cu_mini, "resolve_pid", return_value=42), \
                patch.object(cu_mini, "cua_call", side_effect=[access, fresh]), \
                patch.object(cu_mini, "local_vision_ocr", return_value=[
                    {"text": "Save", "box": {"x": 0.1, "y": 0.2,
                                                  "width": 0.2, "height": 0.1}}
                ]), \
                patch.object(cu_mini, "call_tool", return_value=CONFIRMED_CLICK) as click:
            result = cu_mini._click_text({"window_id": 12, "text": "Save"})
        click.assert_called_once_with("click", {"window_id": 12, "x": 200, "y": 375,
                                                 "capture_id": "capture-fresh"})
        self.assertEqual(result["structuredContent"]["source"], "vision")

    def test_ambiguous_vision_match_never_calls_click(self):
        access = {"snapshot_id": "s1234abcd", "tree_markdown": ""}
        fresh = {"capture_id": "capture-fresh", "screenshot_png_b64": "image",
                 "screenshot_width": 1000, "screenshot_height": 500}
        with patch.object(cu_mini.sys, "platform", "darwin"), \
                patch.object(cu_mini, "resolve_pid", return_value=42), \
                patch.object(cu_mini, "cua_call", side_effect=[access, fresh]), \
                patch.object(cu_mini, "local_vision_ocr", return_value=[
                    {"text": "Save", "box": {"x": 0.1, "y": 0.2,
                                                  "width": 0.2, "height": 0.1}},
                    {"text": "Save", "box": {"x": 0.6, "y": 0.2,
                                                  "width": 0.2, "height": 0.1}},
                ]), \
                patch.object(cu_mini, "call_tool") as click:
            result = cu_mini._click_text({"window_id": 12, "text": "Save"})
        self.assertEqual(result["structuredContent"]["status"], "ambiguous")
        click.assert_not_called()

    def test_vision_box_converts_bottom_left_coordinates(self):
        point = cu_mini.ocr_box_center({"x": 0.1, "y": 0.2, "width": 0.2, "height": 0.1},
                                       1000, 500)
        self.assertEqual(point, (200, 375))
        self.assertIsNone(cu_mini.ocr_box_center({"x": 0.9, "y": 0.9,
                                                   "width": 0.2, "height": 0.2}, 100, 100))


class FastToolsTests(unittest.TestCase):
    def test_markdown_and_compaction(self):
        state = {"tree_markdown": '  - [1] AXButton "OK"\n' + 'x' * 7000,
                 "snapshot_id": "s1234abcd"}
        with patch.object(cu_mini, "resolve_pid", return_value=1), \
                patch.object(cu_mini, "cua_call", return_value=state) as driver:
            result = cu_mini.call_tool("screen_fast", {"window_id": 1, "since": "latest"})
        args = driver.call_args.args[1]
        self.assertFalse(args["include_screenshot"])
        self.assertEqual(args["since"], "latest")
        data = result["structuredContent"]
        self.assertTrue(data["truncated"])
        self.assertEqual(len(data["tree"]), 6000)
        self.assertEqual(cu_mini.exact_accessibility_matches(
            data["tree"], data["snapshot_id"], "OK")[0]["token"], "s1234abcd:1")

    def test_bad_later_step_prevents_all_actions(self):
        for bad in [{"name": "type", "arguments": {"window_id": 2, "text": "x"}},
                    {"name": "click", "arguments": {"x": 2}},
                    {"name": "execute_batch", "arguments": {}}]:
            with patch.object(cu_mini, "cua_call") as driver:
                result = cu_mini.call_tool("execute_batch", {"window_id": 1, "steps": [
                    {"name": "type", "arguments": {"text": "x"}}, bad]})
                driver.assert_not_called()
                self.assertEqual(result["structuredContent"]["completed"], 0)

    def test_driver_failure_stops_batch(self):
        with patch.object(cu_mini, "resolve_pid", return_value=1), \
                patch.object(cu_mini, "cua_call", side_effect=[{}, {"isError": True}]) as driver:
            result = cu_mini.call_tool("execute_batch", {"window_id": 1, "steps": [
                {"name": "type", "arguments": {"text": "x"}}] * 3})
        self.assertEqual(driver.call_count, 2)
        self.assertEqual(result["structuredContent"]["index"], 1)
        self.assertTrue(result["isError"])

    def test_wait_for(self):
        with patch.object(cu_mini, "resolve_pid", return_value=1), \
                patch.object(cu_mini, "cua_call", side_effect=[
                    {"tree_markdown": s} for s in ("pending", "pending", "ready")]):
            args = {"window_id": 1, "text": "ready"}
            self.assertTrue(cu_mini.call_tool("wait_for", dict(args, timeout_ms=0))["isError"])
            self.assertTrue(cu_mini.call_tool("wait_for", args)["structuredContent"]["found"])


class GuideTests(unittest.TestCase):
    def setUp(self):
        cu_mini._GUIDE_CACHE.update({"t": 0.0, "v": None})

    def test_guide_reads_docs_from_driver_and_filters_requested_topic(self):
        docs = {"version": "0.88.2", "tools": [
            {"name": "drag", "description": "drag docs"},
            {"name": "run_steps", "description": "batch docs"},
            {"name": "list_windows", "description": "window docs"},
        ]}
        fake = type("Fake", (), {"returncode": 0, "stdout": json.dumps(docs), "stderr": ""})()
        with patch.object(cu_mini.subprocess, "run", return_value=fake) as run:
            result = cu_mini.call_tool("guide", {"topic": "drag"})
        args = run.call_args.args[0]
        self.assertEqual(args[0], cu_mini.CUA)
        self.assertEqual(args[1:], ["dump-docs", "--type", "mcp"])
        self.assertEqual([t["name"] for t in result["structuredContent"]["tools"]], ["drag"])
        self.assertEqual(result["structuredContent"]["version"], "0.88.2")
        self.assertIn("coordenadas", result["structuredContent"]["note"])

    def test_guide_defaults_to_overview_and_rejects_unknown_topic(self):
        docs = {"version": "0.88.2", "tools": [{"name": "list_windows"}, {"name": "run_steps"}]}
        fake = type("Fake", (), {"returncode": 0, "stdout": json.dumps(docs), "stderr": ""})()
        with patch.object(cu_mini.subprocess, "run", return_value=fake):
            result = cu_mini.call_tool("guide", {})
        self.assertEqual(result["structuredContent"]["topic"], "overview")
        bad = cu_mini.call_tool("guide", {"topic": "nope"})
        self.assertTrue(bad["isError"])
        self.assertIn("overview", bad["content"][0]["text"])

    def test_guide_reports_unreadable_driver_docs(self):
        fake = type("Fake", (), {"returncode": 1, "stdout": "", "stderr": "boom"})()
        with patch.object(cu_mini.subprocess, "run", return_value=fake):
            result = cu_mini.call_tool("guide", {"topic": "batching"})
        self.assertTrue(result["isError"])
        self.assertIn("boom", result["content"][0]["text"])


class BenchmarkMetricsTests(unittest.TestCase):
    def test_percentile_interpolates(self):
        self.assertAlmostEqual(percentile([1, 2, 3, 4], 0.5), 2.5)
        self.assertAlmostEqual(percentile([1, 2], 0.95), 1.95)

    def test_summary_reports_mean_and_sample_count(self):
        result = summarize([0.1, 0.2, 0.3])
        self.assertAlmostEqual(result["mean"], 0.2)
        self.assertEqual(result["samples"], 3)

    def test_decode_rate_requires_endpoint_token_usage(self):
        missing_usage = _summary([{"ttft_seconds": 0.1, "total_seconds": 0.3,
                                   "prompt_tokens": None, "completion_tokens": None,
                                   "content_chunks": 3, "last_content_seconds": 0.3}])
        self.assertIsNone(missing_usage["decode_tokens_per_second_estimate"])
        with_usage = _summary([{"ttft_seconds": 0.1, "total_seconds": 0.3,
                                "prompt_tokens": 20, "completion_tokens": 5,
                                "content_chunks": 3, "last_content_seconds": 0.3}])
        self.assertEqual(with_usage["decode_tokens_per_second_estimate"], 20.0)

    def test_decode_rate_is_omitted_when_streaming_chunks_are_buffered(self):
        result = _summary([{"ttft_seconds": 0.1, "total_seconds": 0.3,
                            "prompt_tokens": 20, "completion_tokens": 5,
                            "content_chunks": 1, "last_content_seconds": 0.3}])
        self.assertIsNone(result["decode_tokens_per_second_estimate"])


if __name__ == "__main__":
    unittest.main()
