import copy
import tempfile
import unittest

from desktop_agent.visual_reflexes import VisualReflexManager


class FakeClock:
    def __init__(self):
        self.value = 100.0

    def monotonic(self):
        return self.value

    def ms(self):
        return self.value * 1000.0


class FakeSkills:
    def __init__(self):
        self.defined = {"recover": {"name": "recover", "steps": []}}
        self.runs = []
        self.busy = False

    def get(self, name):
        if name not in self.defined:
            raise ValueError("not found")
        return copy.deepcopy(self.defined[name])

    def run(self, name, bindings=None, allow_foreground_takeover=False):
        if self.busy:
            raise ValueError("another visual skill run is already active")
        item = {
            "name": name,
            "bindings": copy.deepcopy(bindings or {}),
            "allow_foreground_takeover": allow_foreground_takeover,
        }
        self.runs.append(item)
        return {"run_id": "vs-%d" % len(self.runs), "status": "running"}


class FakeWorld:
    def __init__(self, ready=True):
        self.ready = ready
        self.next_id = 0
        self.watches = {}
        self.stopped = []

    def status(self):
        return {"running": True, "scene_rev": 10}

    def brief(self, **kwargs):
        if not self.ready:
            raise ValueError("visual world has not captured a scene yet")
        return {"rev": 10, "scene_rev": 10}

    def watch_when(self, expression, **kwargs):
        self.next_id += 1
        watch_id = "vw-%d" % self.next_id
        self.watches[watch_id] = {"expression": copy.deepcopy(expression), **kwargs}
        return {"watch_id": watch_id, "status": "active"}

    def watch_stop(self, watch_id):
        self.watches.pop(watch_id, None)
        self.stopped.append(watch_id)
        return {"status": "stopped"}


class VisualReflexManagerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = self.tempdir.name + "/visual_reflexes.json"
        self.clock = FakeClock()
        self.skills = FakeSkills()
        self.world = FakeWorld()
        self.events = []
        self.manager = self.make_manager()
        self.manager.bind_world(self.world)

    def tearDown(self):
        self.manager.shutdown()
        self.tempdir.cleanup()

    def make_manager(self):
        return VisualReflexManager(
            world_provider=lambda: self.world,
            skill_manager_provider=lambda: self.skills,
            publish=self.events.append,
            runtime_path=self.path,
            now_ms=self.clock.ms,
            monotonic=self.clock.monotonic,
        )

    def definition(self, **updates):
        item = {
            "name": "red-after-change",
            "description": "AI-authored reflex",
            "condition": {
                "changed": {"since_rev": "$current_rev", "region_id": "V7"}
            },
            "skill": "recover",
            "bindings": {"window_hwnd": 1234},
            "allow_foreground_takeover": False,
            "once": False,
            "cooldown_s": 2.0,
            "fire_if_satisfied": False,
            "enabled": True,
        }
        item.update(updates)
        return item

    def test_condition_event_launches_skill_and_cooldown_suppresses_fast_repeat(self):
        defined = self.manager.define(self.definition())
        watch_id = defined["runtime"]["watch_id"]
        expression = self.world.watches[watch_id]["expression"]
        self.assertEqual(expression["changed"]["since_rev"], 10)
        self.manager.handle_event({
            "type": "visual_condition",
            "watch_id": watch_id,
            "state": "satisfied",
            "scene_rev": 11,
        })

        self.assertEqual(self.skills.runs[0]["name"], "recover")
        self.assertEqual(self.skills.runs[0]["bindings"], {"window_hwnd": 1234})
        fired = [event for event in self.events if event.get("type") == "visual_reflex"]
        self.assertEqual([event["state"] for event in fired], ["launching", "fired"])
        self.assertEqual(fired[-1]["state"], "fired")
        self.assertEqual(fired[-1]["run_id"], "vs-1")
        self.assertEqual(fired[-1]["verification"]["status"], "unverified")
        self.assertEqual(fired[-1]["verification"]["basis"], ["skill_run_launched"])

        self.clock.value += 1.0
        self.manager.handle_event({"type": "visual_condition", "watch_id": watch_id, "state": "satisfied"})
        suppressed = [event for event in self.events if event.get("type") == "visual_reflex"]
        self.assertEqual(suppressed[-1]["state"], "suppressed")
        self.assertEqual(suppressed[-1]["reason"], "cooldown")
        self.assertEqual(len(self.skills.runs), 1)

        self.clock.value += 2.0
        self.manager.handle_event({"type": "visual_condition", "watch_id": watch_id, "state": "satisfied"})
        self.assertEqual(len(self.skills.runs), 2)

    def test_once_reflex_disables_itself_and_disarms_watch(self):
        self.skills.defined["recover"]["steps"] = [{"type": "emit", "payload": {}}]
        defined = self.manager.define(self.definition(once=True, cooldown_s=0))
        watch_id = defined["runtime"]["watch_id"]
        self.manager.handle_event({"type": "visual_condition", "watch_id": watch_id, "state": "satisfied"})
        self.manager.handle_event({"type": "visual_condition", "watch_id": watch_id, "state": "satisfied"})

        stored = self.manager.get("red-after-change")
        self.assertFalse(stored["enabled"])
        self.assertEqual(len(self.skills.runs), 1)
        self.assertIn(watch_id, self.world.stopped)

    def test_busy_skill_manager_skips_without_consuming_cooldown_or_once(self):
        defined = self.manager.define(self.definition(once=True, cooldown_s=0))
        watch_id = defined["runtime"]["watch_id"]
        self.skills.busy = True
        self.manager.handle_event({"type": "visual_condition", "watch_id": watch_id, "state": "satisfied"})

        skipped = [event for event in self.events if event.get("type") == "visual_reflex"]
        self.assertEqual(skipped[-1]["state"], "skipped")
        self.assertTrue(self.manager.get("red-after-change")["enabled"])
        self.skills.busy = False
        self.manager.handle_event({"type": "visual_condition", "watch_id": watch_id, "state": "satisfied"})
        self.assertEqual(len(self.skills.runs), 1)

    def test_definitions_persist_and_rearm_on_a_new_world(self):
        self.manager.define(self.definition())
        self.manager.shutdown()
        self.manager = self.make_manager()
        replacement = FakeWorld()
        self.world = replacement
        self.manager.bind_world(replacement)

        status = self.manager.status()

        self.assertEqual(status["defined"], 1)
        self.assertEqual(status["armed"], 1)
        self.assertEqual(len(replacement.watches), 1)

    def test_current_revision_reflex_rearms_when_first_scene_becomes_available(self):
        delayed = FakeWorld(ready=False)
        self.world = delayed
        self.manager.bind_world(delayed)
        defined = self.manager.define(self.definition(name="after-first-scene"))
        self.assertFalse(defined["runtime"]["armed"])
        bootstrap_ids = list(delayed.watches)
        self.assertEqual(len(bootstrap_ids), 1)
        delayed.ready = True

        self.manager.handle_event({
            "type": "visual_condition",
            "watch_id": bootstrap_ids[0],
            "state": "satisfied",
            "scene_rev": 10,
        })

        current = self.manager.get("after-first-scene")
        self.assertTrue(current["runtime"]["armed"])
        actual_watch = current["runtime"]["watch_id"]
        self.assertNotEqual(actual_watch, bootstrap_ids[0])
        self.assertEqual(
            delayed.watches[actual_watch]["expression"]["changed"]["since_rev"],
            10,
        )

    def test_invalid_or_dangling_reflex_is_rejected(self):
        invalid = [
            self.definition(name="bad-condition", condition={"invented": {}}),
            self.definition(name="missing-skill", skill="does-not-exist"),
            self.definition(name="negative-cooldown", cooldown_s=-1),
            self.definition(name="bad-bindings", bindings=[]),
        ]
        for definition in invalid:
            with self.subTest(name=definition["name"]):
                with self.assertRaises(ValueError):
                    self.manager.define(definition)


if __name__ == "__main__":
    unittest.main()
