import unittest

import numpy as np

from desktop_agent.visual_world import VisualSceneTracker, analyze_frame


def solid(width, height, rgb):
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[:, :] = np.asarray(rgb, dtype=np.uint8)
    return frame


def with_rectangle(frame, left, top, width, height, rgb):
    updated = frame.copy()
    updated[top:top + height, left:left + width] = np.asarray(rgb, dtype=np.uint8)
    return updated


class FrameAnalysisTests(unittest.TestCase):
    def test_solid_colour_reports_hand_derived_raw_measurements(self):
        result = analyze_frame(solid(160, 100, (255, 0, 0)), analysis_width=160)

        self.assertEqual(result["width"], 160)
        self.assertEqual(result["height"], 100)
        self.assertEqual(result["metrics"]["mean_rgb"], [255, 0, 0])
        self.assertAlmostEqual(result["metrics"]["brightness"], 76.245, places=2)
        self.assertEqual(result["metrics"]["edge_density"], 0.0)
        self.assertEqual(result["motion"]["changed_ratio"], 0.0)
        self.assertEqual(result["changes"], [])

    def test_high_contrast_boundary_is_measured_as_edges(self):
        frame = solid(160, 100, (0, 0, 0))
        frame[:, 80:] = 255

        result = analyze_frame(frame, analysis_width=160)

        self.assertGreater(result["metrics"]["edge_density"], 0.005)

    def test_changed_rectangle_reports_its_source_space_box(self):
        before = solid(160, 100, (0, 0, 0))
        after = with_rectangle(before, 40, 30, 20, 20, (255, 255, 255))

        result = analyze_frame(after, previous=before, analysis_width=160)

        self.assertAlmostEqual(result["motion"]["changed_ratio"], 0.025, places=4)
        self.assertEqual(len(result["changes"]), 1)
        x, y, width, height = result["changes"][0]["bbox"]
        self.assertLessEqual(x, 40)
        self.assertLessEqual(y, 30)
        self.assertGreaterEqual(x + width, 60)
        self.assertGreaterEqual(y + height, 50)


class SceneTrackerTests(unittest.TestCase):
    def test_identical_frames_become_stable_after_requested_duration(self):
        tracker = VisualSceneTracker(stable_ms=250.0)
        frame = solid(160, 100, (20, 20, 20))

        first = tracker.update(frame, captured_ms=1000.0, offset=(300, 200))
        second = tracker.update(frame, captured_ms=1300.0, offset=(300, 200))

        self.assertEqual(first["rev"], 1)
        self.assertFalse(first["stable"])
        self.assertEqual(second["rev"], 2)
        self.assertTrue(second["stable"])
        self.assertGreaterEqual(second["stable_for_ms"], 250.0)

    def test_tiny_changing_clock_does_not_keep_whole_scene_unstable(self):
        tracker = VisualSceneTracker(stable_ms=250.0)
        base = solid(200, 120, (0, 0, 0))
        frames = []
        for index in range(4):
            frames.append(with_rectangle(base, 10 + index * 8, 8, 5, 5, (255, 255, 255)))

        scenes = [tracker.update(frame, captured_ms=index * 300.0) for index, frame in enumerate(frames)]

        self.assertTrue(scenes[-1]["stable"])
        self.assertGreaterEqual(scenes[-1]["stable_for_ms"], 250.0)

    def test_large_change_resets_whole_scene_stability(self):
        tracker = VisualSceneTracker(stable_ms=250.0)
        dark = solid(160, 100, (0, 0, 0))
        bright = solid(160, 100, (255, 255, 255))

        tracker.update(dark, captured_ms=0.0)
        ready = tracker.update(dark, captured_ms=300.0)
        changed = tracker.update(bright, captured_ms=500.0)

        self.assertTrue(ready["stable"])
        self.assertFalse(changed["stable"])
        self.assertEqual(changed["stable_for_ms"], 0.0)

    def test_slightly_moved_region_keeps_identity_but_far_jump_does_not(self):
        tracker = VisualSceneTracker(stable_ms=250.0)
        base = solid(180, 120, (0, 0, 0))
        original = with_rectangle(base, 30, 30, 30, 24, (255, 255, 255))
        nudged = with_rectangle(base, 34, 30, 30, 24, (255, 255, 255))
        far = with_rectangle(base, 130, 80, 30, 24, (255, 255, 255))

        first = tracker.update(original, captured_ms=0.0)
        second = tracker.update(nudged, captured_ms=200.0)
        third = tracker.update(far, captured_ms=400.0)

        first_ids = [region["id"] for region in first["regions"]]
        second_ids = [region["id"] for region in second["regions"]]
        third_ids = [region["id"] for region in third["regions"]]
        self.assertTrue(first_ids)
        self.assertTrue(set(first_ids) & set(second_ids))
        self.assertTrue(third_ids)
        self.assertFalse(set(third_ids) & set(second_ids))


if __name__ == "__main__":
    unittest.main()
