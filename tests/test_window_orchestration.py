import tempfile
import unittest
from unittest import mock

from desktop_agent import daemon as agent_daemon


WORK = [0, 0, 2560, 1380]


def window(hwnd, title, rect, pid=100):
    return {
        "hwnd": hwnd,
        "title": title,
        "pid": pid,
        "rect": list(rect),
        "match_count": 1,
    }


class WindowOrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.runtime = tempfile.TemporaryDirectory()
        self.addCleanup(self.runtime.cleanup)
        self.daemon = agent_daemon.AgentDaemon(
            "127.0.0.1", 0, self.runtime.name
        )
        self.daemon.configure_context({"enabled": False})
        self.addCleanup(self.daemon.close)
        self.daemon._work_area_bounds = lambda: list(WORK)
        self.daemon.visible_window_infos = lambda: []
        self.agent = window(11, "ChatGPT", [0, 0, 1280, 1380], pid=10)
        self.target = window(
            22, "Browser", [780, 200, 1780, 1000], pid=20
        )

    def _find_window(self, title_contains=None, window_hwnd=None, **_kwargs):
        if window_hwnd == 11 or title_contains == "ChatGPT":
            return dict(self.agent)
        return dict(self.target)

    def test_prepare_window_defers_pair_when_human_uses_one_half(self):
        arranged = window(22, "Browser", [0, 0, 1280, 1380], pid=20)
        foreground = {
            "role": "external",
            "hwnd": 99,
            "rect": [1300, 0, 2500, 1380],
            "info": {"title": "Editor"},
        }
        with mock.patch.object(
            self.daemon, "find_window_info", side_effect=self._find_window
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value=foreground,
        ), mock.patch.object(
            self.daemon, "arrange_window", return_value={
                "ok": True,
                "layout": "left_half",
                "target": arranged,
            }
        ) as arrange:
            result = self.daemon.prepare_window({
                "window_hwnd": 22,
                "agent_hwnd": 11,
                "preferred_layout": "right_half",
            })
        self.assertFalse(result["ok"])
        self.assertTrue(result["deferred"])
        self.assertEqual(result["reason"], "paired_workspace_occupied")
        self.assertEqual(result["occupied_layouts"], ["right_half"])
        arrange.assert_not_called()

    def test_prepare_window_places_pair_to_cover_entire_workspace(self):
        arranged = window(22, "Browser", [1280, 0, 2560, 1380], pid=20)
        agent_after = window(11, "ChatGPT", [0, 0, 1280, 1380], pid=10)
        planned, fit = agent_daemon.compute_split_agent_rect(
            WORK, arranged["rect"]
        )
        with mock.patch.object(
            self.daemon, "find_window_info", side_effect=self._find_window
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value={
                "role": "target",
                "hwnd": 22,
                "rect": arranged["rect"],
            },
        ), mock.patch.object(
            self.daemon, "arrange_window", return_value={
                "ok": True,
                "layout": "right_half",
                "target": dict(arranged),
            }
        ), mock.patch.object(
            self.daemon,
            "_place_agent",
            return_value=(True, planned, fit),
        ) as place, mock.patch.object(
            self.daemon,
            "_reconcile_split_placement",
            return_value=(True, planned, fit, dict(arranged)),
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", return_value=dict(agent_after)
        ):
            result = self.daemon.prepare_window({
                "window_hwnd": 22,
                "agent_hwnd": 11,
                "preferred_layout": "right_half",
            })
        self.assertTrue(result["ok"])
        self.assertTrue(result["partition"]["ok"])
        self.assertTrue(result["partition"]["no_overlap"])
        self.assertEqual(result["partition"]["coverage_percent"], 100.0)
        self.assertEqual(result["partition"]["horizontal_gap_px"], 0)
        self.assertEqual(result["agent_after"]["rect"], [0, 0, 1280, 1380])
        place.assert_called_once()
        self.assertEqual(self.daemon.stage_config["target_hwnd"], 22)
        self.assertEqual(self.daemon.stage_config["agent_hwnd"], 11)

    def test_explicit_agent_title_replaces_stale_configured_hwnd(self):
        self.daemon.stage_config.update({
            "agent_hwnd": 394116,
            "agent_title_contains": "OldAgent",
        })
        with mock.patch.object(
            self.daemon,
            "find_window_info",
            return_value=dict(self.agent),
        ) as find:
            result = self.daemon._resolve_agent_window({
                "agent_title_contains": "DCAgentFixture",
            })
        self.assertEqual(result["hwnd"], 11)
        find.assert_called_once_with(
            title_contains="DCAgentFixture",
            window_hwnd=None,
            include_minimized=True,
        )

    def test_stale_configured_agent_does_not_block_target_only_operation(self):
        self.daemon.stage_config["agent_hwnd"] = 394116
        with mock.patch.object(
            self.daemon,
            "find_window_info",
            side_effect=agent_daemon.WindowNotFoundError(
                {"window_hwnd": 394116}, []
            ),
        ):
            result = self.daemon._resolve_agent_window({})
        self.assertIsNone(result)

    def test_minimized_window_restore_uses_noactivate_show(self):
        user32 = mock.MagicMock()
        user32.IsIconic.side_effect = [True, False]
        user32.ShowWindow.return_value = 1
        with mock.patch.object(agent_daemon.time, "sleep"):
            result = agent_daemon.restore_minimized_without_activation(
                user32, 22
            )
        self.assertTrue(result["restored"])
        user32.ShowWindow.assert_called_once_with(22, 4)

    def test_prepare_window_respects_existing_fullscreen(self):
        fullscreen = window(
            22, "Browser", [0, 0, 2560, 1380], pid=20
        )
        self.target = fullscreen
        with mock.patch.object(
            self.daemon, "find_window_info", side_effect=self._find_window
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value={"role": "target", "rect": fullscreen["rect"]},
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", return_value=dict(fullscreen)
        ), mock.patch.object(
            self.daemon, "arrange_window"
        ) as arrange:
            result = self.daemon.prepare_window({
                "window_hwnd": 22,
                "agent_hwnd": 11,
            })
        self.assertTrue(result["ok"])
        self.assertFalse(result["arranged"])
        self.assertEqual(result["mode"], "fullscreen")
        self.assertEqual(result["reason"], "fullscreen_respected")
        arrange.assert_not_called()

    def test_prepare_window_defers_when_external_window_uses_both_halves(self):
        with mock.patch.object(
            self.daemon, "find_window_info", side_effect=self._find_window
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value={
                "role": "external",
                "rect": [0, 0, 2560, 1380],
            },
        ), mock.patch.object(
            self.daemon, "arrange_window"
        ) as arrange:
            result = self.daemon.prepare_window({
                "window_hwnd": 22,
                "agent_hwnd": 11,
            })
        self.assertFalse(result["ok"])
        self.assertTrue(result["deferred"])
        self.assertEqual(result["reason"], "paired_workspace_occupied")
        self.assertEqual(
            result["occupied_layouts"], ["left_half", "right_half"]
        )
        arrange.assert_not_called()

    def test_prepare_window_defers_pair_when_a_window_above_target_uses_a_half(self):
        arranged = window(22, "Browser", [0, 0, 1280, 1380], pid=20)
        obstacle = window(
            77, "Reference notes", [1300, 0, 2500, 1380], pid=70
        )
        self.daemon.visible_window_infos = lambda: [
            dict(self.agent),
            obstacle,
            dict(self.target),
        ]
        with mock.patch.object(
            self.daemon, "find_window_info", side_effect=self._find_window
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value={"role": "agent", "hwnd": 11, "rect": self.agent["rect"]},
        ), mock.patch.object(
            self.daemon, "arrange_window", return_value={
                "ok": True,
                "layout": "left_half",
                "target": arranged,
            }
        ) as arrange:
            result = self.daemon.prepare_window({
                "window_hwnd": 22,
                "agent_hwnd": 11,
            })
        self.assertFalse(result["ok"])
        self.assertTrue(result["deferred"])
        self.assertEqual(result["reason"], "paired_workspace_occupied")
        self.assertEqual(result["occupied_layouts"], ["right_half"])
        self.assertTrue(result["occupancy"]["right_half"]["occupied"])
        self.assertEqual(
            result["occupancy"]["right_half"]["obstacles"][0]["hwnd"],
            77,
        )
        arrange.assert_not_called()

    def test_prepare_window_rejects_ambiguous_title_matcher(self):
        ambiguous = dict(self.target)
        ambiguous["match_count"] = 2
        with mock.patch.object(
            self.daemon, "find_window_info", return_value=ambiguous
        ):
            with self.assertRaises(agent_daemon.AgentRequestError) as caught:
                self.daemon.prepare_window({
                    "window_title_contains": "Browser",
                    "agent_hwnd": 11,
                })
        self.assertEqual(caught.exception.kind, "window_match_ambiguous")

    def test_window_status_can_reuse_bound_window_without_matcher(self):
        self.daemon.bound_window = {"hwnd": 22}
        with mock.patch.object(
            self.daemon, "find_window_info", side_effect=self._find_window
        ), mock.patch.object(
            self.daemon,
            "_resolve_agent_window",
            return_value=None,
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value={"role": "agent", "rect": WORK},
        ):
            result = self.daemon.window_status({})
        self.assertTrue(result["ok"])
        self.assertEqual(result["target"]["hwnd"], 22)
        self.assertEqual(result["layout"]["kind"], "invalid")

    def test_window_lookup_can_include_minimized_handle_for_restore(self):
        minimized = dict(self.target)
        minimized["rect"] = [-32000, -32000, -31840, -31800]
        with mock.patch.object(
            agent_daemon,
            "window_availability",
            return_value=(False, "window_minimized"),
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", return_value=minimized
        ):
            result = self.daemon.find_window_info(
                window_hwnd=22,
                include_minimized=True,
            )
        self.assertEqual(result["hwnd"], 22)

    def test_focus_window_yields_to_external_foreground_without_input(self):
        with mock.patch.object(
            self.daemon,
            "_resolve_window_for_policy",
            return_value=dict(self.target),
        ), mock.patch.object(
            self.daemon, "_resolve_agent_window", return_value=dict(self.agent)
        ), mock.patch.object(
            self.daemon, "_bind_stage_window"
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value={"role": "external", "hwnd": 99, "rect": WORK},
        ), mock.patch.object(
            agent_daemon, "instrumented_move_to"
        ) as move, mock.patch.object(
            agent_daemon.BASE, "mouse_button"
        ) as click:
            result = self.daemon.focus_window({"window_hwnd": 22})
        self.assertFalse(result["ok"])
        self.assertTrue(result["deferred"])
        self.assertEqual(result["reason"], "external_foreground_active")
        move.assert_not_called()
        click.assert_not_called()

    def test_focus_window_uses_visible_caption_point(self):
        target = dict(self.target)
        foreground = [
            {"role": "agent", "hwnd": 11, "rect": self.agent["rect"]},
            {"role": "agent", "hwnd": 11, "rect": self.agent["rect"]},
            {"role": "target", "hwnd": 22, "rect": target["rect"]},
        ]
        telemetry = {
            "pointer_on_target": True,
            "external_pointer_interference": False,
            "end_position": [988, 218],
        }
        with mock.patch.object(
            self.daemon,
            "_resolve_window_for_policy",
            return_value=target,
        ), mock.patch.object(
            self.daemon, "_resolve_agent_window", return_value=dict(self.agent)
        ), mock.patch.object(
            self.daemon, "_bind_stage_window"
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            side_effect=foreground,
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", return_value=dict(target)
        ), mock.patch.object(
            agent_daemon, "root_window_at", return_value=22
        ), mock.patch.object(
            agent_daemon, "instrumented_move_to", return_value=telemetry
        ) as move, mock.patch.object(
            agent_daemon.BASE, "mouse_button"
        ) as click, mock.patch.object(
            agent_daemon.time, "sleep"
        ):
            result = self.daemon.focus_window({"window_hwnd": 22})
        self.assertTrue(result["ok"])
        self.assertTrue(result["focused"])
        self.assertEqual(result["method"], "visible_caption_click")
        move.assert_called_once()
        click.assert_called_once_with("left", count=1, interval=0.08)

    def test_execution_stage_yields_before_window_changes_or_pointer_motion(self):
        config = {"agent_hwnd": 11, "target_hwnd": 22}
        self.daemon.stage_config.update(config)
        with mock.patch.object(
            self.daemon,
            "_stage_windows",
            return_value=(config, dict(self.agent), dict(self.target)),
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value={"role": "external", "hwnd": 99},
        ), mock.patch.object(
            agent_daemon.BASE.user32, "GetForegroundWindow", return_value=99
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", return_value=dict(self.target)
        ), mock.patch.object(
            self.daemon, "arrange_window"
        ) as arrange, mock.patch.object(
            self.daemon, "_place_agent"
        ) as place, mock.patch.object(
            agent_daemon, "force_foreground"
        ) as focus:
            result = self.daemon.execution_stage({})
        self.assertFalse(result["ok"])
        self.assertTrue(result["deferred"])
        self.assertEqual(result["deferred_reason"], "external_foreground_active")
        arrange.assert_not_called()
        place.assert_not_called()
        focus.assert_not_called()

    def test_deferred_execution_stage_prevents_batch_action(self):
        deferred = {
            "ok": False,
            "deferred": True,
            "deferred_reason": "external_foreground_active",
        }
        with mock.patch.object(
            self.daemon, "execution_stage", return_value=deferred
        ), mock.patch.object(
            self.daemon,
            "thinking_stage",
            return_value={"ok": False, "deferred": True},
        ) as thinking, mock.patch.object(
            self.daemon, "action"
        ) as action:
            response = self.daemon.handle({
                "method": "batch",
                "params": {
                    "steps": [{
                        "method": "action",
                        "params": {"op": "move", "x": 1, "y": 2},
                    }],
                },
            })
        self.assertFalse(response["ok"])
        self.assertEqual(response["error"]["kind"], "stage_not_ready")
        action.assert_not_called()
        thinking.assert_called_once_with({})

    def test_thinking_stage_yields_without_moving_pointer_or_focus(self):
        self.daemon.configure_stage({
            "agent_title_contains": "ChatGPT",
            "target_title_contains": "Browser",
        })
        with mock.patch.object(
            self.daemon,
            "find_window_info",
            side_effect=lambda **kwargs: (
                dict(self.agent)
                if kwargs.get("title_contains") == "ChatGPT"
                else dict(self.target)
            ),
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value={"role": "external", "hwnd": 99, "info": {"title": "Editor"}},
        ), mock.patch.object(
            agent_daemon.BASE.user32, "GetForegroundWindow", return_value=99
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", side_effect=lambda hwnd: dict(
                self.agent if int(hwnd) == 11 else self.target
            )
        ), mock.patch.object(
            agent_daemon.BASE, "cursor_position"
        ) as cursor, mock.patch.object(
            agent_daemon, "force_foreground"
        ) as focus:
            result = self.daemon.thinking_stage({})
        self.assertFalse(result["ok"])
        self.assertTrue(result["deferred"])
        self.assertEqual(result["display_mode"], "yielded_external_foreground")
        cursor.assert_not_called()
        focus.assert_not_called()

    def test_thinking_stage_rejects_gapped_split_without_moving_pointer(self):
        target = window(22, "Browser", [1210, 0, 2560, 1380], pid=20)
        agent_stale = window(
            11, "ChatGPT", [-122, 21, 1088, 1401], pid=10
        )
        config = {"agent_hwnd": 11, "target_hwnd": 22}
        self.daemon.stage_config.update(config)
        planned, fit = agent_daemon.compute_split_agent_rect(
            WORK, target["rect"]
        )
        with mock.patch.object(
            self.daemon,
            "find_window_info",
            side_effect=lambda **kwargs: (
                dict(self.agent)
                if kwargs.get("window_hwnd") == 11
                else dict(target)
            ),
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value={"role": "target", "hwnd": 22},
        ), mock.patch.object(
            agent_daemon.BASE.user32, "GetForegroundWindow", return_value=11
        ), mock.patch.object(
            agent_daemon.BASE, "cursor_position", return_value=(500, 500)
        ), mock.patch.object(
            agent_daemon.BASE,
            "describe_window",
            side_effect=[dict(target), dict(agent_stale), dict(target)],
        ), mock.patch.object(
            agent_daemon, "force_foreground"
        ), mock.patch.object(
            self.daemon,
            "_place_agent",
            return_value=(True, planned, fit),
        ), mock.patch.object(
            self.daemon,
            "_reconcile_split_placement",
            return_value=(True, planned, fit, dict(target)),
        ), mock.patch.object(
            self.daemon, "_move_pointer_smooth"
        ) as move, mock.patch.object(
            agent_daemon.time, "sleep"
        ):
            result = self.daemon.thinking_stage({})
        self.assertFalse(result["ok"])
        self.assertTrue(result["geometry_failed"])
        self.assertFalse(
            result["split_fit"]["observed_partition"]["covered"]
        )
        self.assertEqual(
            result["split_fit"]["observed_partition"]["horizontal_gap_px"],
            122,
        )
        move.assert_not_called()

    def test_thinking_stage_does_not_move_pointer_back_to_agent(self):
        target = window(22, "Browser", [1280, 0, 2560, 1380], pid=20)
        agent = window(11, "ChatGPT", [0, 0, 1280, 1380], pid=10)
        planned, fit = agent_daemon.compute_split_agent_rect(WORK, target["rect"])
        self.daemon.stage_config.update({
            "agent_hwnd": 11,
            "target_hwnd": 22,
            "preferred_layout": "right_half",
        })
        with mock.patch.object(
            self.daemon,
            "find_window_info",
            side_effect=lambda **kwargs: (
                dict(agent) if kwargs.get("window_hwnd") == 11 else dict(target)
            ),
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value={"role": "target", "hwnd": 22},
        ), mock.patch.object(
            agent_daemon.BASE.user32, "GetForegroundWindow", return_value=11
        ), mock.patch.object(
            agent_daemon.BASE, "cursor_position", return_value=(500, 500)
        ), mock.patch.object(
            agent_daemon.BASE,
            "describe_window",
            side_effect=[dict(target), dict(agent), dict(target)],
        ), mock.patch.object(
            agent_daemon, "force_foreground"
        ), mock.patch.object(
            self.daemon,
            "_place_agent",
            return_value=(True, planned, fit),
        ), mock.patch.object(
            self.daemon,
            "_reconcile_split_placement",
            return_value=(True, planned, fit, dict(target)),
        ), mock.patch.object(
            self.daemon, "_move_pointer_smooth"
        ) as move, mock.patch.object(
            agent_daemon.time, "sleep"
        ):
            result = self.daemon.thinking_stage({})
        self.assertTrue(result["ok"])
        move.assert_not_called()
        self.assertIsNone(result["cursor_move"])
        self.assertIsNone(result["cursor_resume"])
        self.assertEqual(result["cursor_after"], [500, 500])
        self.assertFalse(self.daemon.stage_cursor_at_agent)

    def test_execution_stage_respects_fullscreen_on_first_attempt(self):
        full = window(22, "Browser", [0, 0, 2560, 1380], pid=20)
        config = {
            "agent_hwnd": 11,
            "target_hwnd": 22,
            "preferred_layout": "right_half",
        }

        def describe(hwnd):
            return dict(self.agent if int(hwnd) == 11 else full)

        planned = [0, 630, 610, 1380]
        with mock.patch.object(
            self.daemon,
            "_stage_windows",
            return_value=(config, dict(self.agent), dict(full)),
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value={"role": "target", "hwnd": 22},
        ), mock.patch.object(
            agent_daemon.BASE.user32, "GetForegroundWindow", return_value=22
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", side_effect=describe
        ), mock.patch.object(
            self.daemon, "arrange_window"
        ) as arrange, mock.patch.object(
            self.daemon,
            "_place_agent",
            return_value=(True, planned, None),
        ), mock.patch.object(
            agent_daemon, "force_foreground"
        ), mock.patch.object(
            self.daemon,
            "_reconcile_split_placement",
            return_value=(True, planned, None, dict(full)),
        ), mock.patch.object(
            agent_daemon.BASE, "window_title", return_value="Browser"
        ), mock.patch.object(
            agent_daemon.time, "sleep"
        ):
            result = self.daemon.execution_stage({})
        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "fullscreen")
        self.assertEqual(result["layout_decision"], "fullscreen_respected")
        arrange.assert_not_called()

    def test_execution_stage_uses_fast_path_when_target_and_partition_are_already_valid(self):
        agent = window(11, "ChatGPT", [0, 0, 1280, 1380], pid=10)
        target = window(22, "Browser", [1280, 0, 2560, 1380], pid=20)

        def find(title_contains=None, window_hwnd=None, **_kwargs):
            return dict(agent) if window_hwnd == 11 or title_contains == "ChatGPT" else dict(target)

        self.daemon.configure_stage({"agent_hwnd": 11, "target_hwnd": 22})
        self.daemon._stage_target_attempted = True
        with mock.patch.object(self.daemon, "find_window_info", side_effect=find), \
                mock.patch.object(
                    self.daemon,
                    "_foreground_classification",
                    return_value={"role": "target", "hwnd": 22, "rect": list(target["rect"])},
                ), \
                mock.patch.object(
                    agent_daemon.BASE, "describe_window",
                    side_effect=lambda hwnd: dict(agent if int(hwnd) == 11 else target),
                ), \
                mock.patch.object(self.daemon, "_place_agent") as place, \
                mock.patch.object(agent_daemon, "force_foreground") as foreground:
            result = self.daemon.execution_stage({})
        self.assertTrue(result["ok"])
        self.assertTrue(result["fast_path"])
        self.assertEqual(result["layout_decision"], "already_valid_foreground_fast_path")
        place.assert_not_called()
        foreground.assert_not_called()

    def test_execution_stage_accepts_owned_modal_as_target_foreground(self):
        agent = window(11, "ChatGPT", [0, 0, 1280, 1380], pid=10)
        target = window(22, "Paint", [1280, 0, 2560, 1380], pid=20)
        modal = window(60, "Edit Colors", [1600, 300, 2100, 700], pid=20)
        modal.update({"owner": 22, "popup_like": True})

        def find(title_contains=None, window_hwnd=None, **_kwargs):
            return dict(agent) if window_hwnd == 11 or title_contains == "ChatGPT" else dict(target)

        self.daemon.configure_stage({"agent_hwnd": 11, "target_hwnd": 22})
        self.daemon._stage_target_attempted = True
        with mock.patch.object(self.daemon, "find_window_info", side_effect=find), \
                mock.patch.object(
                    self.daemon,
                    "_foreground_classification",
                    return_value={
                        "role": "target_modal",
                        "hwnd": 60,
                        "input_surface_hwnd": 60,
                        "related_popup": "owned_dialog",
                        "info": modal,
                    },
                ), \
                mock.patch.object(
                    agent_daemon.BASE, "describe_window",
                    side_effect=lambda hwnd: dict(agent if int(hwnd) == 11 else target),
                ), \
                mock.patch.object(self.daemon, "_place_agent") as place, \
                mock.patch.object(agent_daemon, "force_foreground") as foreground:
            result = self.daemon.execution_stage({})
        self.assertTrue(result["ok"])
        self.assertTrue(result["fast_path"])
        self.assertEqual(result["foreground_role"], "target_modal")
        self.assertEqual(result["input_surface_hwnd"], 60)
        place.assert_not_called()
        foreground.assert_not_called()

    def test_execution_stage_repairs_invalid_layout_after_external_move(self):
        state = {"rect": [780, 200, 1780, 1000]}
        config = {
            "agent_hwnd": 11,
            "target_hwnd": 22,
            "preferred_layout": "right_half",
        }
        planned = [1160, 0, 1780, 1380]

        def describe(hwnd):
            if int(hwnd) == 11:
                return dict(self.agent)
            return window(22, "Browser", state["rect"], pid=20)

        def arrange(_params):
            state["rect"] = [1280, 0, 2560, 1380]
            return {
                "ok": True,
                "layout": "right_half",
                "target": window(22, "Browser", state["rect"], pid=20),
            }

        self.daemon._stage_target_attempted = True
        with mock.patch.object(
            self.daemon,
            "_stage_windows",
            return_value=(config, dict(self.agent), dict(self.target)),
        ), mock.patch.object(
            self.daemon,
            "_foreground_classification",
            return_value={"role": "agent", "hwnd": 11},
        ), mock.patch.object(
            agent_daemon.BASE.user32, "GetForegroundWindow", return_value=22
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", side_effect=describe
        ), mock.patch.object(
            self.daemon, "arrange_window", side_effect=arrange
        ) as arrange_mock, mock.patch.object(
            self.daemon,
            "_place_agent",
            return_value=(True, planned, None),
        ), mock.patch.object(
            agent_daemon, "force_foreground"
        ), mock.patch.object(
            self.daemon,
            "_reconcile_split_placement",
            side_effect=lambda *_args, **_kwargs: (
                True,
                planned,
                None,
                describe(22),
            ),
        ), mock.patch.object(
            agent_daemon.BASE, "window_title", return_value="Browser"
        ), mock.patch.object(
            agent_daemon.time, "sleep"
        ):
            result = self.daemon.execution_stage({})
        self.assertTrue(result["ok"])
        self.assertEqual(result["layout_decision"], "window_layout_repaired")
        self.assertEqual(result["mode"], "split")
        arrange_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
