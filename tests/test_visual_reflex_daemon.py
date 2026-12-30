import tempfile
import time
import unittest

from desktop_agent import daemon as agent_daemon


class FakeWorld:
    def __init__(self):
        self.watches = {}
        self.next_watch = 0
        self.stopped = False

    def status(self):
        return {"running": not self.stopped, "scene_rev": 7}

    def brief(self, **kwargs):
        return {"rev": 7, "scene_rev": 7}

    def watch_when(self, expression, **kwargs):
        self.next_watch += 1
        watch_id = "vw-%d" % self.next_watch
        self.watches[watch_id] = {"expression": expression, **kwargs}
        return {"watch_id": watch_id, "status": "active"}

    def watch_stop(self, watch_id):
        self.watches.pop(watch_id, None)
        return {"status": "stopped"}

    def stop(self):
        self.stopped = True
        return {"running": False}


class VisualReflexDaemonTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, self.tempdir.name)

    def tearDown(self):
        self.daemon.close()
        self.tempdir.cleanup()

    @staticmethod
    def wait_until(predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def test_visual_condition_event_launches_registered_skill_in_daemon(self):
        self.daemon.visual_world = FakeWorld()
        self.daemon.visual_skill_manager.define({
            "name": "note",
            "steps": [{"type": "emit", "payload": {"from": "reflex"}}],
        })
        self.daemon.visual_reflex_manager.bind_world(self.daemon.visual_world)
        defined = self.daemon.handle({
            "method": "visual_reflex_define",
            "params": {
                "name": "scene-eight",
                "condition": {"scene_rev": {"gte": 8}},
                "skill": "note",
                "once": True,
                "fire_if_satisfied": False,
            },
        })
        watch_id = defined["reflex"]["runtime"]["watch_id"]
        self.daemon._publish_visual_event({
            "type": "visual_condition",
            "watch_id": watch_id,
            "state": "satisfied",
            "scene_rev": 8,
        })
        self.assertTrue(self.wait_until(
            lambda: any(event.get("type") == "visual_skill_run" and event.get("state") == "completed"
                        for event in self.daemon.events.events)
        ))
        events = list(self.daemon.events.events)
        reflex_events = [event for event in events if event.get("type") == "visual_reflex"]
        skill_notes = [event for event in events if event.get("type") == "visual_skill_note"]

        self.assertEqual(reflex_events[-1]["state"], "fired")
        self.assertEqual(skill_notes[-1]["payload"], {"from": "reflex"})
        self.assertFalse(self.daemon.visual_reflex_manager.get("scene-eight")["enabled"])
        self.assertNotIn(watch_id, self.daemon.visual_world.watches)

    def test_reflex_crud_and_policy_are_exposed_over_rpc(self):
        self.daemon.visual_skill_manager.define({
            "name": "note",
            "steps": [{"type": "emit", "payload": {}}],
        })
        defined = self.daemon.handle({
            "method": "visual_reflex_define",
            "params": {
                "name": "r1",
                "condition": {"scene_rev": {"gte": 2}},
                "skill": "note",
            },
        })
        disabled = self.daemon.handle({
            "method": "visual_reflex_disable", "params": {"name": "r1"}
        })
        enabled = self.daemon.handle({
            "method": "visual_reflex_enable", "params": {"name": "r1"}
        })
        listed = self.daemon.handle({"method": "visual_reflex_list", "params": {}})
        policy = self.daemon.handle({"method": "policy_status", "params": {}})
        deleted = self.daemon.handle({
            "method": "visual_reflex_delete", "params": {"name": "r1"}
        })

        self.assertEqual(defined["reflex"]["name"], "r1")
        self.assertFalse(disabled["reflex"]["enabled"])
        self.assertTrue(enabled["reflex"]["enabled"])
        self.assertEqual(listed["count"], 1)
        self.assertIn("visual_reflexes", policy["policy"])
        self.assertTrue(deleted["deleted"])


if __name__ == "__main__":
    unittest.main()
