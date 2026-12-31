import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from PIL import Image, ImageDraw

from desktop_agent import daemon as agent_daemon
from desktop_agent.bridge import DesktopBridge
from desktop_agent.observation import (
    UIASource,
    WindowsOCRSource,
    clean_ocr_text,
)


class EmptyInspector:
    def elements_for_hwnd(self, hwnd, **kwargs):
        return {"elements": [], "truncated": False}


class ObservationSourceTests(unittest.TestCase):
    def test_clean_ocr_only_removes_gaps_between_cjk_characters(self):
        self.assertEqual(clean_ocr_text("保 存 Save 123"), "保存 Save 123")
        self.assertEqual(clean_ocr_text("S: 19% X 100"), "S: 19% X 100")

    def test_empty_uia_result_is_negatively_cached(self):
        source = UIASource()
        try:
            first = source.observe(EmptyInspector, 55, soft_timeout_s=2.0)
            second = source.observe(EmptyInspector, 55, soft_timeout_s=2.0)
            self.assertEqual(first["status"], "empty")
            self.assertFalse(first["cached"])
            self.assertEqual(second["status"], "empty")
            self.assertTrue(second["cached"])
        finally:
            source.close()

    def test_windows_ocr_worker_returns_bounded_text_boxes_and_hits_cache(self):
        image = Image.new("RGB", (720, 180), "white")
        draw = ImageDraw.Draw(image)
        draw.text((24, 48), "PCB1   ZOOM 19%   1000", fill="black")
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=95)
        raw = buffer.getvalue()
        source = WindowsOCRSource()
        try:
            first = source.observe(raw, soft_timeout_s=5.0)
            second = source.observe(raw, soft_timeout_s=0.1)
            self.assertEqual(first["status"], "ok")
            self.assertTrue(first["lines"])
            self.assertEqual(first["image_width"], 720)
            self.assertEqual(first["coordinate_space"], "image_px")
            self.assertTrue(second["cached"])
            self.assertGreaterEqual(second["age_ms"], 0)
        finally:
            source.close()


class ObservationBundleTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, self.tempdir.name)
        self.fake_sources = {
            "uia": {
                "status": "ok", "elements": [{"name": "Save"}], "element_count": 1,
                "cached": False, "age_ms": 0.0, "stale": False, "latency_ms": 5.0,
            },
            "ocr": {
                "status": "ok", "lines": [{"text": "S: 19%"}], "line_count": 1,
                "cached": False, "age_ms": 0.0, "stale": False, "latency_ms": 20.0,
            },
            "wait_ms": 22.0,
        }
        self.daemon.observations.observe = lambda *args, **kwargs: json.loads(
            json.dumps(self.fake_sources)
        )

    def tearDown(self):
        self.daemon.close()
        self.tempdir.cleanup()

    def test_snapshot_exposes_coverage_sources_missing_and_timings(self):
        # Use the same mocking boundary as the existing snapshot tests.
        from unittest import mock
        import numpy as np

        frame = np.zeros((60, 100, 3), dtype=np.uint8)
        encoded = {
            "image": "data:image/jpeg;base64," + "A" * 256,
            "source_width": 100, "source_height": 60,
            "image_width": 100, "image_height": 60,
        }
        with mock.patch.object(self.daemon, "_copy_capture_region_locked", return_value=frame), \
                mock.patch.object(agent_daemon.BASE, "encode_frame", return_value=encoded), \
                mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(5, 6)), \
                mock.patch.object(agent_daemon.BASE, "describe_window", return_value={"hwnd": 0}), \
                mock.patch.object(agent_daemon.BASE, "screen_info", return_value={"primary_screen": {"width": 1920, "height": 1080}}):
            result = self.daemon.snapshot({"region": [0, 0, 100, 60], "max_width": 100})
        observation = result["snapshot"]["observation"]
        self.assertEqual(observation["schema_version"], 1)
        self.assertFalse(observation["model_calls"])
        self.assertEqual(observation["coverage"]["uia_nodes"], 1)
        self.assertEqual(observation["coverage"]["ocr_lines"], 1)
        self.assertIn("visual_world", observation["missing"])
        self.assertIn("snapshot_total_ms", result["timings_ms"])

    def test_legacy_low_hit_automatic_routing_is_disabled_by_default(self):
        self.assertFalse(self.daemon.capability_auto_advanced)
        response = {"ok": True, "snapshot": {"target_window": {"hwnd": 1}}}
        decorated = self.daemon._capability_decorate_response(
            "snapshot", {"window_hwnd": 1}, response
        )
        self.assertIs(decorated, response)
        self.assertNotIn("capability_assist", response)

    def test_visible_windows_above_target_become_occlusion_regions(self):
        target = {"hwnd": 22}
        windows = {
            11: {"rect": [20, 30, 80, 90]},
            22: {"rect": [0, 0, 200, 150]},
            33: {"rect": [100, 40, 180, 100]},
        }
        with mock.patch.object(agent_daemon.BASE, "visible_top_windows", return_value=[11, 22, 33]), \
                mock.patch.object(agent_daemon.BASE, "describe_window", side_effect=lambda hwnd: windows[hwnd]):
            regions = self.daemon._target_occluders(target, [0, 0, 200, 150])
        self.assertEqual(regions, [[20, 30, 80, 90]])

    def test_snapshot_masks_visible_overlay_before_encoding(self):
        import numpy as np

        frame = np.full((60, 100, 3), 255, dtype=np.uint8)
        encoded_frames = []
        target = {"hwnd": 22, "title": "Target", "pid": 1, "rect": [0, 0, 100, 60]}
        overlay = {"hwnd": 11, "title": "Overlay", "pid": 2, "rect": [10, 10, 30, 30]}

        def describe(hwnd):
            if int(hwnd) == 22:
                return dict(target)
            if int(hwnd) == 11:
                return dict(overlay)
            return {"hwnd": int(hwnd), "title": "", "pid": 0, "rect": [0, 0, 1, 1]}

        def encode(value, **kwargs):
            encoded_frames.append(value.copy())
            return {
                "image": "data:image/jpeg;base64,AA==",
                "source_width": 100, "source_height": 60,
                "image_width": 100, "image_height": 60,
            }

        with mock.patch.object(self.daemon, "find_window_info", return_value=dict(target)), \
                mock.patch.object(self.daemon, "_copy_capture_region_locked", return_value=frame.copy()), \
                mock.patch.object(agent_daemon.BASE, "visible_top_windows", return_value=[11, 22]), \
                mock.patch.object(agent_daemon.BASE, "describe_window", side_effect=describe), \
                mock.patch.object(agent_daemon.BASE.user32, "GetSystemMetrics", side_effect=lambda index: 1920 if int(index) == 0 else 1080), \
                mock.patch.object(agent_daemon.BASE, "encode_frame", side_effect=encode), \
                mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(1, 2)), \
                mock.patch.object(agent_daemon.BASE, "screen_info", return_value={"primary_screen": {"width": 1920, "height": 1080}}):
            result = self.daemon.snapshot({
                "window_hwnd": 22, "exclude_occluders": True,
            })
        self.assertTrue(result["snapshot"]["observation"]["occlusion"]["masked"])
        self.assertGreater(result["snapshot"]["observation"]["occlusion"]["coverage_ratio"], 0)
        self.assertEqual(encoded_frames[0][20, 20].tolist(), [0, 0, 0])
        self.assertEqual(encoded_frames[0][2, 2].tolist(), [255, 255, 255])

    def test_deferred_snapshot_returns_base_then_same_frame_enrichment(self):
        import numpy as np

        frame = np.zeros((40, 60, 3), dtype=np.uint8)
        encoded = {
            "image": "data:image/jpeg;base64," + "A" * 256,
            "source_width": 60, "source_height": 40,
            "image_width": 60, "image_height": 40,
        }
        release = threading.Event()
        calls = {"peek": 0, "observe": 0}
        pending = {
            "uia": {"status": "pending", "element_count": 0, "cached": False},
            "ocr": {"status": "pending", "line_count": 0, "cached": False},
            "wait_ms": 0.0,
        }
        completed = {
            "uia": {"status": "empty", "element_count": 0, "cached": False},
            "ocr": {"status": "ok", "line_count": 1, "cached": False, "lines": [{"text": "OK", "bbox": [1, 2, 10, 10]}]},
            "wait_ms": 20.0,
        }

        def peek(*args, **kwargs):
            calls["peek"] += 1
            return json.loads(json.dumps(pending))

        def enrich(*args, **kwargs):
            calls["observe"] += 1
            release.wait(timeout=2.0)
            return json.loads(json.dumps(completed))

        self.daemon.observations.peek = peek
        self.daemon.observations.observe = enrich
        with mock.patch.object(self.daemon, "_copy_capture_region_locked", return_value=frame), \
                mock.patch.object(agent_daemon.BASE, "encode_frame", return_value=encoded), \
                mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(5, 6)), \
                mock.patch.object(agent_daemon.BASE, "describe_window", return_value={"hwnd": 0}), \
                mock.patch.object(agent_daemon.BASE, "screen_info", return_value={"primary_screen": {"width": 1920, "height": 1080}}):
            base = self.daemon.snapshot({"region": [0, 0, 60, 40], "defer_enrichment": True})
            observation_id = base["snapshot"]["observation"]["observation_id"]
            self.assertTrue(base["snapshot"]["observation"]["enrichment_pending"])
            pending_lookup = self.daemon.snapshot({
                "observation_id": observation_id, "include_image": False,
            })
            self.assertTrue(pending_lookup["snapshot"]["observation"]["enrichment_pending"])
            release.set()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                lookup = self.daemon.snapshot({
                    "observation_id": observation_id, "include_image": False,
                })
                if lookup["snapshot"]["observation"].get("enrichment_complete"):
                    break
                time.sleep(0.02)
        self.assertTrue(lookup["snapshot"]["observation"]["enrichment_complete"])
        self.assertEqual(lookup["snapshot"]["observation"]["sources"]["ocr"]["line_count"], 1)
        self.assertEqual(calls, {"peek": 1, "observe": 1})


class PersistentBridgeTests(unittest.TestCase):
    def test_bridge_reuses_one_connection_for_multiple_rpc_calls(self):
        with tempfile.TemporaryDirectory() as runtime:
            runtime_path = Path(runtime)
            token_file = runtime_path / "token.txt"
            token_file.write_text("bridge-test-token", encoding="utf-8")
            daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, runtime)
            daemon.token = "bridge-test-token"
            daemon.debug = False
            server = agent_daemon.AgentTCPServer(("127.0.0.1", 0), agent_daemon.AgentRequestHandler)
            server.daemon = daemon
            daemon.server = server
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            bridge = DesktopBridge(runtime, port=server.server_address[1])
            try:
                first = bridge.call("ping", {})
                socket_first = bridge.socket
                second = bridge.call("ping", {})
                self.assertTrue(first["ok"])
                self.assertTrue(second["ok"])
                self.assertIs(bridge.socket, socket_first)
                self.assertIn("client_roundtrip_ms", second["timings_ms"])
            finally:
                bridge.close()
                server.shutdown()
                server.server_close()
                thread.join(timeout=2.0)
                daemon.close()


if __name__ == "__main__":
    unittest.main()
