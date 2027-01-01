import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from desktop_agent import daemon as agent_daemon
from desktop_agent.motion_records import (
    ActionHistory,
    MotionBlockStore,
    MAX_DIRECT_POINTS,
)


class ActionHistoryTests(unittest.TestCase):
    def test_history_records_resolved_actions_and_selects_ids_across_calls(self):
        history = ActionHistory(max_records=4)
        first = history.record(
            "job-1",
            {"op": "move", "x": 100.4, "y": 80.6, "duration": 0.6},
            target_hwnd=50,
            input_surface_hwnd=50,
            target_pid=500,
            result={"ok": True, "x": 100, "y": 81},
        )
        second = history.record(
            "job-2",
            {"op": "drag", "x1": 10, "y1": 20, "x2": 30, "y2": 40, "duration": 0.4},
            target_hwnd=50,
            input_surface_hwnd=50,
            target_pid=500,
        )
        third = history.record(
            "job-3",
            {"op": "key", "combo": "ctrl+z"},
            target_hwnd=50,
            input_surface_hwnd=50,
            target_pid=500,
        )
        self.assertEqual([first["record_id"], second["record_id"], third["record_id"]], ["ar-1", "ar-2", "ar-3"])
        self.assertNotIn("duration", first["params"])
        self.assertEqual(first["params"]["x"], 100.4)
        self.assertEqual(first["target_pid"], 500)
        selected = history.select(start_record_id="ar-1", end_record_id="ar-2")
        self.assertEqual([item["record_id"] for item in selected], ["ar-1", "ar-2"])
        selected = history.select(record_ids=["ar-3", "ar-1"])
        self.assertEqual([item["op"] for item in selected], ["key", "move"])
        for index in range(4):
            history.record("job-x", {"op": "key", "combo": "right"})
        with self.assertRaises(ValueError):
            history.select(record_ids=["ar-1"])


class MotionBlockStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "motion_blocks.json"
        self.store = MotionBlockStore()
        self.records = [
            {"record_id": "ar-1", "op": "move", "target_hwnd": 50, "target_pid": 500, "params": {"op": "move", "x": 100.0, "y": 100.0}},
            {"record_id": "ar-2", "op": "click", "target_hwnd": 50, "target_pid": 500, "params": {"op": "click", "x": 200.0, "y": 150.0, "button": "left", "count": 1}},
            {"record_id": "ar-3", "op": "drag", "target_hwnd": 50, "target_pid": 500, "params": {"op": "drag", "x1": 100.0, "y1": 200.0, "x2": 300.0, "y2": 400.0, "button": "left"}},
            {"record_id": "ar-4", "op": "key", "target_hwnd": 50, "target_pid": 500, "params": {"op": "key", "combo": "ctrl+z"}},
        ]

    def test_fixed_and_parameterized_offsets_apply_to_move_click_and_drag(self):
        block = self.store.create({
            "name": "shadow-stroke",
            "origin": [100, 100],
            "offsets": [
                {"record_id": "ar-2", "dx": 5, "dy": -10},
                {"record_id": "ar-3", "dx_param": "shadow_dx", "dy_param": "shadow_dy"},
            ],
            "parameters": {
                "shadow_dx": {"default": 7, "min": -100, "max": 100},
                "shadow_dy": {"default": -3, "min": -100, "max": 100},
            },
        }, self.records)
        self.assertEqual(block["source_target_hwnd"], 50)
        self.assertEqual(block["source_target_pid"], 500)
        resolved_block, values, actions = self.store.resolve_run(
            "shadow-stroke",
            {"shadow_dx": 20, "origin_x": 110, "origin_y": 120},
        )
        self.assertEqual(len(actions), 4)
        self.assertEqual(actions[0]["params"]["x"], 110.0)
        self.assertEqual(actions[0]["params"]["y"], 120.0)
        self.assertEqual(actions[1]["params"]["x"], 215.0)
        self.assertEqual(actions[1]["params"]["y"], 160.0)
        self.assertEqual(actions[2]["params"]["x1"], 130.0)
        self.assertEqual(actions[2]["params"]["y1"], 217.0)
        self.assertEqual(actions[2]["params"]["x2"], 330.0)
        self.assertEqual(actions[2]["params"]["y2"], 417.0)
        self.assertEqual(actions[3]["params"]["combo"], "ctrl+z")
        self.assertEqual(values["shadow_dx"], 20.0)

    def test_parameter_validation_and_session_only_storage(self):
        with self.assertRaises(ValueError):
            self.store.create({
                "name": "bad",
                "parameters": {"dx": {"default": 10, "min": -5, "max": 5}},
                "offsets": [{"record_id": "ar-1", "dx_param": "dx"}],
            }, self.records)
        type_record = {
            "record_id": "ar-9",
            "op": "type",
            "target_hwnd": 50,
            "target_pid": 500,
            "params": {"op": "type", "text": "secret", "use_clipboard": False},
        }
        block = self.store.create({"name": "typed-secret"}, [type_record])
        self.assertTrue(block["sensitive"])
        self.assertFalse(block["persistent"])
        self.assertEqual(block["storage"], "session")
        self.assertFalse(self.path.exists())
        with self.assertRaises(ValueError):
            self.store.resolve_run("typed-secret", {"unknown": 1})

    def test_clear_releases_all_recorded_blocks(self):
        self.store.create({"name": "first"}, self.records[:1])
        self.store.create({"name": "second"}, self.records[1:2])
        self.assertEqual(self.store.clear(), 2)
        self.assertEqual(self.store.list()["count"], 0)
        with self.assertRaises(ValueError):
            self.store.get("first")

    def test_bindings_turn_recorded_setup_fields_into_semantic_parameters(self):
        records = self.records + [
            {"record_id": "ar-5", "op": "type", "target_hwnd": 50, "target_pid": 500, "params": {"op": "type", "text": "#000000", "use_clipboard": False}},
            {"record_id": "ar-6", "op": "click", "target_hwnd": 50, "target_pid": 500, "params": {"op": "click", "x": 220.0, "y": 300.0, "button": "left", "count": 2}},
        ]
        block = self.store.create({
            "name": "configure-brush",
            "description": "Apply color and click count to the current brush",
            "purpose": "setup",
            "record_ids": ["ar-1", "ar-2", "ar-3", "ar-4", "ar-5", "ar-6"],
            "bindings": [
                {"record_id": "ar-4", "field": "combo", "parameter": "undo_key"},
                {"record_id": "ar-5", "field": "text", "parameter": "color"},
                {"record_id": "ar-6", "field": "count", "parameter": "copies"},
            ],
            "parameters": {
                "color": {"type": "string", "default": "#000000", "max_length": 16},
                "copies": {"type": "number", "default": 2, "min": 1, "max": 10},
                "undo_key": {"type": "choice", "choices": ["ctrl+z", "ctrl+y"], "default": "ctrl+z"},
            },
        }, records)
        self.assertEqual(block["purpose"], "setup")
        self.assertEqual({item["parameter"] for item in block["bindings"]}, {"color", "copies", "undo_key"})
        _block, values, actions = self.store.resolve_run(
            "configure-brush",
            {"color": "#E0A26E", "copies": 3, "undo_key": "ctrl+y"},
        )
        by_id = {item["record_id"]: item["params"] for item in actions}
        self.assertEqual(by_id["ar-4"]["combo"], "ctrl+y")
        self.assertEqual(by_id["ar-5"]["text"], "#E0A26E")
        self.assertEqual(by_id["ar-6"]["count"], 3)
        self.assertEqual(values["color"], "#E0A26E")
        with self.assertRaises(ValueError):
            self.store.create({
                "name": "bad-binding",
                "record_ids": ["ar-2"],
                "bindings": [{"record_id": "ar-2", "field": "x", "parameter": "xpos"}],
            }, self.records)

    def test_workflow_template_generalizes_across_form_selector_scroll_and_batch(self):
        records = [
            {"record_id": "ar-10", "op": "click", "target_hwnd": 50, "target_pid": 500, "params": {"op": "click", "x": 100.0, "y": 100.0, "button": "left", "count": 1}},
            {"record_id": "ar-11", "op": "type", "target_hwnd": 50, "target_pid": 500, "params": {"op": "type", "text": "report.txt", "use_clipboard": False}},
            {"record_id": "ar-12", "op": "scroll", "target_hwnd": 50, "target_pid": 500, "params": {"op": "scroll", "x": 500.0, "y": 300.0, "steps": 3, "horizontal": False}},
            {"record_id": "ar-13", "op": "click", "target_hwnd": 50, "target_pid": 500, "params": {"op": "click", "x": 200.0, "y": 140.0, "button": "left", "count": 1}},
            {"record_id": "ar-14", "op": "key", "target_hwnd": 50, "target_pid": 500, "params": {"op": "key", "combo": "ctrl+enter"}},
            {"record_id": "ar-15", "op": "click", "target_hwnd": 50, "target_pid": 500, "params": {"op": "click", "x": 220.0, "y": 260.0, "button": "left", "count": 2}},
        ]
        block = self.store.create({
            "name": "publish-report",
            "description": "Fill a report, choose an export option, submit and repeat the send action.",
            "purpose": "publish",
            "record_ids": [item["record_id"] for item in records],
            "offsets": [{"record_id": "ar-13", "dx_param": "option_dx", "dy_param": "option_dy"}],
            "bindings": [
                {"record_id": "ar-11", "field": "text", "parameter": "filename"},
                {"record_id": "ar-11", "field": "use_clipboard", "parameter": "clipboard"},
                {"record_id": "ar-12", "field": "steps", "parameter": "page_steps"},
                {"record_id": "ar-12", "field": "horizontal", "parameter": "horizontal"},
                {"record_id": "ar-14", "field": "combo", "parameter": "submit_shortcut"},
                {"record_id": "ar-15", "field": "count", "parameter": "copies"},
            ],
            "parameters": {
                "filename": {"type": "string", "default": "report.txt", "max_length": 80},
                "clipboard": {"type": "boolean", "default": False},
                "page_steps": {"type": "number", "default": 3, "min": 0, "max": 20},
                "horizontal": {"type": "boolean", "default": False},
                "option_dx": {"type": "number", "default": 0, "min": -200, "max": 200},
                "option_dy": {"type": "number", "default": 0, "min": -200, "max": 200},
                "submit_shortcut": {"type": "choice", "choices": ["ctrl+enter", "alt+s"], "default": "ctrl+enter"},
                "copies": {"type": "number", "default": 2, "min": 1, "max": 10},
            },
        }, records)
        self.assertEqual(block["purpose"], "publish")
        _block, _values, actions = self.store.resolve_run(
            "publish-report",
            {
                "filename": "summary.csv",
                "clipboard": True,
                "page_steps": 7,
                "horizontal": True,
                "option_dx": 45,
                "option_dy": 18,
                "submit_shortcut": "alt+s",
                "copies": 3,
            },
        )
        by_id = {item["record_id"]: item["params"] for item in actions}
        self.assertEqual(by_id["ar-10"]["x"], 100.0)
        self.assertEqual(by_id["ar-11"]["text"], "summary.csv")
        self.assertTrue(by_id["ar-11"]["use_clipboard"])
        self.assertEqual(by_id["ar-12"]["steps"], 7.0)
        self.assertTrue(by_id["ar-12"]["horizontal"])
        self.assertEqual(by_id["ar-13"]["x"], 245.0)
        self.assertEqual(by_id["ar-13"]["y"], 158.0)
        self.assertEqual(by_id["ar-14"]["combo"], "alt+s")
        self.assertEqual(by_id["ar-15"]["count"], 3.0)


class DirectRecordedMotionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, self.temp.name)
        self.addCleanup(self.daemon.close)
        self.target = {
            "hwnd": 50,
            "title": "Paint",
            "pid": 500,
            "rect": [0, 0, 1000, 800],
        }

    def test_direct_drag_sends_all_points_without_sleep_or_60hz_timing(self):
        daemon = self.daemon
        daemon._validate_recorded_point = lambda x, y: (int(round(x)), int(round(y)))
        events = []
        with mock.patch.object(agent_daemon.BASE.user32, "SetCursorPos", side_effect=lambda x, y: events.append(("set", x, y)) or True), \
                mock.patch.object(agent_daemon.BASE, "move_pointer_absolute", side_effect=lambda x, y: events.append(("emit", x, y))), \
                mock.patch.object(agent_daemon.BASE, "mouse_event", side_effect=lambda flag, delta=0, dx=0, dy=0: events.append(("mouse", flag))), \
                mock.patch.object(agent_daemon.time, "sleep") as sleep:
            result = daemon._run_direct_motion_action(
                {"op": "drag", "params": {"x1": 0, "y1": 0, "x2": 80, "y2": 0, "button": "left"}},
                pace_ms=0,
                batch_points=64,
                point_state={"limit": MAX_DIRECT_POINTS, "used": 0},
                started_monotonic=time.monotonic(),
                max_duration_s=30,
                draft_check=lambda: None,
            )
        self.assertEqual(result["points"], 21)
        self.assertEqual(sum(event[0] == "set" for event in events), 1)
        self.assertEqual(sum(event[0] == "emit" for event in events), 20)
        self.assertEqual(sum(event[0] == "mouse" for event in events), 2)
        sleep.assert_not_called()

    def test_recorded_run_rejects_rebound_target_and_executes_with_direct_history(self):
        daemon = self.daemon
        record = daemon.action_history.record(
            "source-job",
            {"op": "move", "x": 100, "y": 120},
            target_hwnd=50,
            input_surface_hwnd=50,
            target_pid=500,
            result={"ok": True},
        )
        daemon.motion_record_create({
            "name": "move-origin",
            "record_ids": [record["record_id"]],
            "parameters": {"origin_x": {"default": 100}, "origin_y": {"default": 120}},
        })
        descriptions = {50: self.target}
        with mock.patch.object(agent_daemon.BASE, "describe_window", side_effect=lambda hwnd: descriptions[int(hwnd)]), \
                mock.patch.object(agent_daemon.BASE.user32, "GetForegroundWindow", return_value=50), \
                mock.patch.object(agent_daemon.BASE.user32, "GetSystemMetrics", side_effect=lambda index: 1000 if index == 0 else 800), \
                mock.patch.object(agent_daemon.BASE.user32, "SetCursorPos", return_value=True) as move:
            result = daemon.motion_record_run({
                "name": "move-origin",
                "window_hwnd": 50,
                "parameters": {"origin_x": 140},
            })
        self.assertEqual(result["input_mode"], "direct")
        self.assertEqual(result["executed_count"], 1)
        self.assertEqual(result["actions"][0]["result"]["x"], 140)
        self.assertEqual(result["actions"][0]["result"]["y"], 120)
        self.assertIsNotNone(result["actions"][0]["action_record_id"])
        move.assert_called_once_with(140, 120)
        with self.assertRaises(agent_daemon.AgentRequestError) as caught:
            daemon.motion_record_run({"name": "move-origin", "window_hwnd": 51, "parameters": {}})
        self.assertEqual(caught.exception.kind, "recorded_block_target_changed")

    def test_direct_block_checks_draft_between_subactions(self):
        daemon = self.daemon
        first = daemon.action_history.record(
            "source-1", {"op": "move", "x": 100, "y": 120},
            target_hwnd=50, input_surface_hwnd=50, target_pid=500,
        )
        second = daemon.action_history.record(
            "source-2", {"op": "key", "combo": "right"},
            target_hwnd=50, input_surface_hwnd=50, target_pid=500,
        )
        daemon.motion_record_create({
            "name": "move-then-key",
            "record_ids": [first["record_id"], second["record_id"]],
        })
        draft = {"revision": 9, "value": "停", "priority": 1000}
        checks = [0]

        def draft_check(checkpoint):
            checks[0] += 1
            if checks[0] >= 3:
                raise agent_daemon.DraftInterventionError(draft, checkpoint)

        with mock.patch.object(agent_daemon.BASE, "describe_window", side_effect=lambda hwnd: dict(self.target)), \
                mock.patch.object(agent_daemon.BASE.user32, "GetForegroundWindow", return_value=50), \
                mock.patch.object(agent_daemon.BASE.user32, "GetSystemMetrics", side_effect=lambda index: 1000 if index == 0 else 800), \
                mock.patch.object(agent_daemon.BASE.user32, "SetCursorPos", return_value=True) as move, \
                mock.patch.object(agent_daemon.BASE, "press_combo") as press, \
                mock.patch.object(daemon, "_raise_if_draft_pending", side_effect=draft_check):
            with self.assertRaises(agent_daemon.DraftInterventionError):
                daemon.motion_record_run({"name": "move-then-key", "window_hwnd": 50})
        move.assert_called_once_with(100, 120)
        press.assert_not_called()
        self.assertEqual(len(daemon.action_history.records), 3)

    def test_session_release_clears_blocks_and_startup_discards_legacy_file(self):
        daemon = self.daemon
        daemon._claim_native_session("session-release-blocks")
        record = daemon.action_history.record(
            "source-job",
            {"op": "move", "x": 100, "y": 120},
            target_hwnd=50,
            input_surface_hwnd=50,
            target_pid=500,
        )
        daemon.motion_record_create({
            "name": "session-move",
            "record_ids": [record["record_id"]],
        })
        self.assertEqual(daemon.motion_record_list()["count"], 1)
        daemon.restore_session({"session_id": "session-release-blocks"})
        self.assertEqual(daemon.motion_record_list()["count"], 0)

        legacy = Path(self.temp.name) / "motion_blocks.json"
        legacy.write_text('{"blocks": [{"name": "old"}]}', encoding="utf-8")
        replacement = agent_daemon.AgentDaemon("127.0.0.1", 0, self.temp.name)
        self.addCleanup(replacement.close)
        self.assertFalse(legacy.exists())
        self.assertEqual(replacement.motion_record_list()["count"], 0)


if __name__ == "__main__":
    unittest.main()
