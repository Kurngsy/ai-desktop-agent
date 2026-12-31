import ctypes
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

import agent
from desktop_agent import daemon as agent_daemon
from desktop_agent.vendor import desktop_control as desktop_base
from desktop_agent.vendor import stream_workers


class FingerprintOptimizationTests(unittest.TestCase):
    def test_constant_fingerprints_only_correlate_when_values_match(self):
        same = agent_daemon.fingerprint_stats([10, 10, 10, 10], [10, 10, 10, 10])
        different = agent_daemon.fingerprint_stats([10, 10, 10, 10], [200, 200, 200, 200])
        self.assertEqual(same["correlation"], 1.0)
        self.assertEqual(different["correlation"], 0.0)

    def test_precomputed_comparator_matches_standard_correlation(self):
        reference = np.array([1, 4, 2, 9, 5, 7, 3, 8], dtype=np.float64)
        current = np.array([2, 3, 4, 8, 5, 6, 4, 7], dtype=np.float64)
        expected = float(np.corrcoef(reference, current)[0, 1])
        comparator = agent_daemon.FingerprintComparator(reference)
        result = comparator.compare(current)
        self.assertAlmostEqual(result["correlation"], expected, places=5)
        self.assertGreaterEqual(result["similarity"], 0.0)

    def test_array_and_list_fingerprint_paths_are_identical(self):
        frame = np.arange(48 * 64 * 3, dtype=np.uint8).reshape(48, 64, 3)
        region = [7, 5, 40, 30]
        array_value = agent_daemon.fingerprint_array(frame, region, [16, 10])
        list_value = agent_daemon.fingerprint_region(frame, region, [16, 10])
        self.assertEqual(list_value, array_value.tolist())

    def test_frame_readiness_detects_blank_frames_and_embedded_black_player(self):
        black = np.zeros((240, 400, 3), dtype=np.uint8)
        black_result = agent_daemon.analyze_frame_readiness(black)
        self.assertTrue(black_result["loading_candidate"])
        self.assertIn("nearly_black", black_result["reasons"])

        bright_page = np.full((480, 800, 3), 245, dtype=np.uint8)
        for y in range(20, 460, 24):
            bright_page[y:y + 4, 20:780] = (y * 3) % 180 + 40
        bright_page[90:390, 110:690] = 3
        embedded_result = agent_daemon.analyze_frame_readiness(bright_page)
        self.assertTrue(embedded_result["loading_candidate"])
        self.assertIn("large_black_content_region", embedded_result["reasons"])

        y, x = np.mgrid[0:480, 0:800]
        tiles = ((x // 12) * 73 + (y // 10) * 47) % 255
        busy = np.stack((tiles, (tiles * 3) % 255, (tiles * 7) % 255), axis=2).astype(np.uint8)
        self.assertFalse(agent_daemon.analyze_frame_readiness(busy)["loading_candidate"])

    def test_fingerprint_grid_is_bounded(self):
        with self.assertRaises(ValueError):
            agent_daemon.parse_grid([65, 64])

    def test_ready_quiet_window_does_not_accept_a_stale_ready_frame(self):
        rng = np.random.default_rng(19)
        busy = rng.integers(0, 255, size=(60, 100, 3), dtype=np.uint8)
        black = np.zeros((60, 100, 3), dtype=np.uint8)
        call_count = [0]

        def capture(region, timeout):
            index = call_count[0]
            call_count[0] += 1
            if index < 10:
                return busy.copy()
            if index < 13:
                return black.copy()
            return busy.copy()

        daemon = object.__new__(agent_daemon.AgentDaemon)
        daemon.camera = object()
        daemon.camera_lock = mock.MagicMock()
        with mock.patch.object(daemon, "_copy_capture_region_locked", side_effect=capture):
            _, readiness = daemon._capture_ready_frame(
                [0, 0, 100, 60], 1.0,
                {
                    "wait_timeout": 2.0,
                    "poll_interval": 0.02,
                    "min_ready_frames": 2,
                    "ready_quiet_ms": 300.0,
                    "stable_loading_grace": None,
                    "require_transition": True,
                },
                reference_sample=agent_daemon._readiness_sample(busy),
            )
        self.assertTrue(readiness["ready"])
        self.assertEqual(readiness["outcome"], "ready")
        self.assertEqual(readiness["skipped_loading_frames"], 3)
        self.assertGreaterEqual(readiness["attempts"], 20)
        self.assertGreaterEqual(readiness["ready_streak_elapsed_ms"], 290.0)
        self.assertTrue(readiness["reference_available"])
        self.assertTrue(readiness["transition_observed"])

    def test_wait_ready_rejects_unchanged_previous_page_as_transition(self):
        rng = np.random.default_rng(31)
        unchanged = rng.integers(0, 255, size=(60, 100, 3), dtype=np.uint8)
        daemon = object.__new__(agent_daemon.AgentDaemon)
        daemon.camera = object()
        daemon.camera_lock = mock.MagicMock()
        with mock.patch.object(
            daemon, "_copy_capture_region_locked", return_value=unchanged.copy()
        ):
            _, readiness = daemon._capture_ready_frame(
                [0, 0, 100, 60],
                1.0,
                {
                    "wait_timeout": 0.16,
                    "poll_interval": 0.02,
                    "min_ready_frames": 2,
                    "ready_quiet_ms": 40.0,
                    "stable_loading_grace": None,
                    "require_transition": True,
                },
                reference_sample=agent_daemon._readiness_sample(unchanged),
            )
        self.assertFalse(readiness["ready"])
        self.assertEqual(readiness["outcome"], "unchanged_candidate")
        self.assertTrue(readiness["ready_candidate"])
        self.assertTrue(readiness["require_transition"])
        self.assertFalse(readiness["transition_observed"])
        self.assertTrue(readiness["timed_out"])

    def test_ready_quiet_window_is_validated(self):
        daemon = object.__new__(agent_daemon.AgentDaemon)
        daemon.camera = object()
        with self.assertRaises(ValueError):
            daemon._capture_ready_frame([0, 0, 10, 10], 1.0, {"ready_quiet_ms": -1})

    def test_ready_quiet_default_is_250_ms(self):
        rng = np.random.default_rng(23)
        busy = rng.integers(0, 255, size=(60, 100, 3), dtype=np.uint8)
        daemon = object.__new__(agent_daemon.AgentDaemon)
        daemon.camera = object()
        daemon.camera_lock = mock.MagicMock()
        with mock.patch.object(daemon, "_copy_capture_region_locked", return_value=busy.copy()):
            _, readiness = daemon._capture_ready_frame(
                [0, 0, 100, 60], 1.0,
                {"wait_timeout": 1.0, "poll_interval": 0.05, "min_ready_frames": 2},
            )
        self.assertEqual(readiness["ready_quiet_ms"], 250.0)
        self.assertTrue(readiness["ready"])
        self.assertGreaterEqual(readiness["ready_streak_elapsed_ms"], 240.0)


class UIAValueProjectionTests(unittest.TestCase):
    @staticmethod
    def _edit(value, password=False):
        class Rect(object):
            left, top, right, bottom = 10, 20, 210, 60

        class Element(object):
            CurrentBoundingRectangle = Rect()
            CurrentControlType = 50004
            CurrentName = "Draft composer"
            CurrentAutomationId = "composer"
            CurrentClassName = "ProseMirror"
            CurrentIsEnabled = True
            CurrentIsKeyboardFocusable = True
            CurrentHasKeyboardFocus = True
            CurrentIsOffscreen = False
            CurrentIsPassword = password
            CurrentAcceleratorKey = ""
            CurrentAccessKey = ""

            @staticmethod
            def GetCurrentPropertyValue(property_id):
                if property_id == 30045:
                    return value
                raise KeyError(property_id)

        return Element()

    def test_editable_uia_value_is_projected(self):
        record = agent_daemon.BASE.UIAInspector._element_record(
            self._edit("未发送提示：\r\n先检查布局"), 3, None,
        )
        self.assertEqual(record["value"], "未发送提示：\n先检查布局")
        self.assertNotIn("value_truncated", record)

    def test_password_uia_value_is_not_projected(self):
        record = agent_daemon.BASE.UIAInspector._element_record(
            self._edit("secret", password=True), 4, None,
        )
        self.assertNotIn("value", record)

    def test_stream_worker_fingerprint_matches_daemon_and_fixes_constant_correlation(self):
        frame = np.arange(48 * 64 * 3, dtype=np.uint8).reshape(48, 64, 3)
        roi = frame[5:35, 7:47]
        self.assertEqual(
            stream_workers.fingerprint(roi, [16, 10]),
            agent_daemon.fingerprint_array_from_roi(roi, [16, 10]).tolist(),
        )
        different = stream_workers.fingerprint_stats([10] * 4, [200] * 4)
        self.assertEqual(different["correlation"], 0.0)

    def test_encode_frame_validates_options_and_emits_fast_jpeg(self):
        frame = np.zeros((40, 60, 3), dtype=np.uint8)
        frame[10:30, 10:50] = 255
        result = desktop_base.encode_frame(
            frame, region=[5, 5, 50, 30], max_width=50, quality=58, fmt="JPEG"
        )
        self.assertTrue(result["image"].startswith("data:image/jpeg;base64,"))
        self.assertEqual((result["source_width"], result["source_height"]), (50, 30))
        with self.assertRaises(ValueError):
            desktop_base.encode_frame(frame, fmt="GIF")
        with self.assertRaises(ValueError):
            desktop_base.encode_frame(frame, quality=101)


class DaemonOptimizationTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, self.tempdir.name)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_zero_scroll_steps_are_a_true_noop(self):
        with mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(10, 20)), \
                mock.patch.object(agent_daemon.BASE, "mouse_event") as mouse_event:
            count, interval, telemetry = agent_daemon.smooth_scroll(0, 0.4)
        self.assertEqual(count, 0)
        self.assertEqual(interval, 0.0)
        self.assertFalse(telemetry["external_pointer_interference"])
        mouse_event.assert_not_called()

    def test_hwnd_lookup_skips_full_window_enumeration(self):
        info = {
            "hwnd": 11,
            "title": "renamed target",
            "pid": 100,
            "rect": [100, 50, 900, 700],
            "foreground": False,
        }
        with mock.patch.object(agent_daemon, "window_availability", return_value=(True, None)), \
                mock.patch.object(agent_daemon.BASE, "describe_window", return_value=info), \
                mock.patch.object(self.daemon, "visible_window_infos", side_effect=AssertionError("full scan used")):
            found = self.daemon.find_window_info("stale title", window_hwnd=11)
        self.assertEqual(found["hwnd"], 11)
        self.assertEqual(found["matched_by"], "window_hwnd")

    def test_drag_second_endpoint_reuses_window_lookup(self):
        info = {
            "hwnd": 11,
            "title": "target",
            "pid": 100,
            "rect": [100, 50, 900, 700],
            "foreground": True,
            "matched_by": "window_hwnd",
            "match_count": 1,
        }
        with mock.patch.object(self.daemon, "find_window_info", return_value=info) as finder:
            resolved, target = self.daemon.resolve_point(
                {"window_hwnd": 11, "x1_from_left": 10, "y1_from_top": 20}, "x1", "y1"
            )
            resolved, target_again = self.daemon.resolve_point(
                resolved, "x2", "y2", window_info=target
            )
        finder.assert_called_once_with(None, window_hwnd=11)
        self.assertIs(target_again, target)
        self.assertEqual(resolved["resolved_window"]["hwnd"], 11)

    def test_click_center_of_resolves_geometric_center_relative_to_window(self):
        info = {
            "hwnd": 11,
            "title": "target",
            "pid": 100,
            "rect": [100, 50, 900, 700],
            "foreground": True,
            "matched_by": "window_hwnd",
            "match_count": 1,
        }
        params = {
            "op": "click",
            "window_hwnd": 11,
            "center_of": [10, 20, 110, 60],
        }
        self.daemon.validate_action_params("click", params)
        with mock.patch.object(self.daemon, "find_window_info", return_value=info):
            resolved, target = self.daemon.resolve_point(params)
        self.assertEqual((resolved["x"], resolved["y"]), (160.0, 90.0))
        self.assertEqual(resolved["center_resolution"]["rect_space"], "window_px")
        self.assertIs(target, info)

    def test_click_center_of_can_use_screen_space(self):
        params = {"op": "click", "center_of": [10, 20, 30, 40]}
        self.daemon.validate_action_params("click", params)
        resolved, target = self.daemon.resolve_point(params)
        self.assertEqual((resolved["x"], resolved["y"]), (20.0, 30.0))
        self.assertIsNone(target)
        self.assertEqual(resolved["center_resolution"]["rect_space"], "screen_px")

    def test_click_center_of_rejects_an_empty_or_inverted_box(self):
        with self.assertRaises(ValueError):
            self.daemon.validate_action_params("click", {"center_of": [10, 10, 10, 20]})

    def test_watcher_condition_wait_wakes_without_polling_delay(self):
        watcher = agent_daemon.RegionWatcher(
            self.daemon,
            "watch-condition",
            {"region": [0, 0, 20, 20], "follow_window": False},
        )

        def publish():
            time.sleep(0.03)
            with watcher.lock:
                watcher.last = {
                    "seq": 1,
                    "mean": 50.0,
                    "motion": 12.0,
                    "position": [1, 2],
                    "match": None,
                }
                watcher.lock.notify_all()

        thread = threading.Thread(target=publish)
        thread.start()
        started = time.monotonic()
        outcome = watcher.wait_for_condition("motion_gt", 5, 0.5)
        elapsed = time.monotonic() - started
        thread.join()
        self.assertTrue(outcome["satisfied"])
        self.assertLess(elapsed, 0.2)

    def test_snapshot_copies_only_requested_roi_before_encoding(self):
        frame = np.arange(120 * 140 * 3, dtype=np.uint8).reshape(120, 140, 3)
        encoded = {
            "image": "data:image/jpeg;base64,AA==",
            "source_width": 30,
            "source_height": 40,
            "image_width": 30,
            "image_height": 40,
        }

        def capture_encoded(captured, **kwargs):
            self.assertEqual(captured.shape, (40, 30, 3))
            np.testing.assert_array_equal(captured, frame[20:60, 10:40])
            self.assertIsNone(kwargs["region"])
            return encoded

        self.daemon.camera = object()
        with mock.patch.object(agent_daemon.BASE, "grab_dxgi_frame", return_value=frame), \
                mock.patch.object(agent_daemon.BASE, "encode_frame", side_effect=capture_encoded), \
                mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(20, 30)), \
                mock.patch.object(agent_daemon.BASE, "describe_window", return_value={"hwnd": 0}), \
                mock.patch.object(agent_daemon.BASE, "screen_info", return_value={"primary_screen": {"width": 140, "height": 120}}) as screen_info:
            result = self.daemon.snapshot({"region": [10, 20, 30, 40]})
        self.assertTrue(result["ok"])
        self.assertEqual(result["snapshot"]["source_width"], 30)
        screen_info.assert_called_once_with(include_cursor=False)

    def test_snapshot_rejects_invalid_encoding_options_before_capture(self):
        with mock.patch.object(agent_daemon.BASE, "grab_dxgi_frame") as grab:
            with self.assertRaises(ValueError):
                self.daemon.snapshot({"region": [0, 0, 10, 10], "quality": 0})
        grab.assert_not_called()

    def test_restore_maximized_without_activation_uses_noactivate_show_command(self):
        class FakeUser32(object):
            def __init__(self):
                self.show_cmd = None

            @staticmethod
            def IsZoomed(hwnd):
                return True

            @staticmethod
            def GetWindowPlacement(hwnd, pointer):
                placement = ctypes.cast(
                    pointer, ctypes.POINTER(agent_daemon.WINDOWPLACEMENT)
                ).contents
                placement.showCmd = 3  # SW_SHOWMAXIMIZED
                return True

            def SetWindowPlacement(self, hwnd, pointer):
                placement = ctypes.cast(
                    pointer, ctypes.POINTER(agent_daemon.WINDOWPLACEMENT)
                ).contents
                self.show_cmd = int(placement.showCmd)
                return True

        user32 = FakeUser32()
        result = agent_daemon.restore_maximized_without_activation(user32, 11)
        self.assertTrue(result["restored"])
        self.assertEqual(result["previous_show_cmd"], 3)
        self.assertEqual(user32.show_cmd, 4)  # SW_SHOWNOACTIVATE

    def test_arrangement_effectiveness_requires_observed_geometry(self):
        work_area = [0, 0, 2560, 1380]
        self.assertTrue(agent_daemon.rect_fits_arrangement([1210, 0, 2560, 1380], work_area, "right_half"))
        self.assertFalse(agent_daemon.rect_fits_arrangement([-9, -9, 2569, 1389], work_area, "right_half"))
        self.assertFalse(agent_daemon.rect_fits_arrangement([1280, 0, 2630, 1380], work_area, "right_half"))

    def test_split_agent_rect_adapts_to_right_anchored_target_width(self):
        work_area = [0, 0, 2560, 1380]
        bili_rect, bili_fit = agent_daemon.compute_split_agent_rect(
            work_area, [1210, 0, 2560, 1380]
        )
        self.assertEqual(bili_rect, [0, 0, 1210, 1380])
        self.assertTrue(bili_fit["adaptive"])
        self.assertEqual(bili_fit["available_left_px"], 1210)

        eda_rect, eda_fit = agent_daemon.compute_split_agent_rect(
            work_area, [960, 0, 2560, 1380]
        )
        self.assertEqual(eda_rect, [0, 0, 960, 1380])
        self.assertTrue(eda_fit["adaptive"])

        narrow_target_rect, _ = agent_daemon.compute_split_agent_rect(
            work_area, [1560, 0, 2560, 1380]
        )
        self.assertEqual(narrow_target_rect, [0, 0, 1560, 1380])

    def test_split_agent_rect_uses_right_complement_for_left_target(self):
        rect, fit = agent_daemon.compute_split_agent_rect(
            [0, 0, 2560, 1380], [0, 0, 1280, 1380]
        )
        self.assertEqual(rect, [1280, 0, 2560, 1380])
        self.assertTrue(fit["adaptive"])
        self.assertEqual(fit["target_side"], "left")
        self.assertEqual(fit["strategy"], "left_target_right_complement")

    def test_place_agent_uses_target_actual_left_edge_in_split_mode(self):
        self.daemon._work_area_bounds = lambda: [0, 0, 2560, 1380]
        config = {
            "agent_size": [610, 750],
            "agent_anchor": "bottom_left",
            "agent_margins": [0, 0],
        }
        with mock.patch.object(agent_daemon.BASE.user32, "SetWindowPos", return_value=1) as set_window_pos:
            placed, planned, fit = self.daemon._place_agent(
                11, 22, config, "split", target_rect=[1210, 0, 2560, 1380]
            )
        self.assertTrue(placed)
        self.assertEqual(planned, [0, 0, 1210, 1380])
        self.assertTrue(fit["adaptive"])
        set_window_pos.assert_called_once_with(11, 22, 0, 0, 1210, 1380, 0x0010 | 0x0040)

    def test_reconcile_split_placement_reapplies_after_target_gets_wider(self):
        self.daemon._work_area_bounds = lambda: [0, 0, 2560, 1380]
        config = {
            "agent_size": [610, 750],
            "agent_anchor": "bottom_left",
            "agent_margins": [0, 0],
        }
        initial_rect, initial_fit = agent_daemon.compute_split_agent_rect(
            [0, 0, 2560, 1380], [1280, 0, 2560, 1380]
        )
        live_target = {"hwnd": 22, "rect": [1210, 0, 2560, 1380]}
        stale_agent = {"hwnd": 11, "rect": [0, 0, 1280, 1380]}
        repaired_agent = {"hwnd": 11, "rect": [0, 0, 1210, 1380]}
        with mock.patch.object(agent_daemon.BASE, "describe_window", side_effect=[
                live_target, stale_agent, repaired_agent, live_target
            ]), mock.patch.object(agent_daemon.BASE.user32, "SetWindowPos", return_value=1) as set_window_pos, \
                mock.patch.object(agent_daemon.time, "sleep"):
            placed, planned, fit, target_after = self.daemon._reconcile_split_placement(
                11, 22, config, "split", 22, True, initial_rect, initial_fit
            )
        self.assertTrue(placed)
        self.assertEqual(planned, [0, 0, 1210, 1380])
        self.assertTrue(fit["adaptive"])
        self.assertTrue(fit["observed_partition"]["ok"])
        self.assertEqual(fit["observed_coverage_ratio"], 1.0)
        self.assertTrue(fit["observed_no_overlap"])
        self.assertTrue(fit["observed_full_coverage"])
        self.assertEqual(target_after["rect"], [1210, 0, 2560, 1380])
        set_window_pos.assert_called_once_with(11, 22, 0, 0, 1210, 1380, 0x0010 | 0x0040)

    def test_snapshot_wait_ready_skips_loading_frames_and_encodes_only_final_frame(self):
        black = np.zeros((60, 100, 3), dtype=np.uint8)
        y, x = np.mgrid[0:60, 0:100]
        tiles = ((x // 5) * 73 + (y // 4) * 47) % 255
        busy = np.stack((tiles, (tiles * 3) % 255, (tiles * 7) % 255), axis=2).astype(np.uint8)
        frames = [black, black, busy, busy.copy()]
        capture_index = [0]

        def capture(region, timeout):
            index = min(capture_index[0], len(frames) - 1)
            capture_index[0] += 1
            return frames[index].copy()

        encoded_frames = []

        def encode(frame, **kwargs):
            encoded_frames.append(frame.copy())
            return {
                "image": "data:image/jpeg;base64,AA==",
                "source_width": 100,
                "source_height": 60,
                "image_width": 100,
                "image_height": 60,
            }

        self.daemon.camera = object()
        with mock.patch.object(self.daemon, "_copy_capture_region_locked", side_effect=capture), \
                mock.patch.object(agent_daemon.BASE, "encode_frame", side_effect=encode), \
                mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(20, 30)), \
                mock.patch.object(agent_daemon.BASE, "describe_window", return_value={"hwnd": 0}), \
                mock.patch.object(agent_daemon.BASE, "screen_info", return_value={"primary_screen": {"width": 1920, "height": 1080}}):
            result = self.daemon.snapshot({
                "region": [0, 0, 100, 60],
                "wait_ready": True,
                "wait_timeout": 0.5,
                "poll_interval": 0.02,
                "min_ready_frames": 2,
                "ready_quiet_ms": 40.0,
                "stable_loading_grace": None,
            })
        readiness = result["snapshot"]["readiness"]
        self.assertTrue(readiness["ready"])
        self.assertEqual(readiness["outcome"], "ready")
        self.assertEqual(readiness["skipped_loading_frames"], 2)
        self.assertEqual(len(encoded_frames), 1)
        np.testing.assert_array_equal(encoded_frames[0], busy)

    def test_snapshot_memory_requires_a_real_transition_for_window_roi(self):
        rng = np.random.default_rng(41)
        old_page = rng.integers(0, 255, size=(60, 100, 3), dtype=np.uint8)
        new_page = rng.integers(0, 255, size=(60, 100, 3), dtype=np.uint8)
        captures = [old_page, new_page, new_page.copy()]
        capture_index = [0]

        def capture(_region, _timeout=None, **kwargs):
            index = min(capture_index[0], len(captures) - 1)
            capture_index[0] += 1
            return captures[index].copy()

        def encode(_frame, **_kwargs):
            return {
                "image": "data:image/jpeg;base64,AA==",
                "source_width": 100,
                "source_height": 60,
                "image_width": 100,
                "image_height": 60,
            }

        window = {"hwnd": 22, "title": "目标", "rect": [0, 0, 100, 60]}
        self.daemon.camera = object()
        with mock.patch.object(
            self.daemon, "_copy_capture_region_locked", side_effect=capture
        ), mock.patch.object(
            self.daemon, "find_window_info", return_value=window
        ), mock.patch.object(
            agent_daemon.BASE.user32,
            "GetSystemMetrics",
            side_effect=lambda index: 1920 if int(index) == 0 else 1080,
        ), mock.patch.object(
            agent_daemon.BASE, "encode_frame", side_effect=encode
        ), mock.patch.object(
            agent_daemon.BASE, "cursor_position", return_value=(20, 30)
        ), mock.patch.object(
            agent_daemon.BASE, "describe_window", return_value={"hwnd": 0}
        ), mock.patch.object(
            agent_daemon.BASE,
            "screen_info",
            return_value={"primary_screen": {"width": 1920, "height": 1080}},
        ):
            first = self.daemon.snapshot({"window_hwnd": 22, "max_width": 100})
            second = self.daemon.snapshot({
                "window_hwnd": 22,
                "max_width": 100,
                "wait_ready": True,
                "wait_timeout": 1.5,
                "poll_interval": 0.02,
                "min_ready_frames": 2,
                "ready_quiet_ms": 40.0,
                "stable_loading_grace": None,
            })
        self.assertTrue(first["ok"])
        readiness = second["snapshot"]["readiness"]
        self.assertTrue(readiness["ready"])
        self.assertTrue(readiness["reference_available"])
        self.assertTrue(readiness["require_transition"])
        self.assertTrue(readiness["transition_observed"])

    def test_wait_ready_returns_explicit_stable_loading_candidate_early(self):
        black = np.zeros((60, 100, 3), dtype=np.uint8)
        self.daemon.camera = object()
        with mock.patch.object(self.daemon, "_copy_capture_region_locked", return_value=black.copy()):
            _, readiness = self.daemon._capture_ready_frame(
                [0, 0, 100, 60],
                1.0,
                {
                    "wait_timeout": 1.0,
                    "poll_interval": 0.02,
                    "min_ready_frames": 2,
                    "stable_loading_grace": 0.04,
                },
            )
        self.assertFalse(readiness["ready"])
        self.assertTrue(readiness["stable_loading_candidate"])
        self.assertFalse(readiness["timed_out"])
        self.assertEqual(readiness["outcome"], "stable_loading_candidate")
        self.assertGreaterEqual(readiness["attempts"], 2)
        self.assertLess(readiness["waited_ms"], 500.0)

    def test_async_jobs_are_serialized_at_the_input_boundary(self):
        active = []
        maximum = []
        guard = threading.Lock()

        def fake_execute(job):
            with guard:
                active.append(job["id"])
                maximum.append(len(active))
            time.sleep(0.04)
            with guard:
                active.remove(job["id"])
            job["status"] = "done"
            job["event"].set()

        with mock.patch.object(self.daemon, "_run_job_serialized", side_effect=fake_execute):
            first = self.daemon._new_job("test", {})
            second = self.daemon._new_job("test", {})
            self.assertTrue(first["event"].wait(1.0))
            self.assertTrue(second["event"].wait(1.0))
        self.assertEqual(max(maximum), 1)


class ClientOptimizationTests(unittest.TestCase):
    def test_autostart_retries_only_after_pre_send_connection_failure(self):
        with mock.patch.object(agent, "request", side_effect=[
            agent.DaemonUnavailableError("down"),
            {"ok": True, "pid": 9},
        ]) as request, mock.patch.object(agent, "start_daemon") as start:
            response = agent.request_with_autostart("status", {}, port=17832, timeout=2)
        self.assertTrue(response["ok"])
        start.assert_called_once_with(17832)
        self.assertEqual(request.call_count, 2)

    def test_rpc_timeout_is_not_retried_or_autostarted(self):
        with mock.patch.object(agent, "request", side_effect=socket.timeout("timed out")), \
                mock.patch.object(agent, "start_daemon") as start:
            with self.assertRaises(socket.timeout):
                agent.request_with_autostart("action", {"op": "click"}, port=17832)
        start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
