import copy
import json
import tempfile
import threading
import time
import unittest

from desktop_agent.visual_skills import VisualSkillManager


class FakeWorld:
    def __init__(self):
        self.running = True
        self.rev = 42
        self.condition_gate = None
        self.wait_calls = []
        self.annotations = []
        self.scene = {
            "scene_rev": 42,
            "rev": 42,
            "stable": True,
            "stable_for_ms": 700.0,
            "regions": [
                {
                    "id": "V7",
                    "bbox": [100, 200, 80, 40],
                    "bbox_local": [100, 200, 80, 40],
                    "stable_for_ms": 600.0,
                    "annotation": {
                        "region_id": "V7",
                        "label": "Submit",
                        "stale": False,
                    },
                }
            ],
        }

    def status(self):
        return {"running": self.running, "scene_rev": self.rev}

    def brief(self, max_regions=48, include_annotations=True):
        return copy.deepcopy(self.scene)

    def wait_condition(self, expression, timeout_s=10.0):
        self.wait_calls.append(copy.deepcopy(expression))
        if self.condition_gate is not None:
            self.condition_gate.wait(timeout_s)
        return {
            "satisfied": True,
            "timed_out": False,
            "scene_rev": self.rev,
            "evidence": {"stable_for_ms": 700.0},
        }

    def annotate(self, label, region_id=None, bbox=None, note=""):
        annotation = {
            "region_id": region_id,
            "label": label,
            "note": note,
            "stale": False,
        }
        self.annotations.append(annotation)
        return annotation


class VisualSkillManagerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = self.tempdir.name + "/visual_skills.json"
        self.world = FakeWorld()
        self.events = []
        self.stages = []
        self.actions = []
        self.draft_error = None
        self.job_results = []
        self.exit_status = {"ok": True, "mode": "split"}
        self.manager = self.make_manager()

    def tearDown(self):
        self.manager.shutdown()
        self.tempdir.cleanup()

    def make_manager(self):
        def enter_stage(params):
            self.stages.append(("enter", copy.deepcopy(params)))
            return {"ok": True, "mode": "split"}

        def exit_stage(params):
            self.stages.append(("exit", copy.deepcopy(params)))
            return copy.deepcopy(self.exit_status)

        def draft_check(checkpoint):
            if self.draft_error is not None:
                raise self.draft_error

        def action_call(params, auto_stage=True):
            self.actions.append((copy.deepcopy(params), bool(auto_stage)))
            self.world.rev += 10
            self.world.scene["rev"] = self.world.rev
            self.world.scene["scene_rev"] = self.world.rev
            return {"ok": True, "job_id": "job-%d" % len(self.actions), "status": "queued"}

        def wait_job(job_id, timeout):
            result = self.job_results.pop(0) if self.job_results else {"ok": True, "status": "done"}
            result = dict(result)
            result.setdefault("ok", True)
            result.setdefault("finished", True)
            result.setdefault("status", "done")
            result.setdefault("job_id", job_id)
            return result

        return VisualSkillManager(
            world_provider=lambda: self.world,
            action_call=action_call,
            wait_job=wait_job,
            enter_stage=enter_stage,
            exit_stage=exit_stage,
            draft_check=draft_check,
            publish=self.events.append,
            runtime_path=self.path,
        )

    @staticmethod
    def wait_for(predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def definition(self):
        return {
            "name": "publish-form",
            "description": "AI-authored deterministic visual sequence",
            "steps": [
                {
                    "type": "visual_wait",
                    "condition": {"changed": {"since_rev": "$current_rev", "region_id": "V7"}},
                    "timeout_s": 5.0,
                },
                {
                    "type": "visual_click",
                    "annotation_label": "Submit",
                    "require_stable_ms": 500,
                    "duration": 0.18,
                },
                {
                    "type": "visual_annotate",
                    "region_id": "V7",
                    "label": "submitted",
                    "note": "defined by the calling AI",
                },
                {
                    "type": "action",
                    "params": {"op": "key", "combo": "enter"},
                },
                {
                    "type": "visual_assert",
                    "condition": {"changed": {"since_rev": "$last_input_rev", "region_id": "V7"}},
                    "timeout_s": 5.0,
                },
                {"type": "sleep", "seconds": 0.01},
                {"type": "emit", "payload": {"sequence": "finished"}},
            ],
        }

    def test_skill_runs_ordered_steps_under_one_stage_and_resolves_live_region(self):
        definition = self.manager.define(self.definition())
        run = self.manager.run(
            "publish-form",
            bindings={"window_hwnd": 1234},
            allow_foreground_takeover=True,
        )
        self.assertTrue(self.wait_for(lambda: self.manager.status(run["run_id"])["status"] == "completed"))

        finished = self.manager.status(run["run_id"])
        self.assertEqual(finished["step_count"], 7)
        self.assertEqual(self.world.wait_calls[0]["changed"]["since_rev"], 42)
        self.assertEqual(self.world.wait_calls[1]["changed"]["since_rev"], 52)
        click = self.actions[0][0]
        self.assertEqual(click["op"], "click")
        self.assertEqual(click["center_of"], [100, 200, 180, 240])
        self.assertFalse(click["center_of_relative"])
        self.assertEqual(click["window_hwnd"], 1234)
        self.assertEqual(click["duration"], 0.18)
        self.assertEqual(self.actions[1][0]["combo"], "enter")
        self.assertTrue(all(auto is False for _params, auto in self.actions))
        self.assertEqual([kind for kind, _params in self.stages], ["enter", "exit"])
        self.assertTrue(self.stages[0][1]["allow_foreground_takeover"])
        self.assertEqual(self.world.annotations[0]["label"], "submitted")
        events = [event for event in self.events if event.get("type") == "visual_skill_run"]
        self.assertEqual(events[-1]["state"], "completed")
        self.assertEqual(definition["step_count"], 7)
        self.assertEqual(finished["verification"]["status"], "confirmed")
        self.assertEqual(finished["verification"]["level"], 3)
        self.assertEqual(finished["verification"]["inputs_executed"], 2)
        self.assertEqual(finished["verification"]["clean_inputs"], 2)
        self.assertEqual(finished["verification"]["postcondition"]["step_index"], 4)
        self.assertEqual(len(finished["receipt"]["sha256"]), 64)

    def test_definition_persists_and_is_restored(self):
        self.manager.define(self.definition())
        self.manager.shutdown()
        self.manager = self.make_manager()

        loaded = self.manager.get("publish-form")
        listing = self.manager.list()

        self.assertEqual(loaded["description"], "AI-authored deterministic visual sequence")
        self.assertEqual(listing["count"], 1)
        self.assertEqual(listing["skills"][0]["name"], "publish-form")

    def test_draft_intervention_stops_before_stage_or_any_input(self):
        self.draft_error = RuntimeError("draft intervention")
        self.manager.define(self.definition())
        run = self.manager.run("publish-form", bindings={"window_hwnd": 1234})
        self.assertTrue(self.wait_for(lambda: self.manager.status(run["run_id"])["status"] == "failed"))

        failed = self.manager.status(run["run_id"])
        self.assertEqual(failed["error"]["kind"], "skill_execution_failed")
        self.assertEqual(self.actions, [])
        self.assertEqual(self.stages, [])

    def test_job_error_stops_remaining_steps_and_always_exits_stage(self):
        self.job_results = [{"ok": False, "status": "error", "error": {"kind": "foreground_not_target"}}]
        self.manager.define(self.definition())
        run = self.manager.run("publish-form", bindings={"window_hwnd": 1234})
        self.assertTrue(self.wait_for(lambda: self.manager.status(run["run_id"])["status"] == "failed"))

        failed = self.manager.status(run["run_id"])
        self.assertEqual(failed["step_index"], 1)
        self.assertEqual(len(self.actions), 1)
        self.assertEqual([kind for kind, _params in self.stages], ["enter", "exit"])

    def test_failed_stage_exit_turns_an_apparently_complete_run_into_failure(self):
        self.exit_status = {
            "ok": False,
            "error": {"kind": "stage_not_ready", "message": "thinking stage failed"},
        }
        self.manager.define({
            "name": "single-action",
            "steps": [
                {"type": "action", "params": {"op": "key", "combo": "esc"}},
                {"type": "visual_assert", "condition": {"stable": {"for_ms": 100}}},
            ],
        })
        run = self.manager.run("single-action")
        self.assertTrue(self.wait_for(lambda: self.manager.status(run["run_id"])["status"] == "failed"))

        failed = self.manager.status(run["run_id"])
        self.assertEqual(failed["error"]["kind"], "stage_exit_failed")
        self.assertFalse(failed["stage_exit"]["ok"])

    def test_only_one_run_is_active_and_stop_interrupts_a_visual_wait(self):
        definition = {
            "name": "long-wait",
            "steps": [{"type": "visual_wait", "condition": {"scene_rev": {"gte": 99}}, "timeout_s": 30}],
        }
        self.manager.define(definition)
        self.world.condition_gate = threading.Event()
        run = self.manager.run("long-wait")
        with self.assertRaises(ValueError):
            self.manager.run("long-wait")
        stopped = self.manager.stop(run["run_id"])
        self.assertEqual(stopped["status"], "stopped")
        self.world.condition_gate.set()
        self.assertTrue(self.wait_for(lambda: self.manager.status(run["run_id"])["status"] == "stopped"))

        self.assertEqual(stopped["run_id"], run["run_id"])
        self.assertEqual(self.manager.status(run["run_id"])["status"], "stopped")

    def test_leading_visual_wait_does_not_hold_the_interactive_stage(self):
        self.manager.define({
            "name": "wait-then-act",
            "steps": [
                {"type": "visual_wait", "condition": {"scene_rev": {"gte": 42}}, "timeout_s": 5},
                {"type": "action", "params": {"op": "key", "combo": "esc"}},
                {"type": "visual_assert", "condition": {"stable": {"for_ms": 100}}},
            ],
        })
        self.world.condition_gate = threading.Event()
        run = self.manager.run("wait-then-act")
        self.assertTrue(self.wait_for(lambda: len(self.world.wait_calls) >= 1))
        stages_during_wait = list(self.stages)
        self.world.condition_gate.set()
        self.assertTrue(self.wait_for(lambda: self.manager.status(run["run_id"])["status"] == "completed"))

        self.assertEqual(stages_during_wait, [])
        self.assertEqual([kind for kind, _params in self.stages], ["enter", "exit"])

    def test_definition_validation_is_bounded_and_rejects_semantic_or_unknown_steps(self):
        invalid = [
            {"name": "empty", "steps": []},
            {"name": "unknown", "steps": [{"type": "ask_vlm", "prompt": "what is this"}]},
            {"name": "too-many", "steps": [{"type": "sleep", "seconds": 0.01}] * 33},
            {"name": "bad-click", "steps": [{"type": "visual_click"}]},
            {"name": "bad-wait", "steps": [{"type": "visual_wait", "condition": {"invented": {}}}]},
            {"name": "missing-postcondition", "steps": [{"type": "action", "params": {"op": "key", "combo": "esc"}}]},
            {
                "name": "assert-before-last-input",
                "steps": [
                    {"type": "visual_assert", "condition": {"stable": {"for_ms": 100}}},
                    {"type": "action", "params": {"op": "key", "combo": "esc"}},
                ],
            },
        ]
        for definition in invalid:
            with self.subTest(name=definition["name"]):
                with self.assertRaises(ValueError):
                    self.manager.define(definition)

    def test_fire_and_forget_override_runs_but_evidence_stays_unverified(self):
        self.manager.define({
            "name": "best-effort",
            "require_confirmation": False,
            "steps": [{"type": "action", "params": {"op": "key", "combo": "esc"}}],
        })
        run = self.manager.run("best-effort")
        self.assertTrue(self.wait_for(lambda: self.manager.status(run["run_id"])["status"] == "completed"))

        finished = self.manager.status(run["run_id"])
        self.assertEqual(finished["verification"]["status"], "unverified")
        self.assertEqual(finished["verification"]["level"], 2)
        self.assertIn("postcondition_missing_after_last_input", finished["verification"]["basis"])

    def test_dirty_input_cannot_be_confirmed_by_a_later_postcondition(self):
        self.manager.define({
            "name": "dirty-input-confirmation",
            "steps": [
                {"type": "action", "params": {"op": "key", "combo": "enter"}},
                {
                    "type": "visual_assert",
                    "condition": {"stable": {"for_ms": 100}},
                    "timeout_s": 1.0,
                },
            ],
        })
        self.job_results.append({
            "ok": True,
            "status": "done",
            "result": {
                "ok": True,
                "motion_telemetry": {
                    "external_pointer_interference": True,
                    "pointer_on_target": True,
                },
            },
        })
        run = self.manager.run("dirty-input-confirmation")
        self.assertTrue(self.wait_for(lambda: self.manager.status(run["run_id"])["status"] == "completed"))

        finished = self.manager.status(run["run_id"])
        verification = finished["verification"]
        self.assertEqual(verification["status"], "unverified")
        self.assertEqual(verification["level"], 1)
        self.assertEqual(verification["clean_inputs"], 0)
        self.assertIn("input_telemetry_dirty", verification["basis"])
        self.assertIsNotNone(verification["postcondition"])

    def test_best_effort_override_cannot_be_promoted_by_postcondition(self):
        self.manager.define({
            "name": "best-effort-with-assert",
            "require_confirmation": False,
            "steps": [
                {"type": "action", "params": {"op": "key", "combo": "enter"}},
                {
                    "type": "visual_assert",
                    "condition": {"stable": {"for_ms": 100}},
                    "timeout_s": 1.0,
                },
            ],
        })
        run = self.manager.run("best-effort-with-assert")
        self.assertTrue(self.wait_for(lambda: self.manager.status(run["run_id"])["status"] == "completed"))

        finished = self.manager.status(run["run_id"])
        verification = finished["verification"]
        self.assertEqual(verification["status"], "unverified")
        self.assertEqual(verification["level"], 2)
        self.assertFalse(verification["require_confirmation"])
        self.assertIn("require_confirmation_false", verification["basis"])
        self.assertEqual(
            finished["receipt"]["verification"]["status"], "unverified"
        )

    def test_receipts_are_hashed_and_survive_manager_restart(self):
        self.manager.define(self.definition())
        run = self.manager.run("publish-form", bindings={"window_hwnd": 1234})
        self.assertTrue(self.wait_for(lambda: self.manager.status(run["run_id"])["status"] == "completed"))
        finished = self.manager.status(run["run_id"])
        self.manager.shutdown()
        self.manager = self.make_manager()
        receipts = self.manager.receipts()

        self.assertEqual(receipts["count"], 1)
        self.assertEqual(receipts["receipts"][0]["run_id"], run["run_id"])
        self.assertEqual(receipts["receipts"][0]["verification"]["status"], "confirmed")
        self.assertEqual(receipts["receipts"][0]["sha256"], finished["receipt"]["sha256"])

    def test_tampered_receipt_is_rejected_during_restore(self):
        self.manager.define({
            "name": "local-note",
            "steps": [{"type": "emit", "payload": {"ok": True}}],
        })
        run = self.manager.run("local-note")
        self.assertTrue(self.wait_for(lambda: self.manager.status(run["run_id"])["status"] == "completed"))
        self.manager.shutdown()

        receipt_file = self.tempdir.name + "/visual_skill_receipts.json"
        with open(receipt_file, encoding="utf-8") as handle:
            payload = json.load(handle)
        payload["receipts"][0]["verification"]["status"] = "failed"
        with open(receipt_file, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)

        self.manager = self.make_manager()
        receipts = self.manager.receipts()
        self.assertEqual(receipts["count"], 0)
        self.assertIn("invalid SHA-256 integrity", receipts["restore_error"])
        self.assertIn(
            "invalid SHA-256 integrity",
            self.manager.status()["receipt_restore_error"],
        )

    def test_run_ids_do_not_collide_with_persisted_receipts_after_restart(self):
        self.manager.define({
            "name": "local-note",
            "steps": [{"type": "emit", "payload": {"ok": True}}],
        })
        first = self.manager.run("local-note")
        self.assertTrue(self.wait_for(lambda: self.manager.status(first["run_id"])["status"] == "completed"))
        self.manager.shutdown()
        self.manager = self.make_manager()
        second = self.manager.run("local-note")
        self.assertTrue(self.wait_for(lambda: self.manager.status(second["run_id"])["status"] == "completed"))

        receipt = self.manager.receipts(second["run_id"])
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(receipt["run_id"], second["run_id"])
        self.assertEqual(receipt["receipt_id"], "vr-" + second["run_id"])


if __name__ == "__main__":
    unittest.main()
