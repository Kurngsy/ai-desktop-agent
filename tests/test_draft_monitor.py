import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from desktop_agent import daemon as agent_daemon
from desktop_agent import draft_monitor


class FakeEventBus:
    def __init__(self):
        self.events = []

    def publish(self, event):
        self.events.append(dict(event))


class FakeDaemon:
    def __init__(self):
        self.events = FakeEventBus()
        self.fast = False
        self.pointer_takeover = False

    def draft_monitor_should_poll_fast(self):
        return self.fast

    def draft_monitor_pointer_takeover_active(self):
        return self.pointer_takeover

    def find_window_info(self, title_contains=None, window_hwnd=None):
        return {
            "hwnd": 198704,
            "title": title_contains or "ChatGPT",
            "rect": [0, 0, 1280, 1380],
        }


class MutableInspector:
    def __init__(self):
        self.value = "你"
        self.focused = True

    def editable_projection_for_hwnd(self, hwnd):
        return [
            {
                "control_type": 50030,
                "rect": [0, 0, 1200, 1300],
                "center": [600, 650],
                "value": "app://-/index.html",
                "focused": False,
            },
            {
                "control_type": 50004,
                "rect": [100, 200, 900, 260],
                "center": [500, 230],
                "value": self.value,
                "focused": self.focused,
            },
            {
                "control_type": 50004,
                "rect": [10, 10, 60, 40],
                "center": [35, 25],
                "value": "small search box",
                "focused": False,
            },
        ]


class DraftMonitorTests(unittest.TestCase):
    def test_internal_composer_routes_are_not_user_drafts(self):
        internal = "app://-/index.html?initialRoute=%2Favatar-overlay"
        self.assertEqual(draft_monitor.normalize_draft_value(internal), "")
        self.assertEqual(draft_monitor.normalize_draft_value("不要发送"), "不要发送")
        self.assertEqual(draft_monitor.normalize_draft_value("app://example"), "app://example")

    def test_idle_monitor_waits_without_polling_until_activity_wakes_it(self):
        fake_daemon = FakeDaemon()
        inspector = MutableInspector()
        inspector.value = ""
        monitor = agent_daemon.DraftMonitor(
            fake_daemon,
            {
                "window_title_contains": "ChatGPT",
                "interval": 0.10,
                "idle_interval": None,
            },
        )
        with mock.patch.object(agent_daemon.BASE, "UIAInspector", return_value=inspector), \
                mock.patch.object(agent_daemon.BASE.user32, "GetForegroundWindow", return_value=99), \
                mock.patch.object(agent_daemon.BASE, "window_title", return_value="Editor"):
            monitor.start()
            try:
                time.sleep(0.30)
                self.assertEqual(monitor.samples, 0)
                self.assertEqual(monitor.polling_mode, "idle")
                self.assertIsNone(monitor.current_interval)

                fake_daemon.fast = True
                monitor.wake_for_activity()
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline and monitor.samples < 1:
                    time.sleep(0.02)
                self.assertGreaterEqual(monitor.samples, 1)

                fake_daemon.fast = False
                monitor.acknowledge_current()
                monitor.wake_for_activity()
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    if monitor.polling_mode == "idle" and monitor.current_interval is None:
                        break
                    time.sleep(0.02)
                self.assertEqual(monitor.polling_mode, "idle")
                self.assertIsNone(monitor.current_interval)
                samples_at_idle = monitor.samples
                time.sleep(0.30)
                self.assertEqual(monitor.samples, samples_at_idle)
            finally:
                monitor.stop()

    def test_target_moved_to_foreground_wakes_idle_monitor_without_activity_signal(self):
        fake_daemon = FakeDaemon()
        inspector = MutableInspector()
        monitor = agent_daemon.DraftMonitor(
            fake_daemon,
            {
                "window_title_contains": "ChatGPT",
                "interval": 0.10,
                "idle_interval": None,
            },
        )
        foreground = {"hwnd": 99}
        with mock.patch.object(agent_daemon.BASE, "UIAInspector", return_value=inspector), \
                mock.patch.object(
                    agent_daemon.BASE.user32,
                    "GetForegroundWindow",
                    side_effect=lambda: foreground["hwnd"],
                ), mock.patch.object(
                    agent_daemon.BASE,
                    "window_title",
                    side_effect=lambda hwnd: "ChatGPT" if int(hwnd) == 198704 else "Editor",
                ):
            monitor.start()
            try:
                time.sleep(0.15)
                self.assertEqual(monitor.samples, 0)
                self.assertEqual(monitor.polling_mode, "idle")

                foreground["hwnd"] = 198704
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline and monitor.samples < 1:
                    time.sleep(0.02)
                self.assertGreaterEqual(monitor.samples, 1)
                self.assertEqual(monitor.polling_mode, "active")
                self.assertTrue(monitor.status()["foreground_active"])

                foreground["hwnd"] = 99
                monitor.acknowledge_current()
                monitor.wake_for_activity()
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    if monitor.polling_mode == "idle" and monitor.current_interval is None:
                        break
                    time.sleep(0.02)
                self.assertEqual(monitor.polling_mode, "idle")
                samples_at_idle = monitor.samples
                time.sleep(0.30)
                self.assertEqual(monitor.samples, samples_at_idle)
            finally:
                monitor.stop()

    def test_pointer_takeover_wakes_idle_monitor_at_foreground_cadence(self):
        fake_daemon = FakeDaemon()
        inspector = MutableInspector()
        inspector.value = ""
        monitor = agent_daemon.DraftMonitor(
            fake_daemon,
            {
                "window_title_contains": "ChatGPT",
                "interval": 1.0,
                "foreground_interval": 0.10,
                "idle_interval": None,
            },
        )
        with mock.patch.object(agent_daemon.BASE, "UIAInspector", return_value=inspector), \
                mock.patch.object(agent_daemon.BASE.user32, "GetForegroundWindow", return_value=99), \
                mock.patch.object(agent_daemon.BASE, "window_title", return_value="Editor"):
            monitor.start()
            try:
                time.sleep(0.15)
                self.assertEqual(monitor.polling_mode, "idle")

                fake_daemon.pointer_takeover = True
                monitor.wake_for_activity()
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline and monitor.samples < 1:
                    time.sleep(0.02)
                self.assertGreaterEqual(monitor.samples, 1)
                self.assertEqual(monitor.polling_mode, "active")
                self.assertEqual(monitor.current_interval, 0.10)
                self.assertTrue(monitor.status()["pointer_takeover_active"])
                self.assertFalse(monitor.status()["foreground_active"])

                fake_daemon.pointer_takeover = False
                monitor.acknowledge_current()
                monitor.wake_for_activity()
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    if monitor.polling_mode == "idle":
                        break
                    time.sleep(0.02)
                self.assertEqual(monitor.polling_mode, "idle")
            finally:
                monitor.stop()

    def test_resident_monitor_publishes_each_latest_draft_revision(self):
        fake_daemon = FakeDaemon()
        inspector = MutableInspector()
        monitor = agent_daemon.DraftMonitor(
            fake_daemon,
            {"window_title_contains": "ChatGPT", "interval": 0.10},
        )
        with mock.patch.object(agent_daemon.BASE, "UIAInspector", return_value=inspector):
            monitor.start()
            try:
                first = monitor.wait_for_draft(-1, 1.0)
                self.assertTrue(first["satisfied"])
                self.assertEqual(first["draft"]["value"], "你")
                self.assertEqual(first["draft"]["priority"], 1000)
                self.assertEqual(first["draft"]["priority_class"], "latest_unsent_draft")
                self.assertTrue(first["draft"]["is_unstable_draft"])

                inspector.value = "你好"
                second = monitor.wait_for_draft(first["revision"], 1.0)
                self.assertTrue(second["satisfied"])
                self.assertEqual(second["draft"]["value"], "你好")
                self.assertTrue(second["draft"]["supersedes_previous"])
                self.assertGreater(second["revision"], first["revision"])

                inspector.value = ""
                third = monitor.wait_for_draft(second["revision"], 1.0)
                self.assertEqual(third["draft"]["value"], "")
                self.assertEqual(third["draft"]["length"], 0)
            finally:
                monitor.stop()

        draft_events = [event for event in fake_daemon.events.events if event.get("type") == "draft"]
        self.assertEqual([event["value"] for event in draft_events], ["你", "你好", ""])

    def test_new_nonempty_draft_stays_pending_until_acknowledged(self):
        fake_daemon = FakeDaemon()
        inspector = MutableInspector()
        inspector.value = "停止操作"
        monitor = agent_daemon.DraftMonitor(
            fake_daemon,
            {"window_title_contains": "ChatGPT", "interval": 0.10},
        )
        with mock.patch.object(agent_daemon.BASE, "UIAInspector", return_value=inspector):
            monitor.start()
            try:
                first = monitor.wait_for_draft(-1, 1.0)
                self.assertTrue(first["satisfied"])
                pending = monitor.unacknowledged_draft()
                self.assertEqual(pending["value"], "停止操作")
                monitor.acknowledge_current()
                self.assertIsNone(monitor.unacknowledged_draft())

                inspector.value = "继续"
                second = monitor.wait_for_draft(first["revision"], 1.0)
                self.assertEqual(second["draft"]["value"], "继续")
                self.assertIsNotNone(monitor.unacknowledged_draft())
                monitor.acknowledge_current()

                inspector.value = ""
                monitor.wait_for_draft(second["revision"], 1.0)
                self.assertIsNone(monitor.unacknowledged_draft())
            finally:
                monitor.stop()

    def test_bottom_composer_is_preferred_over_a_large_embedded_code_editor(self):
        class MixedInspector(object):
            def editable_projection_for_hwnd(self, hwnd):
                return [
                    {
                        "control_type": 50030,
                        "rect": [0, 0, 1280, 1380],
                        "value": "app://-/index.html",
                        "focused": False,
                    },
                    {
                        "control_type": 50004,
                        "rect": [945, 163, 1247, 2608],
                        "value": "#!/usr/bin/env python3\nlarge code block",
                        "focused": False,
                    },
                    {
                        "control_type": 50004,
                        "rect": [361, 1255, 845, 1305],
                        "value": "停止操作",
                        "focused": False,
                    },
                ]

        fake_daemon = FakeDaemon()
        monitor = agent_daemon.DraftMonitor(
            fake_daemon,
            {"window_title_contains": "ChatGPT", "interval": 0.10},
        )
        with mock.patch.object(agent_daemon.BASE, "UIAInspector", return_value=MixedInspector()):
            monitor.start()
            try:
                captured = monitor.wait_for_draft(-1, 1.0)
                self.assertEqual(captured["draft"]["value"], "停止操作")
                status = monitor.status()
                self.assertEqual(status["selection"]["reason"], "bottom_docked_edit")
            finally:
                monitor.stop()


class DraftInterruptTests(unittest.TestCase):
    def test_instrumented_move_yields_immediately_when_user_moves_pointer(self):
        with mock.patch.object(
            agent_daemon.BASE, "cursor_position", side_effect=[(0, 0), (90, 40), (90, 40)]
        ), mock.patch.object(
            agent_daemon.BASE.user32, "SetCursorPos", return_value=True
        ) as set_pos, mock.patch.object(agent_daemon, "interruptible_sleep"):
            telemetry = agent_daemon.instrumented_move_to(
                100, 0, 0.5, settle_ms=500.0
            )
        self.assertTrue(telemetry["external_pointer_interference"])
        self.assertTrue(telemetry["aborted_for_pointer_takeover"])
        self.assertEqual(telemetry["executed_steps"], 1)
        self.assertEqual(set_pos.call_count, 1)

    def test_drag_yields_to_user_and_always_releases_button(self):
        buttons = []

        def fake_move(x, y, duration, **kwargs):
            if kwargs.get("emit_mouse_moves"):
                return {
                    "start_position": [0, 0],
                    "target_position": [int(x), int(y)],
                    "end_position": [30, 20],
                    "external_pointer_interference": True,
                    "pointer_on_target": False,
                }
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
                ), mock.patch.object(agent_daemon, "interruptible_sleep"):
            with self.assertRaises(agent_daemon.ExternalInterferenceError) as caught:
                agent_daemon.interruptible_drag(
                    0, 0, 80, 0, duration=0.1, button="left", interrupt_check=lambda: None
                )
        self.assertEqual(caught.exception.telemetry["kind"], "pointer_takeover")
        self.assertEqual(
            buttons,
            [agent_daemon.BASE.MOUSEEVENTF_LEFTDOWN, agent_daemon.BASE.MOUSEEVENTF_LEFTUP],
        )

    def test_pointer_takeover_skips_blocking_post_interference_capture(self):
        with tempfile.TemporaryDirectory() as runtime:
            daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, runtime)
            try:
                daemon.configure_context({"enabled": True})
                captured = []

                def fake_capture(label, metadata=None):
                    captured.append(label)
                    if label != "before_action":
                        raise AssertionError("interference must return before full-frame capture")
                    return {"id": "context-before", "label": label}

                daemon._capture_observation_context = fake_capture
                job = {
                    "id": "job-takeover",
                    "op": "key",
                    "params": {"combo": "ctrl+a", "op": "key"},
                    "status": "queued",
                    "started_ms": None,
                    "finished_ms": None,
                    "result": None,
                    "error": None,
                    "auto_stage": False,
                    "stage": None,
                    "timings_ms": {},
                }
                with mock.patch.object(
                    agent_daemon.BASE.user32, "GetForegroundWindow", return_value=0
                ), mock.patch.object(
                    agent_daemon.BASE,
                    "press_combo",
                    side_effect=agent_daemon.ExternalInterferenceError(
                        "user took over", {"kind": "pointer_takeover"}
                    ),
                ):
                    daemon._run_job_serialized(job)
                self.assertEqual(job["status"], "interference")
                self.assertTrue(job["error"]["context_capture_skipped"])
                self.assertEqual(captured, ["before_action"])
                self.assertTrue(
                    daemon.draft_monitor_pointer_takeover_active()
                )
            finally:
                daemon.close()

    def test_instrumented_move_stops_before_remaining_steps(self):
        draft = {"revision": 9, "value": "停止操作", "priority": 1000}
        checks = [0]

        def interrupt_check():
            checks[0] += 1
            if checks[0] >= 3:
                raise agent_daemon.DraftInterventionError(draft, "during_move", [0, 0])

        with mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(0, 0)), \
                mock.patch.object(agent_daemon.BASE.user32, "SetCursorPos", return_value=True) as set_pos:
            with self.assertRaises(agent_daemon.DraftInterventionError):
                agent_daemon.instrumented_move_to(
                    100, 0, 1.0, settle_ms=80.0, interrupt_check=interrupt_check
                )
        self.assertLessEqual(set_pos.call_count, 1)

    def test_action_job_aborts_during_move_when_draft_appears(self):
        with tempfile.TemporaryDirectory() as runtime:
            daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, runtime)
            daemon.configure_context({"enabled": False})
            draft = {
                "revision": 12,
                "value": "停止操作",
                "priority": 1000,
                "priority_class": "latest_unsent_draft",
            }
            state = {"draft": None}

            def set_pos(x, y):
                state["draft"] = draft
                return True

            daemon._pending_draft = lambda: state["draft"]
            with mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(0, 0)), \
                    mock.patch.object(agent_daemon.BASE.user32, "SetCursorPos", side_effect=set_pos) as set_pos_mock:
                result = daemon.action({
                    "op": "move",
                    "x": 500,
                    "y": 0,
                    "duration": 0.5,
                    "settle_ms": 80,
                    "wait": True,
                    "wait_ms": 2000,
                }, _rpc_auto_stage=False)
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["error"]["kind"], "draft_intervention")
            self.assertEqual(result["error"]["details"]["draft"]["value"], "停止操作")
            self.assertEqual(set_pos_mock.call_count, 1)
            daemon.close()

    def test_batch_sleep_aborts_immediately_on_new_draft(self):
        with tempfile.TemporaryDirectory() as runtime:
            daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, runtime)
            draft = {
                "revision": 14,
                "value": "停止操作",
                "priority": 1000,
                "priority_class": "latest_unsent_draft",
            }
            started = time.monotonic()
            daemon._pending_draft = lambda: draft if time.monotonic() - started >= 0.03 else None
            response = daemon.handle({
                "method": "batch",
                "params": {
                    "stage": False,
                    "steps": [
                        {"method": "sleep", "params": {"seconds": 0.5}},
                        {"method": "sleep", "params": {"seconds": 0.5}},
                    ],
                },
            })
            self.assertFalse(response["ok"])
            self.assertTrue(response["aborted"])
            self.assertLess(response["elapsed_ms"], 300.0)
            self.assertEqual(len(response["results"]), 1)
            self.assertEqual(
                response["draft_intervention"]["value"],
                "停止操作",
            )
            daemon.close()

    def test_draft_acknowledgement_is_explicit_and_revision_scoped(self):
        class StubMonitor:
            def __init__(self):
                self.revision = 7
                self.acknowledged_revision = 0

            def status(self):
                return {
                    "enabled": True,
                    "revision": self.revision,
                    "acknowledged_revision": self.acknowledged_revision,
                    "pending_intervention": True,
                    "current": {"revision": self.revision, "value": "新草稿"},
                }

            def acknowledge_current(self, revision=None):
                target = self.revision if revision is None else min(
                    self.revision, int(revision)
                )
                self.acknowledged_revision = max(
                    self.acknowledged_revision, target
                )
                return self.acknowledged_revision

            def stop(self):
                return None

        with tempfile.TemporaryDirectory() as runtime:
            daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, runtime)
            monitor = StubMonitor()
            daemon.draft_monitor = monitor
            daemon.draft_monitor_config = {"enabled": True}

            read_only = daemon.draft_status({})
            self.assertEqual(read_only["draft_monitor"]["revision"], 7)
            self.assertEqual(monitor.acknowledged_revision, 0)

            old = daemon.handle({
                "method": "acknowledge_draft",
                "params": {"revision": 5},
            })
            self.assertEqual(old["acknowledged_revision"], 5)

            monitor.revision = 8
            current = daemon.handle({
                "method": "acknowledge_draft",
                "params": {"revision": 7},
            })
            self.assertEqual(current["acknowledged_revision"], 7)
            self.assertEqual(current["current_revision"], 8)

            with self.assertRaises(agent_daemon.AgentRequestError) as caught:
                daemon.acknowledge_draft({"revision": 99})
            self.assertEqual(caught.exception.kind, "invalid_draft_revision")
            daemon.close()


class DraftMonitorConfigurationTests(unittest.TestCase):
    def test_monitor_is_inactive_without_explicit_or_persisted_configuration(self):
        with tempfile.TemporaryDirectory() as runtime:
            daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, runtime)
            self.assertIsNone(daemon.draft_monitor)
            status = daemon._draft_monitor_status()
            self.assertFalse(status["enabled"])
            self.assertFalse(status["running"])
            daemon.close()

    def test_configuration_is_persisted_and_restored_on_restart(self):
        class StubMonitor:
            instances = []

            def __init__(self, daemon, config):
                self.daemon = daemon
                self.config = dict(config)
                self.started = False
                self.stopped = False
                StubMonitor.instances.append(self)

            def start(self):
                self.started = True

            def stop(self):
                self.stopped = True

            def status(self):
                return {"enabled": True, "running": self.started and not self.stopped, "revision": 0, "current": None}

            def wait_for_draft(self, after_revision, timeout):
                return {"satisfied": True, "draft": {"value": "动物"}, "revision": after_revision + 1}

        with tempfile.TemporaryDirectory() as runtime:
            with mock.patch.object(agent_daemon, "DraftMonitor", StubMonitor):
                daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, runtime)
                response = daemon.configure_draft_monitor({
                    "window_title_contains": "ChatGPT",
                    "interval": 0.25,
                })
                self.assertTrue(response["ok"])
                persisted = json.loads(Path(runtime, "draft_monitor.json").read_text(encoding="utf-8"))
                self.assertTrue(persisted["enabled"])
                self.assertEqual(persisted["window_title_contains"], "ChatGPT")

                restarted = agent_daemon.AgentDaemon("127.0.0.1", 0, runtime)
                self.assertIsNotNone(restarted.draft_monitor)
                self.assertTrue(restarted.draft_monitor.started)
                waited = restarted.wait_draft({"after_revision": 4, "timeout": 0.1})
                self.assertTrue(waited["satisfied"])
                self.assertEqual(waited["revision"], 5)
                restarted.close()

    def test_enable_requires_a_window_matcher(self):
        with tempfile.TemporaryDirectory() as runtime:
            daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, runtime)
            with self.assertRaises(agent_daemon.AgentRequestError) as caught:
                daemon.configure_draft_monitor({"interval": 0.2})
            self.assertEqual(caught.exception.kind, "window_matcher_required")


if __name__ == "__main__":
    unittest.main()
