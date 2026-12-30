import tempfile
import time
import unittest

from desktop_agent import daemon as agent_daemon


class FakeVisualWorld:
    def __init__(self):
        self.stopped = False

    def status(self):
        return {"running": not self.stopped, "scene_rev": 4}

    def stop(self):
        self.stopped = True
        return {"running": False}


class VisualSkillDaemonTests(unittest.TestCase):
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

    def test_definition_crud_is_available_over_rpc(self):
        definition = {
            "name": "emit-only",
            "description": "no semantic model involved",
            "steps": [{"type": "emit", "payload": {"check": True}}],
        }
        defined = self.daemon.handle({"method": "visual_skill_define", "params": definition})
        listed = self.daemon.handle({"method": "visual_skill_list", "params": {}})
        fetched = self.daemon.handle({
            "method": "visual_skill_get", "params": {"name": "emit-only"}
        })
        deleted = self.daemon.handle({
            "method": "visual_skill_delete", "params": {"name": "emit-only"}
        })

        self.assertEqual(defined["skill"]["name"], "emit-only")
        self.assertEqual(listed["count"], 1)
        self.assertEqual(fetched["skill"]["steps"][0]["payload"], {"check": True})
        self.assertTrue(deleted["deleted"])

    def test_async_run_publishes_notes_and_completion_through_event_bus(self):
        self.daemon.visual_world = FakeVisualWorld()
        self.daemon.handle({
            "method": "visual_skill_define",
            "params": {
                "name": "notes",
                "steps": [
                    {"type": "emit", "payload": {"stage": "started"}},
                    {"type": "emit", "payload": {"stage": "finished"}},
                ],
            },
        })
        started = self.daemon.handle({
            "method": "visual_skill_run", "params": {"name": "notes"}
        })
        run_id = started["run"]["run_id"]
        self.assertTrue(self.wait_until(
            lambda: self.daemon.handle({
                "method": "visual_skill_status", "params": {"run_id": run_id}
            })["run"]["status"] == "completed"
        ))
        events = self.daemon.handle({
            "method": "events", "params": {"since": 0, "timeout": 0.0, "limit": 100}
        })["events"]
        status = self.daemon.handle({"method": "visual_skill_status", "params": {}})
        receipts = self.daemon.handle({"method": "visual_skill_receipts", "params": {}})

        self.assertEqual(
            [event["payload"] for event in events if event.get("type") == "visual_skill_note"],
            [{"stage": "started"}, {"stage": "finished"}],
        )
        self.assertEqual(events[-1]["type"], "visual_skill_run")
        self.assertEqual(events[-1]["state"], "completed")
        self.assertEqual(status["visual_skills"]["defined"], 1)
        self.assertEqual(receipts["receipts"]["count"], 1)
        self.assertEqual(receipts["receipts"]["receipts"][0]["verification"]["status"], "confirmed")
        self.assertEqual(len(receipts["receipts"]["receipts"][0]["sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
