import unittest

from desktop_agent import window_policy


class WindowPolicyGeometryTests(unittest.TestCase):
    def setUp(self):
        self.work = [0, 0, 2560, 1380]

    def test_layout_state_distinguishes_fullscreen_halves_and_invalid(self):
        self.assertEqual(
            window_policy.window_layout_state(
                [0, 0, 2560, 1380], self.work
            )["kind"],
            "fullscreen",
        )
        self.assertEqual(
            window_policy.window_layout_state(
                [1280, 0, 2560, 1380], self.work
            )["kind"],
            "right_half",
        )
        self.assertEqual(
            window_policy.window_layout_state(
                [0, 0, 1280, 1380], self.work
            )["kind"],
            "left_half",
        )
        centered = window_policy.window_layout_state(
            [780, 200, 1780, 1000], self.work
        )
        self.assertEqual(centered["kind"], "invalid")
        self.assertTrue(centered["needs_repair"])

    def test_foreground_occupancy_causes_alternate_half_selection(self):
        right = window_policy.foreground_occupancy(
            [1300, 0, 2500, 1380], self.work, "right_half"
        )
        left = window_policy.foreground_occupancy(
            [1300, 0, 2500, 1380], self.work, "left_half"
        )
        self.assertTrue(right["occupied"])
        self.assertFalse(left["occupied"])
        chosen, reason = window_policy.choose_unoccupied_layout(
            "right_half",
            {"right_half": right, "left_half": left},
        )
        self.assertEqual(chosen, "left_half")
        self.assertEqual(reason, "preferred_occupied")

    def test_both_occupied_halves_produce_defer_decision(self):
        full = {"occupied": True}
        chosen, reason = window_policy.choose_unoccupied_layout(
            "right_half",
            {"right_half": full, "left_half": full},
        )
        self.assertIsNone(chosen)
        self.assertEqual(reason, "both_halves_occupied")

    def test_visible_caption_points_stay_inside_window_and_avoid_corners(self):
        points = window_policy.safe_caption_focus_points(
            [100, 100, 1380, 900]
        )
        self.assertGreaterEqual(len(points), 3)
        for x, y in points:
            self.assertGreater(x, 100)
            self.assertLess(x, 1380)
            self.assertGreaterEqual(y, 108)
            self.assertLess(y, 160)

    def test_two_windows_must_cover_work_area_without_overlap(self):
        agent = [0, 0, 1210, 1380]
        target = [1210, 0, 2560, 1380]
        metrics = window_policy.two_window_partition_metrics(
            agent, target, self.work
        )
        self.assertTrue(metrics["ok"])
        self.assertTrue(metrics["no_overlap"])
        self.assertTrue(metrics["covered"])
        self.assertEqual(metrics["coverage_percent"], 100.0)
        self.assertEqual(metrics["horizontal_gap_px"], 0)

    def test_non_overlap_alone_does_not_pass_when_screen_has_gaps(self):
        observed_agent = [-122, 21, 1088, 1401]
        target = [1210, 0, 2560, 1380]
        metrics = window_policy.two_window_partition_metrics(
            observed_agent, target, self.work
        )
        self.assertFalse(metrics["ok"])
        self.assertTrue(metrics["no_overlap"])
        self.assertFalse(metrics["covered"])
        self.assertEqual(metrics["horizontal_gap_px"], 122)
        self.assertGreater(metrics["uncovered_area_px"], 0)

    def test_overlap_fails_even_when_union_covers_work_area(self):
        metrics = window_policy.two_window_partition_metrics(
            [0, 0, 1300, 1380],
            [1210, 0, 2560, 1380],
            self.work,
        )
        self.assertFalse(metrics["ok"])
        self.assertFalse(metrics["no_overlap"])
        self.assertTrue(metrics["covered"])
        self.assertEqual(metrics["horizontal_overlap_px"], 90)

    def test_right_workspace_selector_uses_topmost_right_anchored_application(self):
        windows = [
            {"hwnd": 10, "title": "GPT", "rect": [0, 0, 1210, 1380]},
            {"hwnd": 30, "title": "Narrow Editor", "rect": [1560, 0, 2560, 1380]},
            {"hwnd": 20, "title": "Wide Browser", "rect": [1210, 0, 2560, 1380]},
        ]
        selected = window_policy.select_right_workspace_window(
            windows, self.work, agent_hwnd=10
        )
        self.assertEqual(selected["window"]["hwnd"], 30)
        self.assertEqual(selected["target_width_px"], 1000)
        self.assertEqual(selected["agent_width_px"], 1560)
        self.assertEqual(
            selected["agent_complement_rect"], [0, 0, 1560, 1380]
        )

    def test_right_workspace_selector_changes_agent_width_with_target(self):
        wide = [
            {"hwnd": 20, "title": "Wide Browser", "rect": [1210, 0, 2560, 1380]},
        ]
        narrow = [
            {"hwnd": 30, "title": "Narrow Editor", "rect": [1560, 0, 2560, 1380]},
        ]
        wide_selected = window_policy.select_right_workspace_window(
            wide, self.work, agent_hwnd=10
        )
        narrow_selected = window_policy.select_right_workspace_window(
            narrow, self.work, agent_hwnd=10
        )
        self.assertEqual(wide_selected["agent_width_px"], 1210)
        self.assertEqual(narrow_selected["agent_width_px"], 1560)

    def test_right_workspace_selector_rejects_fullscreen_and_left_windows(self):
        windows = [
            {"hwnd": 40, "title": "Fullscreen", "rect": [0, 0, 2560, 1380]},
            {"hwnd": 20, "title": "Left App", "rect": [0, 0, 1350, 1380]},
        ]
        self.assertIsNone(
            window_policy.select_right_workspace_window(
                windows, self.work, agent_hwnd=10
            )
        )

    def test_follow_mode_uses_small_overlay_for_foreground_fullscreen(self):
        windows = [
            {"hwnd": 40, "title": "Fullscreen", "rect": [0, 0, 2560, 1380]},
            {"hwnd": 20, "title": "Right App", "rect": [1280, 0, 2560, 1380]},
        ]
        selected = window_policy.select_follow_workspace_mode(
            windows,
            self.work,
            foreground_hwnd=40,
            agent_hwnd=10,
        )
        self.assertEqual(selected["mode"], "fullscreen")
        self.assertEqual(selected["window"]["hwnd"], 40)

    def test_follow_mode_ignores_desktop_shell_after_show_desktop(self):
        windows = [
            {
                "hwnd": 65918,
                "title": "Program Manager",
                "class_name": "Progman",
                "rect": [0, 0, 2560, 1440],
            },
            {
                "hwnd": 10,
                "title": "ChatGPT",
                "class_name": "Chrome_WidgetWin_1",
                "rect": [0, 630, 610, 1380],
            },
        ]
        selected = window_policy.select_follow_workspace_mode(
            windows,
            self.work,
            foreground_hwnd=65918,
            agent_hwnd=10,
        )
        self.assertIsNone(selected)

    def test_follow_mode_ignores_workerw_desktop_shell(self):
        windows = [
            {
                "hwnd": 88,
                "title": "Desktop",
                "class_name": "WorkerW",
                "rect": [0, 0, 2560, 1380],
            },
            {
                "hwnd": 10,
                "title": "ChatGPT",
                "class_name": "Chrome_WidgetWin_1",
                "rect": [0, 0, 1210, 1380],
            },
        ]
        self.assertIsNone(window_policy.select_follow_workspace_mode(
            windows,
            self.work,
            foreground_hwnd=88,
            agent_hwnd=10,
        ))

    def test_follow_mode_ignores_background_and_agent_fullscreen(self):
        windows = [
            {"hwnd": 40, "title": "Background Fullscreen", "rect": [0, 0, 2560, 1380]},
            {"hwnd": 10, "title": "Agent Fullscreen", "rect": [0, 0, 2560, 1380]},
            {"hwnd": 20, "title": "Right App", "rect": [1280, 0, 2560, 1380]},
        ]
        selected = window_policy.select_follow_workspace_mode(
            windows,
            self.work,
            foreground_hwnd=10,
            agent_hwnd=10,
        )
        self.assertEqual(selected["mode"], "split")
        self.assertEqual(selected["window"]["hwnd"], 20)

    def test_follow_mode_retains_fullscreen_target_when_agent_window_is_focused(self):
        windows = [
            {"hwnd": 10, "title": "Agent", "rect": [0, 630, 610, 1380]},
            {"hwnd": 40, "title": "Fullscreen", "rect": [0, 0, 2560, 1380]},
        ]
        selected = window_policy.select_follow_workspace_mode(
            windows,
            self.work,
            foreground_hwnd=10,
            agent_hwnd=10,
            keep_fullscreen=True,
            fullscreen_hwnd=40,
        )
        self.assertEqual(selected["mode"], "fullscreen")
        self.assertEqual(selected["reason"], "retained_fullscreen_target")

    def test_follow_mode_gives_agent_the_complement_of_a_left_half_window(self):
        windows = [
            {"hwnd": 10, "title": "Agent", "rect": [0, 630, 610, 1380]},
            {"hwnd": 30, "title": "Left App", "rect": [0, 0, 1280, 1380]},
        ]
        selected = window_policy.select_follow_workspace_mode(
            windows,
            self.work,
            foreground_hwnd=30,
            agent_hwnd=10,
        )
        self.assertEqual(selected["mode"], "split")
        self.assertEqual(selected["window"]["hwnd"], 30)
        self.assertEqual(selected["target_layout"], "left_half")
        self.assertEqual(selected["agent_layout"], "right_half")
        self.assertEqual(
            selected["agent_complement_rect"], [1280, 0, 2560, 1380]
        )

    def test_follow_mode_ignores_left_window_hidden_under_valid_agent_complement(self):
        windows = [
            {"hwnd": 20, "title": "Right App", "rect": [1210, 0, 2560, 1380]},
            {"hwnd": 10, "title": "Agent", "rect": [0, 0, 1210, 1380]},
            {"hwnd": 30, "title": "Settings", "rect": [-8, 0, 1288, 1388]},
        ]
        selected = window_policy.select_follow_workspace_mode(
            windows,
            self.work,
            foreground_hwnd=20,
            agent_hwnd=10,
        )
        self.assertEqual(selected["mode"], "split")
        self.assertEqual(selected["window"]["hwnd"], 20)
        self.assertEqual(
            selected["agent_complement_rect"], [0, 0, 1210, 1380]
        )

    def test_follow_mode_counts_left_window_above_the_agent_as_occupied(self):
        windows = [
            {"hwnd": 30, "title": "Settings", "rect": [0, 0, 1278, 1380]},
            {"hwnd": 20, "title": "Right App", "rect": [1210, 0, 2560, 1380]},
            {"hwnd": 10, "title": "Agent", "rect": [0, 0, 1210, 1380]},
        ]
        selected = window_policy.select_follow_workspace_mode(
            windows,
            self.work,
            foreground_hwnd=30,
            agent_hwnd=10,
        )
        self.assertEqual(selected["mode"], "yield")
        self.assertEqual(selected["reason"], "both_halves_occupied")

    def test_follow_mode_snaps_agent_covering_complement_above_hidden_left_window(self):
        windows = [
            {"hwnd": 20, "title": "Right App", "rect": [1210, 0, 2560, 1380]},
            {"hwnd": 10, "title": "Agent", "rect": [0, 0, 1280, 1380]},
            {"hwnd": 30, "title": "Settings", "rect": [0, 0, 1280, 1380]},
        ]
        selected = window_policy.select_follow_workspace_mode(
            windows,
            self.work,
            foreground_hwnd=20,
            agent_hwnd=10,
        )
        self.assertEqual(selected["mode"], "split")
        self.assertEqual(selected["window"]["hwnd"], 20)
        self.assertEqual(
            selected["agent_complement_rect"], [0, 0, 1210, 1380]
        )

    def test_small_agent_does_not_hide_left_window_from_follow_selection(self):
        windows = [
            {"hwnd": 20, "title": "Right App", "rect": [1210, 0, 2560, 1380]},
            {"hwnd": 10, "title": "Agent", "rect": [0, 630, 610, 1380]},
            {"hwnd": 30, "title": "Left App", "rect": [0, 0, 1280, 1380]},
        ]
        selected = window_policy.select_follow_workspace_mode(
            windows,
            self.work,
            foreground_hwnd=20,
            agent_hwnd=10,
        )
        self.assertEqual(selected["mode"], "yield")
        self.assertEqual(selected["reason"], "both_halves_occupied")

    def test_follow_mode_yields_when_two_external_windows_own_both_halves(self):
        windows = [
            {"hwnd": 30, "title": "Left App", "rect": [0, 0, 1280, 1380]},
            {"hwnd": 20, "title": "Right App", "rect": [1280, 0, 2560, 1380]},
        ]
        selected = window_policy.select_follow_workspace_mode(
            windows,
            self.work,
            foreground_hwnd=30,
            agent_hwnd=10,
        )
        self.assertEqual(selected["mode"], "yield")
        self.assertEqual(selected["reason"], "both_halves_occupied")
        self.assertEqual(selected["window"]["hwnd"], 30)
        self.assertEqual(
            {item["hwnd"] for item in selected["occupied_windows"]},
            {20, 30},
        )

    def test_follow_mode_replaces_a_fullscreen_target_snapped_to_left_half(self):
        windows = [
            {"hwnd": 10, "title": "Agent", "rect": [0, 630, 610, 1380]},
            {"hwnd": 40, "title": "Former Fullscreen", "rect": [0, 0, 1280, 1380]},
        ]
        selected = window_policy.select_follow_workspace_mode(
            windows,
            self.work,
            foreground_hwnd=40,
            agent_hwnd=10,
            keep_fullscreen=True,
            fullscreen_hwnd=40,
        )
        self.assertEqual(selected["mode"], "split")
        self.assertEqual(selected["window"]["hwnd"], 40)
        self.assertEqual(selected["target_layout"], "left_half")


if __name__ == "__main__":
    unittest.main()
