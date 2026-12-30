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
            return_value=dict(self.agent),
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


if __name__ == "__main__":
    unittest.main()
