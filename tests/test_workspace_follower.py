import tempfile
import unittest
from unittest import mock

from desktop_agent import daemon as agent_daemon
from desktop_agent.workspace_follower import WorkspaceFollower


WORK = [0, 0, 2560, 1380]


class WorkspaceFollowerTests(unittest.TestCase):
    def setUp(self):
        self.runtime = tempfile.TemporaryDirectory()
        self.addCleanup(self.runtime.cleanup)
        self.daemon = agent_daemon.AgentDaemon(
            "127.0.0.1", 0, self.runtime.name
        )
        self.addCleanup(self.daemon.close)
        self.daemon._work_area_bounds = lambda: list(WORK)
        self.agent = {
            "hwnd": 11,
            "title": "ChatGPT",
            "rect": [-122, 21, 1088, 1401],
        }
        self.target = {
            "hwnd": 22,
            "title": "Browser",
            "rect": [1210, 0, 2560, 1380],
        }
        self.follower = WorkspaceFollower(
            self.daemon,
            {
                "enabled": True,
                "agent_hwnd": 11,
                "agent_title_contains": "ChatGPT",
                "interval": 0.1,
                "stable_polls": 2,
                "right_edge_tolerance": 40,
            },
        )

    def _run_change(self, target_rect, expected_agent_rect):
        self.target["rect"] = list(target_rect)
        placed = []

        def place_agent(
            agent_hwnd,
            target_hwnd,
            config,
            mode,
            target_rect=None,
            preserve_zorder=False,
        ):
            self.assertTrue(preserve_zorder)
            self.agent["rect"] = list(expected_agent_rect)
            placed.append((target_hwnd, list(target_rect or [])))
            return True, list(expected_agent_rect), {"adaptive": True}

        def describe(hwnd):
            return dict(self.agent if int(hwnd) == 11 else self.target)

        with mock.patch.object(
            self.follower,
            "_resolve_agent",
            side_effect=lambda: dict(self.agent),
        ), mock.patch.object(
            self.daemon,
            "visible_window_infos",
            side_effect=lambda: [dict(self.agent), dict(self.target)],
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", side_effect=describe
        ), mock.patch.object(
            self.daemon, "_place_agent", side_effect=place_agent
        ):
            self.follower._poll_locked()
            self.assertEqual(
                self.follower.last_result["status"],
                "candidate_stabilizing",
            )
            self.follower._poll_locked()
            self.assertEqual(
                self.follower.last_result["status"], "applied"
            )
            self.follower._poll_locked()
            self.assertEqual(self.follower.last_result["status"], "steady")
        return placed

    def test_follows_right_app_width_without_resizing_target(self):
        placed = self._run_change([1210, 0, 2560, 1380], [0, 0, 1210, 1380])
        self.assertEqual(placed, [(22, [1210, 0, 2560, 1380])])
        self.assertEqual(self.target["rect"], [1210, 0, 2560, 1380])
        self.assertEqual(self.agent["rect"], [0, 0, 1210, 1380])
        self.assertEqual(self.daemon.stage_config["target_hwnd"], 22)
        self.assertEqual(self.daemon.stage_config["agent_hwnd"], 11)
        self.assertTrue(self.daemon.stage_config["follow_right_half"])

    def test_switches_target_and_expands_agent_for_narrower_right_app(self):
        self._run_change([1210, 0, 2560, 1380], [0, 0, 1210, 1380])
        self.target = {
            "hwnd": 33,
            "title": "Narrow Editor",
            "rect": [1560, 0, 2560, 1380],
        }
        placed = self._run_change(
            [1560, 0, 2560, 1380], [0, 0, 1560, 1380]
        )
        self.assertEqual(placed, [(33, [1560, 0, 2560, 1380])])
        self.assertEqual(self.target["rect"], [1560, 0, 2560, 1380])
        self.assertEqual(self.agent["rect"], [0, 0, 1560, 1380])
        self.assertEqual(self.daemon.stage_config["target_hwnd"], 33)
        self.assertEqual(
            self.follower.last_result["partition"]["coverage_ratio"], 1.0
        )

    def test_fullscreen_uses_small_topmost_agent_then_restores_split(self):
        fullscreen = {
            "hwnd": 44,
            "title": "Fullscreen Video",
            "rect": [0, 0, 2560, 1380],
        }
        windows = [dict(self.agent), fullscreen]
        state = {"foreground": 44, "agent_rect": list(self.agent["rect"])}

        def foreground_hwnd():
            return state["foreground"]

        def describe(hwnd):
            if int(hwnd) == 11:
                return {
                    "hwnd": 11,
                    "title": "ChatGPT",
                    "rect": list(state["agent_rect"]),
                }
            return dict(next(
                item for item in windows if int(item["hwnd"]) == int(hwnd)
            ))

        placement_calls = []

        def place_agent(
            agent_hwnd,
            insert_after_hwnd,
            config,
            mode,
            target_rect=None,
            preserve_zorder=False,
        ):
            placement_calls.append((mode, preserve_zorder, insert_after_hwnd))
            if mode == "fullscreen":
                state["agent_rect"] = [0, 630, 610, 1380]
                return True, [0, 630, 610, 1380], None
            state["agent_rect"] = [0, 0, 1280, 1380]
            return True, [0, 0, 1280, 1380], {"adaptive": True}

        with mock.patch.object(
            self.follower,
            "_resolve_agent",
            return_value=dict(self.agent),
        ), mock.patch.object(
            self.daemon,
            "visible_window_infos",
            side_effect=lambda: list(windows),
        ), mock.patch.object(
            self.daemon, "foreground_hwnd", side_effect=foreground_hwnd
        ), mock.patch.object(
            self.daemon,
            "_agent_rect",
            return_value=(0, 630, 610, 750),
        ), mock.patch.object(
            self.daemon, "describe_window", side_effect=describe
        ), mock.patch.object(
            self.daemon, "_place_agent", side_effect=place_agent
        ), mock.patch("desktop_agent.workspace_follower.time.sleep"):
            self.follower._poll_locked()
            self.follower._poll_locked()
            self.assertEqual(
                self.follower.last_result["status"], "applied"
            )
            self.assertEqual(
                self.follower.last_result["mode"], "fullscreen_small"
            )
            self.assertEqual(
                self.follower.last_result["agent_rect_after"],
                [0, 630, 610, 1380],
            )
            self.assertTrue(
                self.follower.last_result["foreground_preserved"]
            )
            self.assertEqual(self.daemon.stage_mode, "fullscreen")
            self.follower._poll_locked()
            self.assertEqual(
                self.follower.last_result["status"], "steady"
            )
            self.assertTrue(
                self.follower.last_result["foreground_preserved"]
            )
            state["foreground"] = 11
            self.follower._poll_locked()
            self.assertEqual(
                self.follower.last_result["foreground_hwnd"], 11
            )
            self.assertFalse(
                self.follower.last_result["foreground_preserved"]
            )

            windows[:] = [
                {
                    "hwnd": 11,
                    "title": "ChatGPT",
                    "rect": [0, 630, 610, 1380],
                },
                {
                    "hwnd": 22,
                    "title": "Right App",
                    "rect": [1280, 0, 2560, 1380],
                },
            ]
            state["foreground"] = 22
            self.follower._poll_locked()
            self.follower._poll_locked()
            self.assertEqual(
                self.follower.last_result["status"], "applied"
            )
            self.assertEqual(self.follower.last_result["mode"], "split")
            self.assertEqual(
                self.follower.last_result["agent_rect_after"],
                [0, 0, 1280, 1380],
            )
            self.assertEqual(self.daemon.stage_mode, "split")
        self.assertEqual(
            placement_calls[0], ("fullscreen", False, -1)
        )
        self.assertEqual(
            placement_calls[-1], ("split", False, 22)
        )

    def test_fullscreen_target_snapped_left_moves_agent_to_right_complement(self):
        self.follower.current_mode = "fullscreen"
        self.follower.current_target = 44
        self.agent["rect"] = [0, 630, 610, 1380]
        self.target = {
            "hwnd": 44,
            "title": "Former Fullscreen",
            "rect": [0, 0, 1280, 1380],
        }
        placement_calls = []

        def place_agent(
            agent_hwnd,
            target_hwnd,
            config,
            mode,
            target_rect=None,
            preserve_zorder=False,
        ):
            placement_calls.append(
                (mode, preserve_zorder, target_hwnd, list(target_rect or []))
            )
            self.agent["rect"] = [1280, 0, 2560, 1380]
            return True, list(self.agent["rect"]), {"adaptive": True}

        def describe(hwnd):
            return dict(self.agent if int(hwnd) == 11 else self.target)

        with mock.patch.object(
            self.follower,
            "_resolve_agent",
            return_value=dict(self.agent),
        ), mock.patch.object(
            self.daemon,
            "visible_window_infos",
            side_effect=lambda: [dict(self.agent), dict(self.target)],
        ), mock.patch.object(
            self.daemon, "foreground_hwnd", return_value=44
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", side_effect=describe
        ), mock.patch.object(
            self.daemon, "_place_agent", side_effect=place_agent
        ), mock.patch("desktop_agent.workspace_follower.time.sleep"):
            self.follower._poll_locked()
            self.follower._poll_locked()

        self.assertEqual(
            self.follower.last_result["status"], "applied"
        )
        self.assertEqual(self.follower.last_result["mode"], "split")
        self.assertEqual(
            self.follower.last_result["target_layout"]["kind"],
            "left_half",
        )
        self.assertEqual(self.agent["rect"], [1280, 0, 2560, 1380])
        self.assertEqual(
            placement_calls,
            [("split", False, 44, [0, 0, 1280, 1380])],
        )
        self.assertEqual(self.follower.current_mode, "split")
        self.assertEqual(self.follower.current_target, 44)
        self.assertEqual(
            self.daemon.stage_config["preferred_layout"], "left_half"
        )

    def test_yields_and_releases_topmost_when_external_windows_occupy_both_halves(self):
        self.follower.current_mode = "fullscreen"
        self.follower.current_target = 22
        self.agent["rect"] = [0, 630, 610, 1380]
        left_window = {
            "hwnd": 33,
            "title": "Left Editor",
            "rect": [0, 0, 1280, 1380],
        }

        def describe(hwnd):
            if int(hwnd) == 11:
                return dict(self.agent)
            if int(hwnd) == 22:
                return dict(self.target)
            return dict(left_window)

        with mock.patch.object(
            self.follower,
            "_resolve_agent",
            side_effect=lambda: dict(self.agent),
        ), mock.patch.object(
            self.daemon,
            "visible_window_infos",
            side_effect=lambda: [
                dict(self.agent), dict(self.target), dict(left_window)
            ],
        ), mock.patch.object(
            self.daemon, "foreground_hwnd", return_value=33
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", side_effect=describe
        ), mock.patch.object(
            self.daemon, "_release_window_topmost", return_value=True
        ) as release_topmost, mock.patch.object(
            self.daemon, "_minimize_session_blocker_window", return_value=True
        ) as minimize_agent, mock.patch(
            "desktop_agent.workspace_follower.time.sleep"
        ):
            self.follower._poll_locked()
            self.assertEqual(
                self.follower.last_result["status"],
                "candidate_stabilizing",
            )
            self.follower._poll_locked()
            self.assertEqual(
                self.follower.last_result["status"], "yielded"
            )
            self.agent["rect"] = [10, 630, 610, 1380]
            self.follower._poll_locked()

        self.assertEqual(self.follower.last_result["mode"], "yield")
        self.assertEqual(
            self.follower.last_result["agent_rect_after"],
            [10, 630, 610, 1380],
        )
        self.assertEqual(
            self.follower.last_result["reason"], "both_halves_occupied"
        )
        self.assertTrue(self.follower.last_result["topmost_released"])
        self.assertNotIn(
            "agent_minimized_by_follower", self.follower.last_result
        )
        release_topmost.assert_called_once_with(11)
        minimize_agent.assert_not_called()
        self.assertEqual(self.follower.current_mode, "yield")
        self.assertIsNone(self.follower.current_target)
        self.assertFalse(self.daemon.stage_config["follow_right_half"])

    def test_yield_never_minimizes_agent_in_both_halves_occupied_mode(self):
        self.agent["rect"] = [0, 630, 610, 1380]
        left_window = {
            "hwnd": 33,
            "title": "Left Editor",
            "rect": [0, 0, 1280, 1380],
        }
        with mock.patch.object(
            self.follower,
            "_resolve_agent",
            return_value=dict(self.agent),
        ), mock.patch.object(
            self.daemon,
            "visible_window_infos",
            side_effect=lambda: [
                dict(self.agent), dict(self.target), dict(left_window)
            ],
        ), mock.patch.object(
            self.daemon, "foreground_hwnd", return_value=11
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", return_value=dict(self.agent)
        ), mock.patch.object(
            self.daemon, "_release_window_topmost", return_value=True
        ), mock.patch.object(
            self.daemon, "_minimize_session_blocker_window", return_value=True
        ) as minimize_agent, mock.patch(
            "desktop_agent.workspace_follower.time.sleep"
        ):
            self.follower._poll_locked()
            self.follower._poll_locked()
        self.assertEqual(self.follower.last_result["mode"], "yield")
        minimize_agent.assert_not_called()

    def test_split_recovers_after_yield_without_manipulating_agent(self):
        self.agent["rect"] = [0, 630, 610, 1380]
        left_window = {
            "hwnd": 33,
            "title": "Left Editor",
            "rect": [0, 0, 1280, 1380],
        }
        windows = [dict(self.agent), dict(self.target), dict(left_window)]
        state = {"foreground": 22}
        placed = []

        def place_agent(*args, **kwargs):
            placed.append(args[0])
            self.agent["rect"] = [0, 0, 1210, 1380]
            return True, [0, 0, 1210, 1380], {"adaptive": True}

        def describe(hwnd):
            if int(hwnd) == 11:
                return dict(self.agent)
            return dict(self.target)

        with mock.patch.object(
            self.follower,
            "_resolve_agent",
            return_value=dict(self.agent),
        ), mock.patch.object(
            self.daemon, "visible_window_infos", side_effect=lambda: list(windows)
        ), mock.patch.object(
            self.daemon, "foreground_hwnd", side_effect=lambda: state["foreground"]
        ), mock.patch.object(
            self.daemon, "describe_window", side_effect=describe
        ), mock.patch.object(
            self.daemon, "_release_window_topmost", return_value=True
        ), mock.patch.object(
            self.daemon, "_minimize_session_blocker_window", return_value=True
        ) as minimize_agent, mock.patch.object(
            self.daemon, "_place_agent", side_effect=place_agent
        ), mock.patch("desktop_agent.workspace_follower.time.sleep"):
            self.follower._poll_locked()
            self.follower._poll_locked()
            self.assertEqual(self.follower.current_mode, "yield")
            windows.pop()
            self.follower._poll_locked()
            self.assertEqual(
                self.follower.last_result["status"], "candidate_stabilizing"
            )
            self.follower._poll_locked()

        self.assertEqual(self.follower.last_result["status"], "applied")
        self.assertEqual(self.follower.current_mode, "split")
        minimize_agent.assert_not_called()
        self.assertEqual(placed, [11])

    def test_agent_left_complement_above_hidden_window_stays_steady(self):
        self.agent["rect"] = [0, 0, 1210, 1380]
        hidden_left = {
            "hwnd": 33,
            "title": "Settings",
            "rect": [0, 0, 1278, 1380],
        }
        windows = [dict(self.target), dict(self.agent), hidden_left]
        with mock.patch.object(
            self.follower,
            "_resolve_agent",
            side_effect=lambda: dict(self.agent),
        ), mock.patch.object(
            self.daemon, "visible_window_infos", side_effect=lambda: list(windows)
        ), mock.patch.object(
            self.daemon, "foreground_hwnd", return_value=22
        ), mock.patch.object(
            self.daemon, "describe_window", side_effect=lambda hwnd: (
                dict(self.agent) if int(hwnd) == 11 else dict(self.target)
            )
        ), mock.patch.object(
            self.daemon, "_place_agent"
        ) as place_agent, mock.patch.object(
            self.daemon, "_minimize_session_blocker_window"
        ) as minimize_agent:
            self.follower._poll_locked()
            self.assertEqual(
                self.follower.last_result["status"], "candidate_stabilizing"
            )
            self.follower._poll_locked()
            self.follower._poll_locked()
        self.assertEqual(self.follower.current_mode, "split")
        self.assertEqual(self.follower.current_target, 22)
        self.assertEqual(self.follower.last_result["status"], "steady")
        place_agent.assert_not_called()
        minimize_agent.assert_not_called()

    def test_overwide_agent_snaps_to_complement_above_hidden_left_window(self):
        self.agent["rect"] = [0, 0, 1280, 1380]
        hidden_left = {
            "hwnd": 33,
            "title": "Settings",
            "rect": [0, 0, 1280, 1380],
        }
        windows = [dict(self.target), dict(self.agent), hidden_left]

        def place_agent(*args, **kwargs):
            self.agent["rect"] = [0, 0, 1210, 1380]
            return True, list(self.agent["rect"]), {"adaptive": True}

        with mock.patch.object(
            self.follower,
            "_resolve_agent",
            side_effect=lambda: dict(self.agent),
        ), mock.patch.object(
            self.daemon,
            "visible_window_infos",
            side_effect=lambda: [
                dict(self.target), dict(self.agent), dict(hidden_left)
            ],
        ), mock.patch.object(
            self.daemon, "foreground_hwnd", return_value=22
        ), mock.patch.object(
            self.daemon, "describe_window", side_effect=lambda hwnd: (
                dict(self.agent) if int(hwnd) == 11 else dict(self.target)
            )
        ), mock.patch.object(
            self.daemon, "_place_agent", side_effect=place_agent
        ) as place, mock.patch(
            "desktop_agent.workspace_follower.time.sleep"
        ):
            self.follower._poll_locked()
            self.follower._poll_locked()

        self.assertEqual(self.follower.last_result["status"], "applied")
        self.assertEqual(self.agent["rect"], [0, 0, 1210, 1380])
        self.assertEqual(self.follower.current_target, 22)
        place.assert_called_once()

    def test_fullscreen_target_closing_releases_topmost_as_a_yield(self):
        self.follower.current_mode = "fullscreen"
        self.follower.current_target = 44
        self.agent["rect"] = [0, 630, 610, 1380]
        with mock.patch.object(
            self.follower,
            "_resolve_agent",
            return_value=dict(self.agent),
        ), mock.patch.object(
            self.daemon, "visible_window_infos", return_value=[]
        ), mock.patch.object(
            self.daemon, "foreground_hwnd", return_value=99
        ), mock.patch.object(
            self.daemon,
            "_release_window_topmost",
            return_value=True,
        ) as release_topmost, mock.patch.object(
            self.daemon,
            "describe_window",
            return_value=dict(self.agent),
        ), mock.patch(
            "desktop_agent.workspace_follower.time.sleep"
        ):
            self.follower._poll_locked()
            self.follower._poll_locked()
        self.assertEqual(self.follower.last_result["status"], "yielded")
        self.assertEqual(
            self.follower.last_result["reason"], "no_followable_window"
        )
        release_topmost.assert_called_once_with(11)


class WorkspaceFollowerConfigurationTests(unittest.TestCase):
    def test_configuration_is_persisted_and_restored(self):
        class StubFollower:
            instances = []

            def __init__(self, daemon, config):
                self.daemon = daemon
                self.config = dict(config)
                self.started = False
                self.stopped = False
                StubFollower.instances.append(self)

            def start(self):
                self.started = True

            def stop(self):
                self.stopped = True

            def status(self):
                return {
                    "enabled": True,
                    "running": self.started and not self.stopped,
                    "config": dict(self.config),
                    "revision": 0,
                }

        with tempfile.TemporaryDirectory() as runtime:
            with mock.patch.object(
                agent_daemon, "WorkspaceFollower", StubFollower
            ):
                daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, runtime)
                response = daemon.configure_workspace_follower({
                    "agent_title_contains": "ChatGPT",
                    "interval": 0.2,
                    "stable_polls": 3,
                })
                self.assertTrue(response["ok"])
                self.assertTrue(daemon.stage_config["follow_right_half"])
                self.assertEqual(
                    daemon.workspace_follower_config["stable_polls"], 3
                )
                daemon.close()

                restarted = agent_daemon.AgentDaemon(
                    "127.0.0.1", 0, runtime
                )
                self.assertIsNotNone(restarted.workspace_follower)
                self.assertTrue(restarted.workspace_follower.started)
                restarted.close()


class StageFollowSyncTests(unittest.TestCase):
    def setUp(self):
        self.runtime = tempfile.TemporaryDirectory()
        self.addCleanup(self.runtime.cleanup)
        self.daemon = agent_daemon.AgentDaemon(
            "127.0.0.1", 0, self.runtime.name
        )
        self.addCleanup(self.daemon.close)
        self.daemon._work_area_bounds = lambda: list(WORK)
        self.daemon.stage_config.update({
            "agent_hwnd": 11,
            "target_hwnd": 22,
            "preferred_layout": "right_half",
            "follow_right_half": True,
        })
        self.agent = {
            "hwnd": 11,
            "title": "ChatGPT",
            "rect": [0, 630, 610, 1380],
        }
        self.right = {
            "hwnd": 22,
            "title": "Right App",
            "rect": [1280, 0, 2560, 1380],
        }
        self.left = {
            "hwnd": 33,
            "title": "Left App",
            "rect": [0, 0, 1280, 1380],
        }

    def test_stage_sync_follows_left_half_target_with_right_layout(self):
        with mock.patch.object(
            self.daemon, "workspace_follower_status",
            return_value={
                "running": True,
                "current_mode": "split",
                "current_target_hwnd": 22,
            },
        ), mock.patch.object(
            self.daemon,
            "visible_window_infos",
            return_value=[dict(self.left)],
        ), mock.patch.object(
            self.daemon, "foreground_hwnd", return_value=33
        ):
            result = self.daemon._sync_followed_right_target(
                agent=dict(self.agent)
            )
        self.assertEqual(result["mode"], "split")
        self.assertEqual(result["target_hwnd"], 33)
        self.assertEqual(
            self.daemon.stage_config["preferred_layout"], "left_half"
        )
        self.assertEqual(
            result["selection"]["agent_complement_rect"],
            [1280, 0, 2560, 1380],
        )

    def test_stage_sync_reports_yield_when_both_halves_are_owned(self):
        with mock.patch.object(
            self.daemon, "workspace_follower_status",
            return_value={
                "running": True,
                "current_mode": "fullscreen",
                "current_target_hwnd": 22,
            },
        ), mock.patch.object(
            self.daemon,
            "visible_window_infos",
            return_value=[dict(self.right), dict(self.left)],
        ), mock.patch.object(
            self.daemon, "foreground_hwnd", return_value=33
        ):
            result = self.daemon._sync_followed_right_target(
                agent=dict(self.agent)
            )
        self.assertFalse(result["changed"])
        self.assertEqual(result["reason"], "both_halves_occupied")
        self.assertEqual(result["selection"]["mode"], "yield")


if __name__ == "__main__":
    unittest.main()
