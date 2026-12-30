import tempfile
import unittest

from desktop_agent import daemon as agent_daemon
from desktop_agent.visual_world import VisualWorld
from tests.test_visual_world import FakeCapture, solid, with_rectangle


class VisualMemoryDaemonTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, self.tempdir.name)
        frame1 = with_rectangle(solid(180, 120, (0, 0, 0)), 20, 20, 30, 24, (255, 0, 0))
        frame2 = with_rectangle(frame1, 130, 80, 12, 12, (255, 255, 255))
        world = VisualWorld(FakeCapture([frame1, frame2]))
        world.configure({"analysis_width": 180, "stable_ms": 100, "history": 8})
        first = world.sample_once()
        world.annotate(region_id=first["regions"][0]["id"], label="saved AI anchor")
        world.sample_once()
        self.daemon.visual_world = world

    def tearDown(self):
        if self.daemon.visual_world is not None:
            self.daemon.visual_world.stop()
            self.daemon.visual_world = None
        self.daemon.close()
        self.tempdir.cleanup()

    def test_timeline_focus_keyframe_contact_sheet_and_map_rpcs(self):
        timeline = self.daemon.handle({"method": "visual_timeline", "params": {"since_rev": 0}})
        focus = self.daemon.handle({"method": "visual_focus", "params": {"max_regions": 4}})
        keyframe = self.daemon.handle({
            "method": "visual_keyframe", "params": {"rev": 1, "max_width": 120}
        })
        sheet = self.daemon.handle({
            "method": "visual_contact_sheet",
            "params": {"since_rev": 0, "max_frames": 2, "columns": 2, "cell_width": 90},
        })
        saved = self.daemon.handle({
            "method": "visual_map_save",
            "params": {"name": "daemon-map", "description": "live dispatch"},
        })
        listed = self.daemon.handle({"method": "visual_map_list", "params": {}})
        fetched = self.daemon.handle({
            "method": "visual_map_get", "params": {"name": "daemon-map"}
        })
        deleted = self.daemon.handle({
            "method": "visual_map_delete", "params": {"name": "daemon-map"}
        })

        self.assertGreaterEqual(timeline["frame_count"], 1)
        self.assertTrue(focus["focus_regions"])
        self.assertTrue(keyframe["image"].startswith("data:image/jpeg;base64,"))
        self.assertTrue(sheet["image"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(saved["map"]["anchor_count"], 1)
        self.assertEqual(listed["count"], 1)
        self.assertEqual(fetched["map"]["anchors"][0]["label"], "saved AI anchor")
        self.assertTrue(deleted["deleted"])


if __name__ == "__main__":
    unittest.main()
