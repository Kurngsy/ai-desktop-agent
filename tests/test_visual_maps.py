import tempfile
import unittest
from pathlib import Path

from desktop_agent.visual_maps import VisualMapStore
from desktop_agent.visual_world import VisualWorld
from tests.test_visual_world import FakeClock, FakeCapture, solid, with_rectangle


class VisualMapStoreTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = Path(self.tempdir.name) / "visual_maps.json"
        self.store = VisualMapStore(self.path)
        self.clock = FakeClock()

    def tearDown(self):
        self.tempdir.cleanup()

    def make_world(self, frames):
        world = VisualWorld(
            FakeCapture(frames),
            now_ms=self.clock.ms if hasattr(self.clock, "ms") else self.clock.epoch_ms,
            monotonic=self.clock.monotonic,
        )
        world.configure({"interval_s": 0.2, "analysis_width": 180, "stable_ms": 100})
        return world

    def test_map_persists_text_geometry_and_signature_then_restores_same_region(self):
        frame = with_rectangle(solid(180, 120, (0, 0, 0)), 30, 30, 40, 30, (255, 0, 0))
        world = self.make_world([frame])
        scene = world.sample_once()
        region_id = scene["regions"][0]["id"]
        world.annotate(region_id=region_id, label="AI red target", note="saved in map")

        saved = self.store.save("demo-map", world, description="AI-authored map")
        restored_store = VisualMapStore(self.path)
        restored_world = self.make_world([frame])
        restored_world.sample_once()
        loaded = restored_store.load("demo-map", restored_world)
        brief = restored_world.brief()

        self.assertEqual(saved["anchor_count"], 1)
        self.assertEqual(loaded["restored"], 1)
        self.assertEqual(loaded["stale"], 0)
        annotations = [region["annotation"] for region in brief["regions"] if region.get("annotation")]
        self.assertEqual(annotations[0]["label"], "AI red target")
        self.assertFalse(annotations[0]["stale"])
        stored_text = self.path.read_text(encoding="utf-8")
        self.assertIn("AI red target", stored_text)
        self.assertNotIn("data:image", stored_text)

    def test_loaded_map_marks_changed_appearance_stale_instead_of_trusting_it(self):
        red = with_rectangle(solid(180, 120, (0, 0, 0)), 30, 30, 40, 30, (255, 0, 0))
        blue = with_rectangle(solid(180, 120, (0, 0, 0)), 30, 30, 40, 30, (0, 0, 255))
        world = self.make_world([red])
        scene = world.sample_once()
        world.annotate(region_id=scene["regions"][0]["id"], label="red target")
        self.store.save("red-map", world)
        changed_world = self.make_world([blue])
        changed_world.sample_once()

        loaded = self.store.load("red-map", changed_world)

        self.assertGreaterEqual(loaded["stale"], 1)
        self.assertTrue(loaded["anchors"][0]["stale"])

    def test_loading_the_same_map_twice_does_not_duplicate_anchors(self):
        frame = with_rectangle(solid(180, 120, (0, 0, 0)), 30, 30, 40, 30, (255, 0, 0))
        world = self.make_world([frame])
        scene = world.sample_once()
        world.annotate(region_id=scene["regions"][0]["id"], label="persistent target")
        self.store.save("stable-map", world)

        restored_world = self.make_world([frame])
        restored_world.sample_once()
        first = self.store.load("stable-map", restored_world)
        second = self.store.load("stable-map", restored_world)
        annotations = [
            region for region in restored_world.brief()["regions"]
            if region.get("annotation")
        ]

        self.assertEqual(first["restored"], 1)
        self.assertEqual(second["restored"], 0)
        self.assertEqual(second["already_present"], 1)
        self.assertEqual(second["manual_anchors"], 0)
        self.assertEqual(second["candidate_anchors"], 0)
        self.assertEqual(second["anchors"][0]["kind"], "existing")
        self.assertEqual(len(annotations), 1)

    def test_map_store_list_get_delete_and_validation_are_bounded(self):
        frame = with_rectangle(solid(180, 120, (0, 0, 0)), 30, 30, 40, 30, (255, 0, 0))
        world = self.make_world([frame])
        scene = world.sample_once()
        world.annotate(region_id=scene["regions"][0]["id"], label="label")
        self.store.save("m1", world)

        listed = self.store.list()
        fetched = self.store.get("m1")
        deleted = self.store.delete("m1")

        self.assertEqual(listed["count"], 1)
        self.assertEqual(fetched["anchors"][0]["label"], "label")
        self.assertTrue(deleted["deleted"])
        self.assertEqual(VisualMapStore(self.path).list()["count"], 0)


if __name__ == "__main__":
    unittest.main()
