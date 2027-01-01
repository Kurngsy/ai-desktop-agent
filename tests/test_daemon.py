from pathlib import Path
import tempfile
import unittest
from unittest import mock

from desktop_agent import daemon as agent_daemon


def window_info(hwnd, title, rect, pid=100, foreground=False):
    return {
        "hwnd": hwnd,
        "title": title,
        "pid": pid,
        "rect": list(rect),
        "foreground": foreground,
    }


class DaemonHelperTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, self.tempdir.name)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_window_hwnd_is_authoritative_when_title_changes(self):
        infos = {
            11: window_info(11, "renamed window", [100, 50, 900, 700]),
            22: window_info(22, "other", [0, 0, 400, 300]),
        }
        with mock.patch.object(agent_daemon.BASE, "visible_top_windows", return_value=[11, 22]), \
                mock.patch.object(agent_daemon.BASE, "describe_window", side_effect=lambda hwnd: infos[hwnd]):
            found = self.daemon.find_window_info("stale title", window_hwnd=11)
        self.assertEqual(found["hwnd"], 11)
        self.assertEqual(found["matched_by"], "window_hwnd")
        self.assertEqual(found["match_count"], 1)

    def test_window_not_found_error_lists_recovery_context(self):
        infos = [
            window_info(11, "one", [0, 0, 100, 100]),
            window_info(22, "two", [0, 0, 200, 200], foreground=True),
        ]
        with mock.patch.object(self.daemon, "visible_window_infos", return_value=infos):
            with self.assertRaises(agent_daemon.WindowNotFoundError) as caught:
                self.daemon.find_window_info("missing")
        payload = agent_daemon.serialize_error(caught.exception)
        self.assertEqual(payload["kind"], "window_not_found")
        self.assertEqual(payload["details"]["visible_window_count"], 2)
        self.assertEqual([item["hwnd"] for item in payload["details"]["visible_windows"]], [11, 22])
        self.assertIn("window_hwnd", payload["hint"])

    def test_window_relative_resolution_uses_bound_hwnd(self):
        info = window_info(11, "renamed", [1210, 0, 2560, 1380])
        info.update({"matched_by": "window_hwnd", "match_count": 1})
        with mock.patch.object(self.daemon, "find_window_info", return_value=info) as finder:
            resolved, target = self.daemon.resolve_point({
                "window_hwnd": 11,
                "window_title_contains": "stale",
                "x_from_left": 100,
                "y_from_top": 200,
            })
        finder.assert_called_once_with("stale", window_hwnd=11)
        self.assertEqual((resolved["x"], resolved["y"]), (1310.0, 200.0))
        self.assertEqual(resolved["resolved_window"]["hwnd"], 11)
        self.assertEqual(target["hwnd"], 11)

    def test_absolute_coordinates_still_resolve_bound_window_for_guard(self):
        info = window_info(11, "target", [1210, 0, 2560, 1380])
        with mock.patch.object(self.daemon, "find_window_info", return_value=info) as finder:
            resolved, target = self.daemon.resolve_point({"window_hwnd": 11, "x": 1250, "y": 300})
        finder.assert_called_once_with(None, window_hwnd=11)
        self.assertEqual(resolved["x"], 1250)
        self.assertEqual(target["hwnd"], 11)

    def test_cursor_coordinates_describe_all_snapshot_spaces(self):
        cursor = agent_daemon.cursor_coordinates(
            (1510, 100),
            region=[1210, 0, 1350, 800],
            image_size=[600, 356],
            window_rect=[1210, 0, 2560, 1380],
        )
        self.assertEqual((cursor["x"], cursor["y"], cursor["space"]), (1510, 100, "screen_px"))
        self.assertEqual(cursor["region_local"]["x"], 300)
        self.assertEqual(cursor["region_local"]["y"], 100)
        self.assertTrue(cursor["region_local"]["inside"])
        self.assertEqual(cursor["image"]["x"], 133.33)
        self.assertEqual(cursor["image"]["y"], 44.5)
        self.assertTrue(cursor["image"]["inside"])
        self.assertEqual(cursor["window_local"]["x"], 300)
        self.assertTrue(cursor["window_local"]["inside"])

        outside = agent_daemon.cursor_coordinates((10, 20), region=[1210, 0, 1350, 800], image_size=[600, 356])
        self.assertFalse(outside["region_local"]["inside"])
        self.assertFalse(outside["image"]["inside"])

    def test_watcher_follows_bound_window_geometry(self):
        initial = window_info(11, "target", [1210, 0, 2560, 1380])
        initial.update({"matched_by": "window_hwnd", "match_count": 1})
        moved = window_info(11, "renamed target", [1300, 40, 2650, 1420])
        with mock.patch.object(self.daemon, "find_window_info", return_value=initial):
            watcher = agent_daemon.RegionWatcher(
                self.daemon,
                "watch-test",
                {"window_hwnd": 11, "region": [100, 120, 200, 80], "follow_window": True},
            )
        self.assertEqual(watcher.region, [1310, 120, 200, 80])
        self.assertEqual(watcher.window_relative_region, [100, 120, 200, 80])
        with mock.patch.object(agent_daemon, "window_availability", return_value=(True, None)), \
                mock.patch.object(agent_daemon.BASE, "describe_window", return_value=moved):
            unavailable = watcher._refresh_tracked_window()
        self.assertIsNone(unavailable)
        self.assertEqual(watcher.region, [1400, 160, 200, 80])
        self.assertEqual(watcher.target_window["title"], "renamed target")
        self.assertEqual(watcher.target_window["matched_by"], "window_hwnd")
        self.assertEqual(watcher.target_window["match_count"], 1)
        self.assertEqual(watcher.window_binding_revision, 1)
        events, _cursor = self.daemon.events.read(since=0)
        self.assertTrue(any(event.get("type") == "watch_rebind" for event in events))

    def test_watcher_reports_window_loss(self):
        initial = window_info(11, "target", [1210, 0, 2560, 1380])
        initial.update({"matched_by": "window_hwnd", "match_count": 1})
        with mock.patch.object(self.daemon, "find_window_info", return_value=initial):
            watcher = agent_daemon.RegionWatcher(self.daemon, "watch-test", {"window_hwnd": 11, "region": [0, 0, 100, 100]})
        with mock.patch.object(agent_daemon, "window_availability", return_value=(False, "window_closed")):
            unavailable = watcher._refresh_tracked_window()
        self.assertEqual(unavailable["reason"], "window_closed")
        error = watcher._window_lost_error(unavailable)
        self.assertEqual(error.kind, "watched_window_unavailable")

    def test_watcher_can_keep_screen_region_fixed(self):
        initial = window_info(11, "target", [1210, 0, 2560, 1380])
        initial.update({"matched_by": "window_hwnd", "match_count": 1})
        with mock.patch.object(self.daemon, "find_window_info", return_value=initial):
            watcher = agent_daemon.RegionWatcher(
                self.daemon,
                "watch-test",
                {"window_hwnd": 11, "region": [100, 120, 200, 80], "follow_window": False},
            )
        with mock.patch.object(agent_daemon.BASE, "describe_window") as describe:
            self.assertIsNone(watcher._refresh_tracked_window())
            describe.assert_not_called()
        self.assertEqual(watcher.region, [1310, 120, 200, 80])

    def test_action_validation_returns_structured_missing_parameter(self):
        with self.assertRaises(agent_daemon.AgentRequestError) as caught:
            self.daemon.validate_action_params("move", {"window_hwnd": 11, "y_from_top": 20})
        self.assertEqual(caught.exception.kind, "missing_coordinates")
        self.assertIn("x", caught.exception.details["missing_axes"])

        with self.assertRaises(agent_daemon.AgentRequestError) as caught:
            self.daemon.validate_action_params("scroll", {})
        self.assertEqual(caught.exception.kind, "missing_parameter")

        with self.assertRaises(agent_daemon.AgentRequestError) as caught:
            self.daemon.validate_action_params("click", {"x_from_left": 10, "y_from_top": 20})
        self.assertEqual(caught.exception.kind, "window_matcher_required")

    def test_drag_accepts_suffix_relative_coordinates(self):
        self.daemon.validate_action_params("drag", {
            "window_hwnd": 11,
            "x1_from_left": 10,
            "y1_from_top": 20,
            "x2_from_left": 30,
            "y2_from_top": 40,
        })

    def test_interruptible_drag_emits_real_move_events_while_button_is_down(self):
        moves = []
        buttons = []

        def fake_move(x, y, duration, **kwargs):
            moves.append((x, y, duration, bool(kwargs.get("emit_mouse_moves"))))
            return {
                "start_position": [0, 0],
                "target_position": [int(x), int(y)],
                "end_position": [int(x), int(y)],
                "external_pointer_interference": False,
                "pointer_on_target": True,
            }

        with mock.patch.object(agent_daemon, "instrumented_move_to", side_effect=fake_move), \
                mock.patch.object(
                    agent_daemon.BASE,
                    "mouse_event",
                    side_effect=lambda flag, data=0, dx=0, dy=0: buttons.append(flag),
                ), \
                mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(80, 0)), \
                mock.patch.object(agent_daemon, "interruptible_sleep"):
            result = agent_daemon.interruptible_drag(
                0, 0, 80, 0, duration=0.1, button="left", interrupt_check=lambda: None
            )

        self.assertTrue(result["dragged"])
        self.assertFalse(moves[0][3])
        self.assertTrue(moves[1][3])
        self.assertEqual(
            buttons,
            [agent_daemon.BASE.MOUSEEVENTF_LEFTDOWN, agent_daemon.BASE.MOUSEEVENTF_LEFTUP],
        )

    def test_absolute_pointer_move_uses_normalized_virtual_desktop_coordinates(self):
        metrics = {76: 0, 77: 0, 78: 2560, 79: 1380}
        with mock.patch.object(
            agent_daemon.BASE.user32,
            "GetSystemMetrics",
            side_effect=lambda index: metrics[index],
        ), mock.patch.object(agent_daemon.BASE, "mouse_event") as mouse_event, \
                mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(140, 60)):
            agent_daemon.BASE.move_pointer_absolute(140, 60)

        expected_x = int(round(140 * 65535.0 / 2559.0))
        expected_y = int(round(60 * 65535.0 / 1379.0))
        mouse_event.assert_called_once_with(
            agent_daemon.BASE.MOUSEEVENTF_MOVE
            | agent_daemon.BASE.MOUSEEVENTF_ABSOLUTE
            | agent_daemon.BASE.MOUSEEVENTF_VIRTUALDESK,
            dx=expected_x,
            dy=expected_y,
        )

    def test_ui_tree_returns_bounded_uia_projection(self):
        info = window_info(11, "native form", [100, 50, 900, 700])
        info.update({"matched_by": "window_hwnd", "match_count": 1})
        projection = {
            "elements": [{"element_id": "e3", "name": "Save", "role": "Button"}],
            "returned_count": 1,
            "matched_count": 1,
            "descendant_count": 20,
            "truncated": False,
        }
        inspector = mock.Mock()
        inspector.elements_for_hwnd.return_value = projection
        with mock.patch.object(self.daemon, "find_window_info", return_value=info) as finder, \
                mock.patch.object(agent_daemon.BASE, "UIAInspector", return_value=inspector):
            result = self.daemon.ui_tree({
                "window_hwnd": 11,
                "max_elements": 7,
                "interactive_only": True,
                "include_offscreen": False,
                "query": "save",
            })
        finder.assert_called_once_with(
            title_contains="", window_hwnd=11, exact_title="", pid=None,
        )
        inspector.elements_for_hwnd.assert_called_once_with(
            11, max_elements=7, interactive_only=True,
            include_offscreen=False, query="save",
        )
        self.assertEqual(result["backend"], "uia")
        self.assertEqual(result["coordinate_space"], "screen_px")
        self.assertEqual(result["elements"][0]["name"], "Save")

    def test_ui_tree_failure_preserves_visual_fallback(self):
        info = window_info(11, "canvas", [100, 50, 900, 700])
        info.update({"matched_by": "window_hwnd", "match_count": 1})
        with mock.patch.object(self.daemon, "find_window_info", return_value=info), \
                mock.patch.object(agent_daemon.BASE, "UIAInspector", side_effect=RuntimeError("COM unavailable")):
            with self.assertRaises(agent_daemon.AgentRequestError) as caught:
                self.daemon.ui_tree({"window_hwnd": 11})
        self.assertEqual(caught.exception.kind, "ui_automation_unavailable")
        self.assertIn("snapshot", caught.exception.hint)

    def test_uia_element_record_exposes_actionable_coordinates(self):
        class Rect(object):
            left, top, right, bottom = 120.2, 240.8, 300.9, 280.1

        class Element(object):
            CurrentBoundingRectangle = Rect()
            CurrentControlType = 50000
            CurrentName = "Save"
            CurrentAutomationId = "saveButton"
            CurrentClassName = "Button"
            CurrentIsEnabled = True
            CurrentIsKeyboardFocusable = True
            CurrentHasKeyboardFocus = False
            CurrentIsOffscreen = False
            CurrentAcceleratorKey = "Ctrl+S"
            CurrentAccessKey = ""

        record = agent_daemon.BASE.UIAInspector._element_record(
            Element(), 3, [0, 0, 1000, 1000],
        )
        self.assertEqual(record["element_id"], "e3")
        self.assertEqual(record["role"], "Button")
        self.assertEqual(record["center"], [210, 260])
        self.assertEqual(record["coordinate_space"], "screen_px")
        self.assertTrue(record["interactive"])

    def test_uia_projection_filters_noise_and_reports_truncation(self):
        class Rect(object):
            left, top, right, bottom = 10, 10, 90, 40

        def element(control_type, name):
            obj = mock.Mock()
            obj.CurrentBoundingRectangle = Rect()
            obj.CurrentControlType = control_type
            obj.CurrentName = name
            obj.CurrentAutomationId = ""
            obj.CurrentClassName = "Test"
            obj.CurrentIsEnabled = True
            obj.CurrentIsKeyboardFocusable = True
            obj.CurrentHasKeyboardFocus = False
            obj.CurrentIsOffscreen = False
            obj.CurrentAcceleratorKey = ""
            obj.CurrentAccessKey = ""
            return obj

        raw = [element(50033, ""), element(50000, "Save"), element(50000, "Delete")]
        collection = mock.Mock(Length=len(raw))
        collection.GetElement.side_effect = lambda index: raw[index]
        root = mock.Mock()
        root.FindAll.return_value = collection
        inspector = object.__new__(agent_daemon.BASE.UIAInspector)
        inspector.uia = mock.Mock(ElementFromHandle=mock.Mock(return_value=root))
        inspector.true_condition = object()
        with mock.patch.object(agent_daemon.BASE, "window_rect", return_value=[0, 0, 500, 500]):
            tree = inspector.elements_for_hwnd(11, max_elements=1, interactive_only=True)
        self.assertEqual(tree["returned_count"], 1)
        self.assertEqual(tree["matched_count"], 2)
        self.assertEqual(tree["descendant_count"], 3)
        self.assertTrue(tree["truncated"])
        self.assertEqual(tree["elements"][0]["name"], "Save")

    def test_generic_key_and_value_errors_are_structured(self):
        missing = agent_daemon.serialize_error(KeyError("id"))
        self.assertEqual(missing["kind"], "missing_parameter")
        self.assertEqual(missing["details"]["parameter"], "id")
        invalid = agent_daemon.serialize_error(ValueError("region must contain four integers"))
        self.assertEqual(invalid["kind"], "invalid_value")
        self.assertIn("hint", invalid)


if __name__ == "__main__":
    unittest.main()
