from pathlib import Path
import tempfile
import unittest
from unittest import mock

from desktop_agent import daemon as agent_daemon
from desktop_agent.session_initialization import (
    SessionBlockerRegistry,
    foreground_allows_session_focus,
    related_window_relation,
    select_session_blockers,
)


class SessionBlockerSelectionTests(unittest.TestCase):
    def test_selects_only_visible_windows_above_target_that_obstruct_it(self):
        target = {
            "hwnd": 50,
            "pid": 500,
            "rect": [1000, 0, 2000, 1000],
        }
        windows = [
            {"hwnd": 10, "pid": 10, "class_name": "Shell_TrayWnd", "rect": [1200, 0, 1800, 1000], "title": "Taskbar"},
            {"hwnd": 20, "pid": 500, "class_name": "Chrome_WidgetWin_1", "rect": [1000, 0, 2000, 1000], "title": "Target dialog"},
            {"hwnd": 30, "pid": 900, "class_name": "Chrome_WidgetWin_1", "rect": [1200, 0, 2000, 1000], "title": "ChatGPT"},
            {"hwnd": 40, "pid": 40, "class_name": "Popup", "rect": [1500, 400, 1800, 600], "title": "Overlap"},
            {"hwnd": 45, "pid": 45, "class_name": "Popup", "rect": [1490, 490, 1510, 510], "title": "Centre"},
            {"hwnd": 47, "pid": 47, "class_name": "Editor", "rect": [0, 0, 600, 1000], "title": "Unrelated"},
            {"hwnd": 50, "pid": 500, "class_name": "Browser", "rect": [1000, 0, 2000, 1000], "title": "Target"},
            {"hwnd": 60, "pid": 60, "class_name": "Editor", "rect": [1000, 0, 2000, 1000], "title": "Behind target"},
        ]
        selected = select_session_blockers(
            windows,
            target,
            agent={"hwnd": 30, "pid": 900},
        )
        self.assertEqual([item["hwnd"] for item in selected], [40, 45])
        self.assertGreater(selected[0]["overlap_ratio"], 0.05)
        self.assertTrue(selected[1]["covers_target_centre"])

    def test_focus_is_allowed_only_from_target_agent_or_managed_blocker(self):
        self.assertTrue(foreground_allows_session_focus({"hwnd": 50}, 50, 30, []))
        self.assertTrue(foreground_allows_session_focus({"hwnd": 30}, 50, 30, []))
        self.assertTrue(foreground_allows_session_focus({"hwnd": 40}, 50, 30, [40]))
        self.assertFalse(foreground_allows_session_focus({"hwnd": 80}, 50, 30, [40]))

    def test_related_popup_detection_follows_owner_chain_and_same_process_popup(self):
        target = {"hwnd": 50, "pid": 500}
        owner_map = {
            60: {"hwnd": 60, "pid": 500, "owner": 50, "popup_like": True},
            61: {"hwnd": 61, "pid": 500, "owner": 60, "popup_like": True},
            70: {"hwnd": 70, "pid": 500, "owner": 0, "popup_like": True},
            80: {"hwnd": 80, "pid": 800, "owner": 0, "popup_like": True},
        }
        describe = lambda hwnd: owner_map.get(hwnd, {})
        self.assertEqual(
            related_window_relation(target, owner_map[60], describe),
            "owned_dialog",
        )
        self.assertEqual(
            related_window_relation(target, owner_map[61], describe),
            "owned_dialog",
        )
        self.assertEqual(
            related_window_relation(target, owner_map[70], describe),
            "same_process_popup",
        )
        self.assertIsNone(
            related_window_relation(target, owner_map[80], describe)
        )


class BlockerRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "session_blockers.json"
        self.state = {77: "minimized", 78: "normal"}

    def tearDown(self):
        self.temp.cleanup()

    def registry(self):
        return SessionBlockerRegistry(
            self.path,
            exists=lambda hwnd: hwnd in self.state,
            is_minimized=lambda hwnd: self.state.get(hwnd) == "minimized",
            restore=self.set_normal,
        )

    def set_normal(self, hwnd):
        if hwnd not in self.state:
            return False
        self.state[hwnd] = "normal"
        return True

    def test_restore_records_exact_outcomes_and_clears_journal(self):
        registry = self.registry()
        registry.register("session-a", [
            {"hwnd": 77, "title": "Popup"},
            {"hwnd": 78, "title": "Already restored"},
            {"hwnd": 79, "title": "Closed"},
        ])
        self.assertTrue(self.path.exists())
        result = registry.restore("session-a", "release")
        self.assertEqual(result["restored"], 1)
        self.assertEqual(result["skipped"], 2)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(self.state[77], "normal")
        self.assertFalse(self.path.exists())

    def test_startup_recovery_restores_orphaned_journal_entries(self):
        first = self.registry()
        first.register("orphaned", [{"hwnd": 77, "title": "Popup"}])
        self.assertEqual(self.state[77], "minimized")
        recovered = self.registry().restore_orphans()
        self.assertEqual(recovered["restored"], 1)
        self.assertEqual(self.state[77], "normal")
        self.assertFalse(self.path.exists())


class DaemonSessionInitializationTests(unittest.TestCase):
    def make_daemon(self, foreground_role):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, temp.name)
        daemon.configure_context({"enabled": False})
        self.addCleanup(daemon.close)
        daemon.workspace_follower_config = {"agent_title_contains": "ChatGPT"}
        target = {
            "hwnd": 50,
            "title": "Target",
            "pid": 500,
            "class_name": "Browser",
            "rect": [1280, 0, 2560, 1380],
        }
        agent = {
            "hwnd": 30,
            "title": "ChatGPT",
            "pid": 900,
            "class_name": "Chrome_WidgetWin_1",
            "rect": [0, 0, 1280, 1380],
        }
        blocker = {
            "hwnd": 40,
            "title": "Popup",
            "pid": 40,
            "class_name": "Popup",
            "rect": [1400, 100, 2000, 800],
        }
        daemon.find_window_info = mock.Mock(
            side_effect=lambda *args, **kwargs: (
                agent if kwargs.get("title_contains") == "ChatGPT" else target
            )
        )
        daemon.visible_window_infos = mock.Mock(return_value=[blocker, agent, target])
        daemon._work_area_bounds = mock.Mock(return_value=[0, 0, 2560, 1380])
        daemon._foreground_classification = mock.Mock(return_value={
            "role": foreground_role,
            "hwnd": 30,
            "info": agent,
            "title": "ChatGPT",
            "rect": agent["rect"],
        })
        daemon._focus_window_internal = mock.Mock(return_value={
            "ok": True,
            "focused": True,
            "method": "set_foreground",
        })
        state = {40: "minimized"}
        daemon.session_blocker_registry = SessionBlockerRegistry(
            Path(temp.name) / "session_blockers.json",
            exists=lambda hwnd: hwnd in state,
            is_minimized=lambda hwnd: state.get(hwnd) == "minimized",
            restore=lambda hwnd: state.__setitem__(hwnd, "normal") is None,
        )
        return daemon, state

    def test_initialization_minimizes_blocker_focuses_and_restores(self):
        daemon, state = self.make_daemon("agent")
        with mock.patch.object(daemon, "_minimize_session_blocker_window", return_value=True):
            result = daemon.initialize_session({
                "session_id": "session-a",
                "window_title_contains": "Target",
            })
        self.assertTrue(result["ok"])
        self.assertEqual(result["target"]["hwnd"], 50)
        self.assertEqual([item["hwnd"] for item in result["managed_blockers"]], [40])
        self.assertEqual(result["focus"]["method"], "set_foreground")
        restored = daemon.restore_session({
            "session_id": "session-a",
            "reason": "release",
        })
        self.assertEqual(restored["restored"], 1)
        self.assertEqual(state[40], "normal")

    def test_pending_draft_defers_initial_focus(self):
        daemon, _state = self.make_daemon("agent")
        daemon._pending_draft = lambda: {"revision": 9, "value": "停"}
        with mock.patch.object(daemon, "_minimize_session_blocker_window", return_value=True):
            result = daemon.initialize_session({
                "session_id": "session-b",
                "window_hwnd": 50,
            })
        self.assertTrue(result["focus"]["deferred"])
        self.assertEqual(result["focus"]["reason"], "draft_intervention_pending")
        daemon._focus_window_internal.assert_not_called()

    def test_new_session_supersedes_old_session_and_old_input_is_rejected(self):
        daemon, _state = self.make_daemon("agent")
        with mock.patch.object(daemon, "_minimize_session_blocker_window", return_value=True):
            first = daemon.initialize_session({
                "session_id": "session-old",
                "window_hwnd": 50,
            })
            second = daemon.initialize_session({
                "session_id": "session-new",
                "window_hwnd": 50,
            })
        self.assertIsNone(first["superseded_session_id"])
        self.assertEqual(second["superseded_session_id"], "session-old")
        with self.assertRaises(agent_daemon.AgentRequestError) as caught:
            daemon.action({
                "session_id": "session-old",
                "op": "move",
                "x": 100,
                "y": 100,
            })
        self.assertEqual(caught.exception.kind, "native_session_superseded")
        self.assertTrue(daemon._native_session_active("session-new"))
        self.assertFalse(daemon._native_session_active("session-old"))

    def test_native_session_expires_without_allowing_late_input(self):
        daemon, _state = self.make_daemon("agent")
        daemon._claim_native_session("session-expiring")
        daemon.active_native_session_touched = (
            agent_daemon.time.monotonic()
            - agent_daemon.NATIVE_SESSION_IDLE_TTL_S
            - 1.0
        )
        with self.assertRaises(agent_daemon.AgentRequestError) as caught:
            daemon._assert_native_session("session-expiring")
        self.assertEqual(caught.exception.kind, "native_session_expired")
        self.assertIsNone(daemon.active_native_session_id)

    def test_native_action_skips_automatic_thinking_cursor_return(self):
        daemon, _state = self.make_daemon("agent")
        daemon._claim_native_session("session-native")
        job = {
            "id": "job-native",
            "op": "click",
            "params": {"session_id": "session-native"},
            "status": "done",
            "auto_stage": True,
            "stage": {"entered": {"ok": True, "target_hwnd": 50}},
            "event": agent_daemon.threading.Event(),
            "timings_ms": {},
        }
        with mock.patch.object(daemon, "_run_job_serialized"), \
                mock.patch.object(daemon, "thinking_stage") as thinking:
            daemon._run_job(job)
        thinking.assert_not_called()
        self.assertTrue(job["stage"]["thinking"]["skipped"])
        self.assertEqual(
            job["stage"]["thinking"]["reason"],
            "native_session_preserves_target_foreground",
        )


class ModalRoutingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, self.temp.name)
        self.daemon.configure_context({"enabled": False})
        self.addCleanup(self.daemon.close)
        self.target = {
            "hwnd": 50,
            "title": "Paint",
            "pid": 500,
            "class_name": "PaintMain",
            "rect": [0, 0, 1000, 800],
            "owner": 0,
            "popup_like": False,
        }
        self.modal = {
            "hwnd": 60,
            "title": "Edit Colors",
            "pid": 500,
            "class_name": "#32770",
            "rect": [200, 150, 650, 550],
            "owner": 50,
            "popup_like": True,
        }
        self.external = {
            "hwnd": 70,
            "title": "Unrelated overlay",
            "pid": 700,
            "class_name": "Overlay",
            "rect": [400, 300, 700, 600],
            "owner": 0,
            "popup_like": True,
        }

    def test_owned_foreground_dialog_is_classified_as_input_surface(self):
        descriptions = {50: self.target, 60: self.modal, 70: self.external}
        with mock.patch.object(agent_daemon.BASE.user32, "GetForegroundWindow", return_value=60), \
                mock.patch.object(
                    agent_daemon.BASE,
                    "describe_window",
                    side_effect=lambda hwnd: descriptions.get(int(hwnd), {}),
                ):
            result = self.daemon._foreground_classification(
                self.target,
                agent={"hwnd": 30, "title": "ChatGPT", "rect": [0, 0, 500, 800]},
            )
        self.assertEqual(result["role"], "target_modal")
        self.assertEqual(result["input_surface_hwnd"], 60)
        self.assertEqual(result["related_popup"], "owned_dialog")

    def test_owned_dialog_is_not_masked_as_an_occluder(self):
        descriptions = {50: self.target, 60: self.modal, 70: self.external}
        with mock.patch.object(
            agent_daemon.BASE,
            "visible_top_windows",
            return_value=[60, 70, 50],
        ), mock.patch.object(
            agent_daemon.BASE,
            "describe_window",
            side_effect=lambda hwnd: descriptions.get(int(hwnd), {}),
        ):
            occluders = self.daemon._target_occluders(
                self.target,
                [0, 0, 1000, 800],
            )
        self.assertEqual(occluders, [[400, 300, 700, 600]])

    def test_click_routes_to_foreground_owned_dialog_and_reports_surface(self):
        descriptions = {50: self.target, 60: self.modal, 70: self.external}
        self.daemon.find_window_info = mock.Mock(return_value=dict(self.target))
        self.daemon._ensure_visual_autopilot_target = mock.Mock()
        self.daemon._context_capture_enabled = mock.Mock(return_value=False)
        telemetry = {
            "pointer_on_target": True,
            "target_position": [500, 400],
            "end_position": [500, 400],
            "external_pointer_interference": False,
            "post_samples": [],
        }
        with mock.patch.object(agent_daemon.BASE.user32, "GetForegroundWindow", side_effect=[60, 60, 50]), \
                mock.patch.object(agent_daemon.BASE.user32, "GetWindow", return_value=0), \
                mock.patch.object(
                    agent_daemon.BASE,
                    "describe_window",
                    side_effect=lambda hwnd: dict(descriptions.get(int(hwnd), self.target)),
                ), \
                mock.patch.object(agent_daemon.BASE, "window_title", return_value="Edit Colors"), \
                mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(500, 400)), \
                mock.patch.object(agent_daemon.BASE, "mouse_button") as mouse, \
                mock.patch.object(agent_daemon, "instrumented_move_to", return_value=telemetry):
            response = self.daemon.action({
                "op": "click",
                "window_hwnd": 50,
                "x": 500,
                "y": 400,
                "wait": True,
                "wait_ms": 3000,
            }, _rpc_auto_stage=False)
        self.assertTrue(response["ok"])
        result = response["result"]
        routing = result["window_telemetry"]
        self.assertEqual(routing["input_routing"], "foreground_modal")
        self.assertEqual(routing["target_hwnd"], 50)
        self.assertEqual(routing["input_surface_hwnd"], 60)
        self.assertEqual(routing["foreground_relation"], "owned_dialog")
        self.assertTrue(result["action_record_id"].startswith("ar-"))
        self.assertEqual(self.daemon.action_history.history(10)["count"], 1)
        mouse.assert_called_once()

if __name__ == "__main__":
    unittest.main()
