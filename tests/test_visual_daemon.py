import tempfile
import time
import unittest
from unittest import mock

import numpy as np

from desktop_agent import daemon as agent_daemon
from desktop_agent.visual_world import VisualWorld


def solid(width, height, rgb):
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[:, :] = np.asarray(rgb, dtype=np.uint8)
    return frame


class SequenceCapture:
    def __init__(self, frames, meta=None):
        self.frames = list(frames)
        self.meta = dict(meta or {})
        self.index = 0

    def __call__(self):
        frame = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        return frame.copy(), dict(self.meta)


class VisualDaemonTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, self.tempdir.name)

    def tearDown(self):
        self.daemon.close()
        self.tempdir.cleanup()

    def install_fake_world(self, frames):
        capture = SequenceCapture(frames, {"offset": [100, 50], "target_foreground": True})

        def create(config):
            world = VisualWorld(capture, publish=self.daemon.events.publish)
            world.configure({key: config[key] for key in (
                "interval_s", "analysis_width", "stable_ms", "history", "max_regions", "max_watchers"
            ) if key in config})
            return world

        self.daemon._create_visual_world = create

    @staticmethod
    def wait_until(predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def test_visual_rpcs_use_resident_capture_and_keep_images_in_memory(self):
        dark = solid(180, 120, (0, 0, 0))
        changed = solid(180, 120, (0, 0, 0))
        changed[30:60, 40:100] = 255
        self.install_fake_world([dark, dark, changed])

        started = self.daemon.handle({
            "method": "visual_start",
            "params": {
                "region": [100, 50, 180, 120],
                "interval_s": 0.05,
                "analysis_width": 180,
                "history": 12,
                "stable_ms": 0,
            },
        })
        self.assertTrue(started["ok"])
        self.assertTrue(self.wait_until(lambda: self.daemon.visual_world.status()["scene_rev"] is not None))
        first = self.daemon.handle({"method": "visual_brief", "params": {"max_regions": 5}})
        baseline = first["scene_rev"]
        self.assertTrue(self.wait_until(
            lambda: self.daemon.visual_world.status()["scene_rev"] >= baseline + 2
        ))
        difference = self.daemon.handle({
            "method": "visual_diff",
            "params": {"since_rev": baseline, "include_images": False},
        })
        inspected = self.daemon.handle({
            "method": "visual_inspect",
            "params": {"bbox": [40, 30, 60, 30], "max_width": 120},
        })

        self.assertTrue(difference["ok"])
        self.assertTrue(difference["changes"])
        self.assertTrue(inspected["image"].startswith("data:image/jpeg;base64,"))
        self.assertFalse(inspected["file_written"])
        self.assertEqual(inspected["bbox"], [140, 80, 60, 30])

        stopped = self.daemon.handle({"method": "visual_stop", "params": {}})
        self.assertTrue(stopped["ok"])
        self.assertFalse(stopped["visual_world"]["running"])

    def test_visual_annotation_and_async_watch_events_use_the_existing_event_bus(self):
        dark = solid(160, 100, (0, 0, 0))
        self.install_fake_world([dark])
        self.daemon.handle({
            "method": "visual_start",
            "params": {"region": [0, 0, 160, 100], "interval_s": 0.05, "analysis_width": 160},
        })
        self.assertTrue(self.wait_until(lambda: self.daemon.visual_world.status()["scene_rev"] is not None))

        annotation = self.daemon.handle({
            "method": "visual_annotate",
            "params": {"bbox": [20, 20, 30, 20], "label": "AI label", "note": "mine"},
        })
        watch = self.daemon.handle({
            "method": "visual_watch_when",
            "params": {"expr": {"brightness": {"min": 250}}, "timeout_s": 5.0, "name": "bright"},
        })
        seen = self.daemon.handle({
            "method": "events", "params": {"since": 0, "timeout": 0.0, "limit": 100},
        })

        self.assertEqual(annotation["annotation"]["label"], "AI label")
        self.assertEqual(watch["watch_id"], "vw-1")
        self.assertEqual(seen["events"], [])

        status = self.daemon.handle({"method": "visual_watch_status", "params": {"watch_id": "vw-1"}})
        self.assertEqual(status["watch"]["status"], "active")
        stopped = self.daemon.handle({"method": "visual_watch_stop", "params": {"watch_id": "vw-1"}})
        self.assertEqual(stopped["watch"]["status"], "stopped")

    def test_invalid_visual_condition_is_rejected_by_rpc_before_a_watch_exists(self):
        self.install_fake_world([solid(160, 100, (0, 0, 0))])
        self.daemon.handle({
            "method": "visual_start",
            "params": {"region": [0, 0, 160, 100], "interval_s": 0.05},
        })
        self.assertTrue(self.wait_until(lambda: self.daemon.visual_world.status()["scene_rev"] is not None))

        with self.assertRaises(ValueError):
            self.daemon.handle({
                "method": "visual_watch_when",
                "params": {"expr": {"invented": {"value": 1}}},
            })
        self.assertEqual(self.daemon.visual_world.status()["active_watchers"], 0)

    def test_visual_wait_and_clear_stop_the_resident_world_through_rpc(self):
        self.install_fake_world([solid(160, 100, (0, 0, 0))])
        self.daemon.handle({
            "method": "visual_start",
            "params": {"region": [0, 0, 160, 100], "interval_s": 0.05},
        })
        self.assertTrue(self.wait_until(lambda: self.daemon.visual_world.status()["scene_rev"] is not None))
        revision = self.daemon.visual_world.status()["scene_rev"]

        waited = self.daemon.handle({
            "method": "visual_wait",
            "params": {
                "expr": {"scene_rev": {"gte": revision + 2}},
                "timeout_s": 2.0,
            },
        })
        cleared = self.daemon.handle({
            "method": "visual_clear",
            "params": {"restart": False},
        })
        status = self.daemon.handle({"method": "visual_status", "params": {}})

        self.assertTrue(waited["satisfied"])
        self.assertFalse(cleared["visual_world"]["running"])
        self.assertFalse(status["configured"])

    def test_status_and_close_report_and_stop_the_resident_world(self):
        self.install_fake_world([solid(160, 100, (0, 0, 0))])
        self.daemon.handle({
            "method": "visual_start",
            "params": {"region": [0, 0, 160, 100], "interval_s": 0.05},
        })
        self.assertTrue(self.wait_until(lambda: self.daemon.visual_world.status()["scene_rev"] is not None))

        with mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(1, 2)), \
                mock.patch.object(agent_daemon.BASE, "describe_window", return_value={"hwnd": 0}):
            status = self.daemon.handle({"method": "status", "params": {}})
        self.assertTrue(status["visual_world"]["running"])
        world = self.daemon.visual_world
        self.daemon.close()

        self.assertFalse(world.status()["running"])
        self.assertIsNone(self.daemon.visual_world)

    def test_region_capture_adapter_reports_physical_offset_and_foreground_facts(self):
        frame = solid(180, 120, (10, 20, 30))
        self.daemon.visual_config = {"region": [100, 50, 180, 120]}
        self.daemon.visual_world = object()
        with mock.patch.object(agent_daemon.BASE.user32, "GetSystemMetrics", side_effect=lambda index: 1920 if index == 0 else 1080), \
                mock.patch.object(self.daemon, "_copy_capture_region_locked", return_value=frame) as capture, \
                mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(1, 2)), \
                mock.patch.object(agent_daemon.BASE.user32, "GetForegroundWindow", return_value=44), \
                mock.patch.object(agent_daemon.BASE, "describe_window", return_value={"hwnd": 44, "title": "Target"}), \
                mock.patch.object(agent_daemon, "root_window_at", return_value=44):
            captured, meta = self.daemon._capture_visual_frame(self.daemon.visual_config)
        self.daemon.visual_world = None

        self.assertEqual(captured.shape, (120, 180, 3))
        self.assertEqual(meta["offset"], [100, 50])
        self.assertTrue(meta["target_foreground"])
        self.assertTrue(meta["target_topmost_at_center"])
        capture.assert_called_once()

    def test_visual_world_yield_gate_tracks_pending_or_running_actions(self):
        self.assertFalse(self.daemon._visual_world_should_yield())
        with self.daemon.jobs_lock:
            self.daemon.jobs["job-test"] = {"status": "running"}
        self.assertTrue(self.daemon._visual_world_should_yield())
        with self.daemon.jobs_lock:
            self.daemon.jobs["job-test"]["status"] = "done"
        self.assertFalse(self.daemon._visual_world_should_yield())
        self.daemon.begin_agent_input()
        try:
            self.assertTrue(self.daemon._visual_world_should_yield())
        finally:
            self.daemon.end_agent_input()
        self.daemon.begin_request_activity()
        try:
            self.assertTrue(self.daemon._visual_world_should_yield())
            self.daemon._begin_visual_background_keepalive()
            try:
                self.assertFalse(self.daemon._visual_world_should_yield())
            finally:
                self.daemon._end_visual_background_keepalive()
            self.assertTrue(self.daemon._visual_world_should_yield())
        finally:
            self.daemon.end_request_activity()
        self.assertFalse(self.daemon._visual_world_should_yield())


if __name__ == "__main__":
    unittest.main()
