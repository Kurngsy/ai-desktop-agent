import json
import tempfile
import time
import unittest
from pathlib import Path

from desktop_agent import daemon as agent_daemon


class FakeAutoWorld:
    def __init__(self, config):
        self.config = dict(config)
        self.running = False
        self.stopped = False
        self.bursts = 0
        self.current_scene = {
            "rev": 7,
            "captured_ms": time.time() * 1000.0,
            "stable": True,
            "stable_for_ms": 620.0,
            "motion": {"score": 0.02},
            "changes": [{"bbox": [1, 2, 3, 4]}],
            "annotations": [{"region_id": "V1", "label": "AI target", "stale": False}],
        }

    def start(self):
        self.running = True
        return self.status()

    def trigger_burst(self):
        self.bursts += 1
        return self.status()

    def stop(self):
        self.running = False
        self.stopped = True
        return self.status()

    def status(self):
        return {"configured": True, "running": self.running, "scene_rev": 7, "memory_only": True}

    def focus(self, max_regions=8):
        return {
            "scene_rev": 7,
            "stable": True,
            "focus_regions": [
                {
                    "id": "V1",
                    "bbox": [10, 20, 80, 40],
                    "bbox_norm": [0.1, 0.2, 0.3, 0.4],
                    "signal": {},
                    "signals": {},
                    "annotation": {"region_id": "V1", "label": "AI target", "stale": False},
                    "reasons": ["ai_annotation", "recent_change"],
                    "priority_score": 15.0,
                }
            ],
        }


class VisualAutopilotTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, self.tempdir.name)
        self.created = []

        def create(config):
            world = FakeAutoWorld(config)
            self.created.append((dict(config), world))
            return world

        self.daemon._create_visual_world = create

    def tearDown(self):
        self.daemon.close()
        self.tempdir.cleanup()

    def test_default_autopilot_binds_followed_split_target_and_exposes_compact_context(self):
        status = self.daemon.visual_autopilot_status()
        self.assertTrue(status["enabled"])

        self.daemon.on_workspace_follow_result({
            "status": "applied",
            "mode": "split",
            "target_hwnd": 1234,
        })
        context = self.daemon._visual_context_summary(1234)

        self.assertEqual(len(self.created), 1)
        config, world = self.created[0]
        self.assertEqual(config["window_hwnd"], 1234)
        self.assertEqual(config["interval_s"], 0.5)
        self.assertEqual(config["idle_interval_s"], 2.0)
        self.assertEqual(config["burst_interval_s"], 0.10)
        self.assertEqual(config["burst_duration_ms"], 1500.0)
        self.assertEqual(config["analysis_width"], 256)
        self.assertTrue(world.running)
        self.assertEqual(context["scene_rev"], 7)
        self.assertEqual(context["owner"], "autopilot")
        self.assertEqual(context["focus"][0]["label"], "AI target")
        self.assertIn("ai_annotation", context["focus"][0]["reasons"])
        self.assertFalse(context["has_image"])

    def test_default_autopilot_does_not_capture_before_a_target_is_bound(self):
        status = self.daemon.visual_autopilot_status()

        self.assertTrue(status["enabled"])
        self.assertFalse(status["world_running"])
        self.assertIsNone(status["bound_target_hwnd"])
        self.assertIsNone(self.daemon.visual_world)
        self.assertEqual(self.created, [])

    def test_fullscreen_overlay_pauses_autopilot_world(self):
        self.daemon.on_workspace_follow_result({"status": "applied", "mode": "split", "target_hwnd": 1234})
        world = self.created[0][1]

        self.daemon.on_workspace_follow_result({
            "status": "applied",
            "mode": "fullscreen_small",
            "target_hwnd": 1234,
        })

        self.assertTrue(world.stopped)
        self.assertFalse(world.running)
        self.assertIsNone(self.daemon.visual_world)
        self.assertEqual(self.daemon.visual_world_owner, None)

    def test_manual_world_is_never_replaced_and_disable_is_persisted(self):
        manual = FakeAutoWorld({"window_hwnd": 999})
        manual.start()
        self.daemon.visual_world = manual
        self.daemon.visual_world_owner = "manual"
        self.daemon.visual_autopilot_bound_hwnd = 999

        self.daemon.on_workspace_follow_result({"status": "applied", "mode": "split", "target_hwnd": 1234})
        self.assertIs(self.daemon.visual_world, manual)
        self.assertEqual(self.created, [])

        configured = self.daemon.configure_visual_autopilot({"enabled": False})
        stored = json.loads(
            (Path(self.tempdir.name) / "visual_autopilot.json").read_text(encoding="utf-8")
        )
        self.assertFalse(configured["visual_autopilot"]["enabled"])
        self.assertFalse(stored["enabled"])
        self.assertIs(self.daemon.visual_world, manual)

    def test_snapshot_embeds_visual_context_without_adding_an_image_request(self):
        self.daemon.on_workspace_follow_result({"status": "applied", "mode": "split", "target_hwnd": 1234})
        context = self.daemon._visual_context_summary(1234)
        self.assertEqual(context["source_image"], "none")
        self.assertLess(len(json.dumps(context, ensure_ascii=True)), 2048)

    def test_action_burst_only_targets_autopilot_owned_world(self):
        self.daemon.on_workspace_follow_result({
            "status": "applied", "mode": "split", "target_hwnd": 1234,
        })
        world = self.created[0][1]
        self.assertTrue(self.daemon._trigger_visual_action_burst())
        self.assertTrue(self.daemon._trigger_visual_action_burst())
        self.assertEqual(world.bursts, 2)

        self.daemon.visual_world_owner = "manual"
        self.assertFalse(self.daemon._trigger_visual_action_burst())
        self.assertEqual(world.bursts, 2)


if __name__ == "__main__":
    unittest.main()
