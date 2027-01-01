import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

from desktop_agent import daemon as agent_daemon


class FakeEventBus:
    def __init__(self):
        self.events = []

    def publish(self, event):
        self.events.append(dict(event))


class DraftPolicyFakeDaemon:
    def __init__(self):
        self.events = FakeEventBus()
        self.fast = False
        self.pointer_takeover = False

    def draft_monitor_should_poll_fast(self):
        return self.fast

    def draft_monitor_pointer_takeover_active(self):
        return self.pointer_takeover


class DraftAdaptiveIntervalTests(unittest.TestCase):
    def test_poll_policy_uses_active_and_idle_disabled_modes(self):
        fake = DraftPolicyFakeDaemon()
        monitor = agent_daemon.DraftMonitor(
            fake,
            {
                "window_hwnd": 198704,
                "interval": 0.50,
            },
        )
        with mock.patch.object(
            agent_daemon.BASE.user32, "GetForegroundWindow", return_value=1
        ):
            self.assertEqual(monitor._poll_policy(), ("idle", None))

            monitor.current = {"value": "stop", "revision": 1}
            monitor.revision = 1
            self.assertEqual(monitor._poll_policy(), ("active", 0.50))

            monitor.acknowledge_current()
            self.assertEqual(monitor._poll_policy(), ("idle", None))

            fake.fast = True
            self.assertEqual(monitor._poll_policy(), ("active", 0.50))

    def test_poll_policy_uses_active_cadence_when_target_is_foreground(self):
        monitor = agent_daemon.DraftMonitor(
            DraftPolicyFakeDaemon(),
            {
                "window_hwnd": 198704,
                "interval": 1.0,
                "foreground_interval": 0.50,
            },
        )
        with mock.patch.object(
            agent_daemon.BASE.user32, "GetForegroundWindow", return_value=198704
        ):
            self.assertEqual(monitor._poll_policy(), ("active", 0.50))
            self.assertTrue(monitor.foreground_active)
        with mock.patch.object(
            agent_daemon.BASE.user32, "GetForegroundWindow", return_value=9
        ):
            self.assertEqual(monitor._poll_policy(), ("idle", None))
            self.assertFalse(monitor.foreground_active)

    def test_pointer_takeover_is_or_with_foreground_for_fast_polling(self):
        fake = DraftPolicyFakeDaemon()
        monitor = agent_daemon.DraftMonitor(
            fake,
            {
                "window_hwnd": 198704,
                "interval": 1.0,
                "foreground_interval": 0.50,
                "idle_interval": None,
            },
        )
        with mock.patch.object(
            agent_daemon.BASE.user32, "GetForegroundWindow", return_value=9
        ):
            self.assertEqual(monitor._poll_policy(), ("idle", None))
            fake.pointer_takeover = True
            self.assertEqual(monitor._poll_policy(), ("active", 0.50))
            self.assertTrue(monitor.pointer_takeover_active)
            self.assertFalse(monitor.foreground_active)
        with mock.patch.object(
            agent_daemon.BASE.user32, "GetForegroundWindow", return_value=198704
        ):
            fake.pointer_takeover = False
            self.assertEqual(monitor._poll_policy(), ("active", 0.50))
            self.assertTrue(monitor.foreground_active)
            self.assertFalse(monitor.pointer_takeover_active)

    def test_pointer_takeover_fast_window_expires(self):
        with tempfile.TemporaryDirectory() as runtime:
            daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, runtime)
            try:
                with mock.patch.object(
                    agent_daemon.time, "monotonic", side_effect=[100.0, 129.0, 130.1]
                ):
                    daemon._note_pointer_takeover()
                    self.assertTrue(
                        daemon.draft_monitor_pointer_takeover_active()
                    )
                    self.assertFalse(
                        daemon.draft_monitor_pointer_takeover_active()
                    )
            finally:
                daemon.close()

    def test_idle_interval_cannot_be_shorter_than_active_interval(self):
        with self.assertRaises(ValueError):
            agent_daemon.DraftMonitor(
                DraftPolicyFakeDaemon(),
                {
                    "window_title_contains": "ChatGPT",
                    "interval": 0.50,
                    "idle_interval": 0.25,
                },
            )

    def test_configuration_defaults_idle_interval_and_persists_it(self):
        class StubMonitor:
            def __init__(self, daemon, config):
                self.config = dict(config)
                self.started = False

            def start(self):
                self.started = True

            def stop(self):
                pass

            def wake_for_activity(self):
                pass

            def acknowledge_current(self, revision=None):
                return revision

            def status(self):
                return {
                    "enabled": True,
                    "running": self.started,
                    "interval": self.config["interval"],
                    "idle_interval": self.config["idle_interval"],
                    "polling_mode": "idle",
                    "current_interval": self.config["idle_interval"],
                    "revision": 0,
                    "current": None,
                }

        with tempfile.TemporaryDirectory() as runtime:
            with mock.patch.object(agent_daemon, "DraftMonitor", StubMonitor):
                daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, runtime)
                response = daemon.configure_draft_monitor({
                    "window_title_contains": "ChatGPT",
                })
                self.assertEqual(response["draft_monitor"]["config"]["interval"], 1.0)
                self.assertEqual(
                    response["draft_monitor"]["config"]["foreground_interval"],
                    0.5,
                )
                self.assertIsNone(response["draft_monitor"]["config"]["idle_interval"])
                persisted = json.loads(
                    Path(runtime, "draft_monitor.json").read_text(encoding="utf-8")
                )
                self.assertEqual(persisted["interval"], 1.0)
                self.assertEqual(persisted["foreground_interval"], 0.5)
                self.assertIsNone(persisted["idle_interval"])
                daemon.close()


class LongRunningGuardTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, self.tempdir.name)

    def tearDown(self):
        self.daemon.close()
        self.tempdir.cleanup()

    def test_finished_jobs_are_pruned_but_interference_context_stays_until_restart(self):
        for index in range(8):
            self.daemon.jobs["done-%d" % index] = {"id": "done-%d" % index, "status": "done"}
        self.daemon.jobs["error-last"] = {"id": "error-last", "status": "error"}
        self.daemon.jobs["interference-1"] = {
            "id": "interference-1",
            "status": "interference",
            "error": {
                "kind": "pointer_off_target",
                "context": {
                    "before": {"image": "data:image/jpeg;base64,AA=="},
                    "after": {"image": "data:image/jpeg;base64,AA=="},
                },
            },
        }
        with mock.patch.object(agent_daemon, "MAX_RETAINED_FINISHED_JOBS", 3):
            with self.daemon.jobs_lock:
                removed = self.daemon._prune_finished_jobs_locked()
        self.assertEqual(removed, 6)
        self.assertEqual(self.daemon.jobs_evicted, 6)
        retained = [
            job_id for job_id, job in self.daemon.jobs.items()
            if job["status"] in ("done", "error")
        ]
        self.assertEqual(retained, ["done-6", "done-7", "error-last"])
        self.assertIn("interference-1", self.daemon.jobs)
        self.assertIn("context", self.daemon.jobs["interference-1"]["error"])

    def test_pending_action_queue_has_a_hard_limit(self):
        started = threading.Event()
        release = threading.Event()

        def fake_execute(job):
            with self.daemon.jobs_lock:
                job["status"] = "running"
                job["started_ms"] = agent_daemon.now_ms()
            started.set()
            self.assertTrue(release.wait(2.0))
            with self.daemon.jobs_lock:
                job["status"] = "done"
                job["finished_ms"] = agent_daemon.now_ms()
            job["event"].set()

        with mock.patch.object(agent_daemon, "MAX_PENDING_JOBS", 2), \
                mock.patch.object(self.daemon, "_run_job_serialized", side_effect=fake_execute):
            first = self.daemon._new_job("test", {})
            self.assertTrue(started.wait(1.0))
            second = self.daemon._new_job("test", {})
            with self.assertRaises(agent_daemon.AgentRequestError) as caught:
                self.daemon._new_job("test", {})
            self.assertEqual(caught.exception.kind, "action_queue_full")
            self.assertEqual(caught.exception.details["limit"], 2)
            release.set()
            self.assertTrue(first["event"].wait(2.0))
            self.assertTrue(second["event"].wait(2.0))

    def test_active_watcher_count_has_a_hard_limit(self):
        self.daemon.watchers = {"watch-1": mock.Mock(), "watch-2": mock.Mock()}
        with mock.patch.object(agent_daemon, "MAX_ACTIVE_WATCHERS", 2):
            with self.assertRaises(agent_daemon.AgentRequestError) as caught:
                self.daemon.watch_start({"region": [0, 0, 100, 100]})
        self.assertEqual(caught.exception.kind, "watcher_limit_reached")
        self.assertEqual(caught.exception.details["limit"], 2)

    def test_watcher_ttl_expires_and_removes_itself(self):
        pixels = np.zeros((10, 16), dtype=np.float32)
        with mock.patch.object(self.daemon, "capture_fingerprint_array", return_value=pixels), \
                mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(10, 20)), \
                mock.patch.object(agent_daemon.BASE.user32, "GetForegroundWindow", return_value=0):
            started = self.daemon.watch_start({
                "region": [0, 0, 100, 100],
                "interval": 0.03,
                "ttl_s": 0.06,
                "emit_every": 0,
            })
            watch_id = started["watch_id"]
            deadline = time.monotonic() + 1.0
            while watch_id in self.daemon.watchers and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertNotIn(watch_id, self.daemon.watchers)
        self.assertEqual(self.daemon.watchers_auto_removed, 1)
        events, _cursor = self.daemon.events.read(since=0)
        expired = [event for event in events if event.get("type") == "watch_expired"]
        self.assertEqual(len(expired), 1)
        self.assertEqual(expired[0]["watch_id"], watch_id)
        self.assertEqual(expired[0]["error"]["kind"], "watcher_expired")

    def test_status_reports_long_running_guardrails(self):
        with mock.patch.object(agent_daemon.BASE, "cursor_position", return_value=(10, 20)), \
                mock.patch.object(agent_daemon.BASE.user32, "GetForegroundWindow", return_value=0), \
                mock.patch.object(agent_daemon.BASE, "describe_window", return_value={"hwnd": 0}):
            status = self.daemon.status()
        self.assertEqual(status["job_queue"]["limit"], agent_daemon.MAX_PENDING_JOBS)
        self.assertEqual(
            status["job_retention"]["interference_retention"],
            "until_restart",
        )
        self.assertEqual(status["watcher_policy"]["max_active"], agent_daemon.MAX_ACTIVE_WATCHERS)
        self.assertIn("threads", status["runtime"])


if __name__ == "__main__":
    unittest.main()
