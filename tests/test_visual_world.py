import time
import unittest

import numpy as np

from desktop_agent.visual_world import (
    VisualSceneTracker,
    VisualWorld,
    analyze_frame,
    evaluate_condition,
    validate_condition,
)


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

    def test_thin_single_pixel_stroke_survives_high_resolution_downsampling(self):
        before = solid(1280, 800, (255, 255, 255))
        after = before.copy()
        after[400, 500:530] = 0

        result = analyze_frame(after, previous=before, analysis_width=480)

        self.assertTrue(result["changes"])
        self.assertGreater(result["motion"]["changed_ratio"], 0.0)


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

    def test_thin_local_change_advances_change_revision_without_breaking_scene_stability(self):
        tracker = VisualSceneTracker(stable_ms=250.0, analysis_width=480)
        before = solid(1280, 800, (255, 255, 255))
        after = before.copy()
        after[400, 500:530] = 0

        first = tracker.update(before, captured_ms=0.0)
        second = tracker.update(after, captured_ms=300.0)

        self.assertTrue(second["stable"])
        self.assertEqual(first["last_change_rev"], 1)
        self.assertEqual(second["last_change_rev"], 2)
        self.assertTrue(any(region["last_changed_rev"] == 2 for region in second["regions"]))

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


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def epoch_ms(self):
        return self.now * 1000.0


class FakeCapture:
    def __init__(self, frames):
        self.frames = list(frames)
        self.index = 0

    def __call__(self):
        item = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        frame, meta = item if isinstance(item, tuple) else (item, {})
        return frame.copy(), dict(meta)


class VisualWorldMemoryTests(unittest.TestCase):
    def make_world(self, frames, events=None, **config):
        clock = FakeClock()
        published = events if events is not None else []
        world = VisualWorld(
            FakeCapture(frames),
            publish=published.append,
            now_ms=clock.epoch_ms,
            monotonic=clock.monotonic,
        )
        limits = {
            "interval_s": 0.2,
            "analysis_width": 160,
            "stable_ms": 200.0,
            "history": 8,
            "max_regions": 12,
            "max_watchers": 4,
        }
        limits.update(config)
        world.configure(limits)
        return world, clock, published

    def test_brief_diff_and_bounded_memory_record_the_real_baseline(self):
        black = solid(180, 120, (0, 0, 0))
        changed = with_rectangle(black, 50, 40, 30, 20, (255, 255, 255))
        world, clock, _ = self.make_world([black, black, changed], history=2)

        world.sample_once()
        world.sample_once()
        before = world.brief()
        clock.now += 0.3
        world.sample_once()
        difference = world.diff(since_rev=before["scene_rev"], include_images=False)

        self.assertEqual(before["scene_rev"], 2)
        self.assertEqual(difference["baseline_rev"], 2)
        self.assertTrue(difference["changes"])
        self.assertEqual(world.status()["history_scenes"], 2)

    def test_expired_baseline_is_reported_instead_of_returning_fake_history(self):
        frame = solid(160, 100, (10, 10, 10))
        world, _, _ = self.make_world([frame], history=2)
        world.sample_once()
        world.sample_once()
        world.sample_once()

        result = world.diff(since_rev=1, include_images=False)

        self.assertTrue(result["baseline_expired"])
        self.assertEqual(result["baseline_rev"], 2)

    def test_diff_reports_incomparable_dimensions_after_capture_resize(self):
        narrow = solid(30, 20, (0, 0, 0))
        wide = solid(60, 20, (0, 0, 0))
        world, clock, _ = self.make_world([narrow, wide], history=4, analysis_width=64)
        world.sample_once()
        clock.now += 0.3
        world.sample_once()

        result = world.diff(since_rev=1, include_images=False)

        self.assertTrue(result["dimensions_changed"])
        self.assertFalse(result["comparable"])
        self.assertEqual(result["changes"], [])
        self.assertIsNone(result["motion"]["changed_ratio"])

    def test_inspect_returns_a_memory_only_crop_with_coordinates_and_raw_metrics(self):
        frame = with_rectangle(solid(200, 120, (0, 0, 0)), 40, 30, 60, 30, (255, 0, 0))
        world, _, _ = self.make_world([(frame, {"offset": [300, 200]})])
        scene = world.sample_once()
        region_id = scene["regions"][0]["id"]

        result = world.inspect(region_id=region_id, max_width=200, quality=80, include_image=True)

        self.assertEqual(result["region_id"], region_id)
        self.assertGreaterEqual(result["bbox"][0], 328)
        self.assertLessEqual(result["bbox"][0], 342)
        self.assertGreaterEqual(result["bbox"][1], 222)
        self.assertLessEqual(result["bbox"][1], 232)
        self.assertTrue(result["image"].startswith("data:image/jpeg;base64,"))
        self.assertFalse(result["file_written"])
        self.assertTrue(result["metrics"]["mean_rgb"])

    def test_inspect_validates_image_exports_before_encoding(self):
        world, _, _ = self.make_world([solid(180, 120, (0, 0, 0))])
        world.sample_once()
        invalid = (
            {"quality": 0},
            {"quality": 101},
            {"max_width": -1},
            {"max_width": 8193},
        )
        for options in invalid:
            with self.subTest(options=options):
                with self.assertRaises(ValueError):
                    world.inspect(bbox=[1, 1, 10, 10], **options)

    def test_timeline_keyframe_and_contact_sheet_preserve_change_order(self):
        dark = solid(180, 120, (0, 0, 0))
        changed = with_rectangle(dark, 30, 30, 40, 30, (255, 255, 255))
        changed_again = with_rectangle(dark, 70, 30, 40, 30, (255, 255, 255))
        world, clock, _ = self.make_world([dark, dark, changed, changed, changed_again], history=16)
        for _ in range(5):
            world.sample_once()
            clock.now += 0.3

        timeline = world.timeline(since_rev=1, limit=20)
        keyframe = world.keyframe(rev=3, max_width=180, quality=70)
        sheet = world.contact_sheet(since_rev=1, max_frames=4, columns=2, cell_width=120)

        self.assertGreaterEqual(len(timeline["frames"]), 2)
        self.assertTrue(any(frame["changes"] for frame in timeline["frames"]))
        self.assertEqual(keyframe["baseline_rev"], 3)
        self.assertTrue(keyframe["image"].startswith("data:image/jpeg;base64,"))
        self.assertGreaterEqual(len(sheet["frames"]), 2)
        self.assertTrue(sheet["image"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(
            [frame["rev"] for frame in sheet["frames"]],
            sorted(frame["rev"] for frame in sheet["frames"]),
        )
        sheet_revs = [frame["rev"] for frame in sheet["frames"]]
        self.assertTrue(any(frame["change_count"] > 0 for frame in sheet["frames"]))
        self.assertTrue(any(frame["change_count"] == 0 for frame in sheet["frames"]))

    def test_focus_ranks_ai_annotations_changes_and_motion_without_semantics(self):
        dark = solid(180, 120, (0, 0, 0))
        changed = with_rectangle(dark, 30, 30, 40, 30, (255, 255, 255))
        world, clock, _ = self.make_world([changed, changed])
        scene = world.sample_once()
        region_id = scene["regions"][0]["id"]
        world.annotate(region_id=region_id, label="AI important region")
        clock.now += 0.3
        world.sample_once()

        focus = world.focus(max_regions=5)

        self.assertTrue(focus["focus_regions"])
        first = focus["focus_regions"][0]
        self.assertEqual(first["id"], region_id)
        self.assertIn("ai_annotation", first["reasons"])
        self.assertIn("priority_score", first)
        self.assertEqual(focus["window_ms"], 5000.0)
        self.assertGreaterEqual(first["samples"], 2)
        self.assertIn("confidence", first)
        self.assertIn("change_rate_hz", first)
        self.assertGreaterEqual(first["change_count_recent"], 1)

    def test_annotation_becomes_stale_once_when_its_own_pixels_materially_change(self):
        dark = solid(180, 120, (0, 0, 0))
        red = with_rectangle(dark, 30, 30, 30, 24, (255, 0, 0))
        blue = with_rectangle(dark, 30, 30, 30, 24, (0, 0, 255))
        events = []
        world, _, _ = self.make_world([red, red, blue, blue], events=events)
        world.sample_once()

        annotation = world.annotate(bbox=[30, 30, 30, 24], label="AI-owned label", note="temporary")
        annotated_scene = world.sample_once()
        stale_scene = world.sample_once()
        world.sample_once()

        self.assertEqual(annotation["region_id"], "A1")
        self.assertEqual(annotated_scene["regions"][0]["annotation"]["label"], "AI-owned label")
        self.assertTrue(stale_scene["regions"][0]["annotation"]["stale"])
        stale_events = [event for event in events if event.get("type") == "visual_annotation_stale"]
        self.assertEqual(len(stale_events), 1)
        self.assertEqual(stale_events[0]["region_id"], "A1")

    def test_candidate_annotation_is_visible_immediately_before_another_frame(self):
        frame = with_rectangle(solid(180, 120, (0, 0, 0)), 30, 30, 30, 24, (255, 0, 0))
        world, _, _ = self.make_world([frame])
        scene = world.sample_once()
        region_id = scene["regions"][0]["id"]

        world.annotate(region_id=region_id, label="AI candidate label")
        immediate = world.brief()
        evaluated = evaluate_condition(
            {"annotation": {"region_id": region_id, "label_contains": "candidate", "stale": False}},
            immediate,
        )

        region = next(item for item in immediate["regions"] if item["id"] == region_id)
        self.assertEqual(region["annotation"]["label"], "AI candidate label")
        self.assertTrue(evaluated["satisfied"])

    def test_adding_a_candidate_annotation_does_not_duplicate_existing_manual_regions(self):
        frame = with_rectangle(solid(180, 120, (0, 0, 0)), 30, 30, 30, 24, (255, 0, 0))
        world, _, _ = self.make_world([frame])
        scene = world.sample_once()
        candidate_id = scene["regions"][0]["id"]
        world.annotate(bbox=[10, 10, 12, 12], label="manual")

        world.annotate(region_id=candidate_id, label="candidate")
        immediate = world.brief()

        manual = [region for region in immediate["regions"] if region["id"] == "A1"]
        self.assertEqual(len(manual), 1)

    def test_manual_annotation_keeps_physical_offset_across_samples(self):
        frame = with_rectangle(solid(180, 120, (0, 0, 0)), 30, 30, 30, 24, (255, 0, 0))
        world, clock, _ = self.make_world([(frame, {"offset": [300, 200]})])
        world.sample_once()
        created = world.annotate(bbox=[30, 30, 30, 24], label="offset region")
        clock.now += 0.3
        refreshed = world.sample_once()

        region = next(item for item in refreshed["regions"] if item["id"] == created["region_id"])
        self.assertEqual(region["bbox"][:2], [330, 230])

    def test_manual_region_can_be_reannotated_by_region_id_after_becoming_stale(self):
        dark = solid(180, 120, (0, 0, 0))
        red = with_rectangle(dark, 30, 30, 30, 24, (255, 0, 0))
        blue = with_rectangle(dark, 30, 30, 30, 24, (0, 0, 255))
        world, _, _ = self.make_world([red, blue])
        world.sample_once()
        created = world.annotate(bbox=[30, 30, 30, 24], label="old manual label")
        world.sample_once()

        updated = world.annotate(
            region_id=created["region_id"],
            label="new manual label",
            note="reannotated by AI",
        )
        immediate = world.brief()

        self.assertEqual(updated["region_id"], created["region_id"])
        self.assertFalse(updated["stale"])
        self.assertEqual(len(world.annotations), 1)
        region = next(item for item in immediate["regions"] if item["id"] == created["region_id"])
        self.assertEqual(region["annotation"]["label"], "new manual label")
        self.assertEqual(region["annotation"]["note"], "reannotated by AI")

    def test_unannotating_manual_box_removes_synthetic_region_immediately(self):
        world, _, _ = self.make_world([solid(180, 120, (0, 0, 0))])
        world.sample_once()
        annotation = world.annotate(bbox=[20, 20, 30, 20], label="temporary")
        before = world.brief()

        removed = world.unannotate(annotation["region_id"])
        after = world.brief()
        missing = evaluate_condition(
            {"region_exists": {"region_id": annotation["region_id"]}}, after
        )

        self.assertTrue(any(region["id"] == annotation["region_id"] for region in before["regions"]))
        self.assertTrue(removed["removed"])
        self.assertFalse(any(region["id"] == annotation["region_id"] for region in after["regions"]))
        self.assertFalse(missing["satisfied"])

    def test_candidate_annotation_is_not_transferred_to_different_far_region(self):
        dark = solid(180, 120, (0, 0, 0))
        red = with_rectangle(dark, 24, 24, 30, 24, (255, 0, 0))
        blue = with_rectangle(dark, 126, 72, 30, 24, (0, 0, 255))
        world, clock, _ = self.make_world([red, blue])
        first = world.sample_once()
        old_id = first["regions"][0]["id"]
        world.annotate(region_id=old_id, label="old red")
        clock.now += 0.3

        second = world.sample_once()

        old_annotations = [item for item in second["annotations"] if item["region_id"] == old_id]
        self.assertEqual(len(old_annotations), 1)
        self.assertTrue(old_annotations[0]["stale"])
        self.assertFalse(any(region.get("annotation") for region in second["regions"]))

    def test_annotation_count_is_hard_bounded(self):
        frame = solid(180, 120, (0, 0, 0))
        world, _, _ = self.make_world([frame])
        world.sample_once()
        for index in range(64):
            world.annotate(bbox=[index % 100, index % 60, 2, 2], label="item-%d" % index)
        with self.assertRaises(ValueError):
            world.annotate(bbox=[10, 10, 2, 2], label="over limit")


def condition_scene():
    return {
        "rev": 12,
        "stable": True,
        "stable_for_ms": 900.0,
        "last_change_rev": 11,
        "metrics": {"brightness": 60.0, "edge_density": 0.1, "mean_rgb": [30, 40, 50]},
        "motion": {"score": 0.02},
        "regions": [
            {
                "id": "V7",
                "signals": {
                    "brightness": 190.0,
                    "edge_density": 0.4,
                    "mean_rgb": [210, 30, 20],
                    "motion": 0.03,
                },
                "last_changed_rev": 11,
                "stable_for_ms": 450.0,
                "annotation": {"label": "red warning", "stale": False},
            }
        ],
    }


class ConditionTests(unittest.TestCase):
    def test_each_primitive_reports_its_own_neutral_evidence(self):
        scene = condition_scene()
        cases = [
            ({"stable": {"for_ms": 800}}, True),
            ({"changed": {"since_rev": 10}}, True),
            ({"motion": {"gt": 0.01, "region_id": "V7"}}, True),
            ({"brightness": {"min": 180, "region_id": "V7"}}, True),
            ({"edge_density": {"gte": 0.3, "region_id": "V7"}}, True),
            ({"color": {"rgb": [205, 20, 25], "max_distance": 20, "region_id": "V7"}}, True),
            ({"region_exists": {"region_id": "V7", "annotated": True}}, True),
            ({"annotation": {"region_id": "V7", "label_contains": "warning", "stale": False}}, True),
            ({"scene_rev": {"gte": 12}}, True),
            ({"brightness": {"min": 220, "region_id": "V7"}}, False),
        ]
        for expression, expected in cases:
            with self.subTest(expression=expression):
                result = evaluate_condition(expression, scene)
                self.assertEqual(result["satisfied"], expected)
                self.assertTrue(result["evidence"])

    def test_boolean_composition_and_negation_are_deterministic(self):
        scene = condition_scene()
        expression = {
            "all": [
                {"scene_rev": {"gte": 12}},
                {"any": [
                    {"brightness": {"min": 250, "region_id": "V7"}},
                    {"not": {"annotation": {"region_id": "V7", "stale": True}}},
                ]},
            ]
        }

        self.assertTrue(evaluate_condition(expression, scene)["satisfied"])

    def test_annotation_condition_can_observe_a_stale_missing_region(self):
        scene = condition_scene()
        scene["regions"] = []
        scene["annotations"] = [
            {"region_id": "V8", "label": "old AI label", "stale": True}
        ]
        result = evaluate_condition(
            {"annotation": {"region_id": "V8", "stale": True, "label_contains": "old"}},
            scene,
        )
        self.assertTrue(result["satisfied"])

    def test_invalid_or_unbounded_conditions_are_rejected_before_storage(self):
        invalid = [
            {"made_up": {}},
            {"stable": {"for_ms": -1}},
            {"all": []},
            {"not": [{"scene_rev": {"gte": 1}}]},
            {"scene_rev": {"gte": True}},
            {"motion": {"gt": float("inf")}},
            {"changed": {"since_rev": 1, "min_changed_ratio": 0.2}},
        ]
        for expression in invalid:
            with self.subTest(expression=expression):
                with self.assertRaises(ValueError):
                    validate_condition(expression)

        nested = {"scene_rev": {"gte": 1}}
        for _ in range(10):
            nested = {"not": nested}
        with self.assertRaises(ValueError):
            validate_condition(nested)


class VisualConditionWatchTests(unittest.TestCase):
    def make_world(self, frames, events):
        clock = FakeClock()
        world = VisualWorld(
            FakeCapture(frames),
            publish=events.append,
            now_ms=clock.epoch_ms,
            monotonic=clock.monotonic,
        )
        world.configure({
            "interval_s": 0.2,
            "analysis_width": 160,
            "stable_ms": 200.0,
            "history": 8,
            "max_regions": 12,
            "max_watchers": 4,
        })
        return world, clock

    def test_one_shot_watch_fires_only_on_false_to_true_transition(self):
        frame = solid(160, 100, (0, 0, 0))
        events = []
        world, clock = self.make_world([frame], events)
        world.sample_once()
        watch = world.watch_when(
            {"stable": {"for_ms": 200}}, once=True, timeout_s=5.0, name="stable scene"
        )

        clock.now += 0.1
        world.sample_once()
        clock.now += 0.3
        world.sample_once()
        clock.now += 0.3
        world.sample_once()

        satisfied = [event for event in events if event.get("type") == "visual_condition"]
        self.assertEqual(len(satisfied), 1)
        self.assertEqual(satisfied[0]["watch_id"], watch["watch_id"])
        self.assertEqual(satisfied[0]["state"], "satisfied")

    def test_stopped_or_timed_out_watch_never_publishes_a_later_match(self):
        dark = solid(160, 100, (0, 0, 0))
        events = []
        world, clock = self.make_world([dark], events)
        world.sample_once()
        stopped = world.watch_when(
            {"brightness": {"min": 250, "region_id": "A9"}}, timeout_s=2.0
        )
        world.watch_stop(stopped["watch_id"])
        timed = world.watch_when({"scene_rev": {"gte": 99}}, timeout_s=0.5)
        clock.now += 0.6
        world.sample_once()

        terminal = [
            event for event in events
            if event.get("watch_id") in (stopped["watch_id"], timed["watch_id"])
        ]
        self.assertEqual(len(terminal), 1)
        self.assertEqual(terminal[0]["watch_id"], timed["watch_id"])
        self.assertEqual(terminal[0]["state"], "timeout")

    def test_watch_limit_is_enforced_before_an_expression_is_stored(self):
        frame = solid(160, 100, (0, 0, 0))
        world, _ = self.make_world([frame], [])
        world.sample_once()
        for index in range(4):
            world.watch_when({"scene_rev": {"gte": 100 + index}}, timeout_s=10.0)
        with self.assertRaises(ValueError):
            world.watch_when({"scene_rev": {"gte": 999}}, timeout_s=10.0)

    def test_fire_if_satisfied_false_waits_for_a_real_false_to_true_transition(self):
        bright = solid(160, 100, (255, 255, 255))
        dark = solid(160, 100, (0, 0, 0))
        events = []
        world, clock = self.make_world([bright, bright, dark, bright], events)
        world.sample_once()
        watch = world.watch_when(
            {"brightness": {"min": 200}},
            once=True,
            timeout_s=5.0,
            fire_if_satisfied=False,
        )

        clock.now += 0.2
        world.sample_once()
        self.assertFalse([event for event in events if event.get("watch_id") == watch["watch_id"]])
        clock.now += 0.2
        world.sample_once()
        self.assertFalse([event for event in events if event.get("watch_id") == watch["watch_id"]])
        clock.now += 0.2
        world.sample_once()

        satisfied = [event for event in events if event.get("watch_id") == watch["watch_id"]]
        self.assertEqual(len(satisfied), 1)
        self.assertEqual(satisfied[0]["state"], "satisfied")

    def test_non_one_shot_watch_rearms_after_each_false_to_true_transition(self):
        dark = solid(160, 100, (0, 0, 0))
        bright = solid(160, 100, (255, 255, 255))
        events = []
        world, clock = self.make_world([dark, bright, dark, bright], events)
        world.sample_once()
        watch = world.watch_when(
            {"brightness": {"min": 200}}, once=False, timeout_s=5.0
        )
        for _ in range(3):
            clock.now += 0.2
            world.sample_once()

        satisfied = [
            event for event in events
            if event.get("watch_id") == watch["watch_id"] and event.get("state") == "satisfied"
        ]
        self.assertEqual(len(satisfied), 2)
        self.assertEqual(world.watch_status(watch["watch_id"])["status"], "active")


class VisualWorldLifecycleTests(unittest.TestCase):
    @staticmethod
    def wait_until(predicate, timeout=1.5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def test_clear_without_restart_stops_background_sampling(self):
        frame = solid(160, 100, (0, 0, 0))
        world = VisualWorld(FakeCapture([frame]))
        world.configure({"interval_s": 0.05, "analysis_width": 160, "stable_ms": 0})
        world.start()
        self.assertTrue(self.wait_until(lambda: world.status()["successful_samples"] >= 1))

        cleared = world.clear(restart=False)
        samples = world.status()["successful_samples"]
        time.sleep(0.16)

        self.assertFalse(cleared["running"])
        self.assertEqual(world.status()["successful_samples"], samples)

    def test_temporary_capture_failure_backs_off_and_recovers(self):
        frame = solid(160, 100, (0, 0, 0))
        events = []
        attempts = []

        def capture():
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("temporary capture failure")
            return frame.copy(), {}

        world = VisualWorld(capture, publish=events.append)
        world.configure({"interval_s": 0.05, "analysis_width": 160, "stable_ms": 0})
        world.start()
        try:
            self.assertTrue(self.wait_until(lambda: world.status()["successful_samples"] >= 1))
        finally:
            world.stop()

        unavailable = [event for event in events if event.get("type") == "visual_world_unavailable"]
        self.assertEqual(len(unavailable), 1)
        self.assertEqual(world.status()["failure_count"], 0)

    def test_watch_timeout_still_fires_while_capture_is_unavailable(self):
        events = []

        def capture():
            raise RuntimeError("capture unavailable")

        world = VisualWorld(capture, publish=events.append)
        world.configure({"interval_s": 0.05, "analysis_width": 160, "stable_ms": 0})
        watch = world.watch_when({"scene_rev": {"gte": 1}}, timeout_s=0.08)
        world.start()
        try:
            self.assertTrue(self.wait_until(
                lambda: any(
                    event.get("watch_id") == watch["watch_id"] and event.get("state") == "timeout"
                    for event in events
                ),
                timeout=1.2,
            ))
        finally:
            world.stop()

    def test_background_thread_yields_while_interactive_work_needs_the_daemon(self):
        attempts = []
        allowed = [False]

        def capture():
            attempts.append(time.monotonic())
            return solid(160, 100, (0, 0, 0)), {}

        world = VisualWorld(capture, should_yield=lambda: not allowed[0])
        world.configure({"interval_s": 0.05, "analysis_width": 160, "stable_ms": 0})
        world.start()
        try:
            time.sleep(0.16)
            while_yielding = len(attempts)
            allowed[0] = True
            self.assertTrue(self.wait_until(lambda: len(attempts) >= while_yielding + 1))
        finally:
            world.stop()

        self.assertEqual(while_yielding, 0)
        self.assertGreaterEqual(world.status()["yield_count"], 1)

    def test_idle_backoff_is_bounded_and_watchers_keep_the_base_interval(self):
        world = VisualWorld(FakeCapture([solid(160, 100, (0, 0, 0))]))
        world.configure({"interval_s": 0.10, "idle_interval_s": 0.80})

        self.assertAlmostEqual(world._next_run_delay(0.10, 0.80, 0, 0, False, False), 0.10)
        self.assertAlmostEqual(world._next_run_delay(0.10, 0.80, 0, 1, False, False), 0.20)
        self.assertAlmostEqual(world._next_run_delay(0.10, 0.80, 0, 9, False, False), 0.80)
        self.assertAlmostEqual(world._next_run_delay(0.10, 0.80, 0, 9, True, False), 0.10)
        self.assertAlmostEqual(world._next_run_delay(0.10, 0.80, 0, 9, False, True), 0.10)

    def test_action_burst_temporarily_overrides_idle_backoff(self):
        clock = FakeClock()
        world = VisualWorld(
            FakeCapture([solid(160, 100, (0, 0, 0))]),
            now_ms=clock.epoch_ms,
            monotonic=clock.monotonic,
        )
        world.configure({
            "interval_s": 0.20,
            "idle_interval_s": 0.80,
            "burst_interval_s": 0.10,
            "burst_duration_ms": 1000,
        })
        self.assertFalse(world.status()["burst_active"])
        status = world.trigger_burst()
        self.assertTrue(status["burst_active"])
        self.assertGreater(status["burst_remaining_ms"], 900.0)
        self.assertEqual(world.status()["config"]["burst_interval_s"], 0.10)
        clock.now += 1.1
        self.assertFalse(world.status()["burst_active"])


if __name__ == "__main__":
    unittest.main()
