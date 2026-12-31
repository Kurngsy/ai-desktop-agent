import json
from io import BytesIO
import time
import unittest
from unittest import mock

from PIL import Image

from desktop_agent.bridge import ModelObservation
from mcp_server import DesktopMCPServer, DesktopMCPSession, TOOLS


class FakeState:
    def __init__(self):
        self.version = 0
        self.observe_calls = 0
        self.actions = []
        self.action_error = None
        self.rect = [0, 0, 1000, 800]
        self.motion = 0.0
        self.watch_seq = 0
        self.draft_revision = 4
        self.draft_acknowledged = 3
        self.draft_value = "先按滚动方法找"
        self.foreground = {"hwnd": 900, "title": "ChatGPT", "rect": [0, 0, 600, 800]}
        self.initializations = []
        self.restorations = []
        self.activations = []
        self.blockers = []


class FakeBridge:
    def __init__(self, state):
        self.state = state
        self.closed = False

    def connect(self):
        return self

    def close(self):
        self.closed = True

    def call(self, method, params=None):
        if method == "initialize_session":
            params = dict(params or {})
            self.state.initializations.append(params)
            if params.get("window_hwnd") is not None:
                hwnd = int(params["window_hwnd"])
            elif "target" in str(params.get("window_title_contains") or "").lower():
                hwnd = 42
            else:
                return {
                    "ok": False,
                    "error": {
                        "kind": "window_not_found",
                        "message": "window not found",
                    },
                }
            draft_pending = (
                bool(self.state.draft_value.strip())
                and self.state.draft_revision > self.state.draft_acknowledged
            )
            if not draft_pending and self.state.foreground.get("hwnd") != hwnd:
                self.state.foreground = {
                    "hwnd": hwnd,
                    "title": "Target",
                    "rect": list(self.state.rect),
                }
            return {
                "ok": True,
                "target": {"hwnd": hwnd, "title": "Target", "rect": list(self.state.rect)},
                "agent": {"hwnd": 900, "title": "ChatGPT"},
                "layout_before": {"kind": "right_half", "valid": True},
                "foreground_before": {
                    "role": "draft_pending" if draft_pending else "agent",
                    "hwnd": 900,
                    "title": "ChatGPT",
                },
                "foreground_after": {
                    "role": "target" if self.state.foreground.get("hwnd") == hwnd else "agent",
                    "hwnd": self.state.foreground.get("hwnd"),
                    "title": self.state.foreground.get("title"),
                },
                "focus": {
                    "ok": not draft_pending,
                    "focused": not draft_pending,
                    "deferred": draft_pending,
                    "method": None if draft_pending else "set_foreground",
                    "reason": "draft_intervention_pending" if draft_pending else None,
                },
                "blockers": list(self.state.blockers),
                "managed_blockers": [
                    {"hwnd": item["hwnd"], "title": item.get("title", "")}
                    for item in self.state.blockers
                    if item.get("status") == "minimized"
                ],
                "restoration_owner": "session_release_or_daemon_recovery",
            }
        if method == "restore_session":
            payload = dict(params or {})
            self.state.restorations.append(payload)
            return {
                "ok": True,
                "session_id": payload.get("session_id"),
                "reason": payload.get("reason"),
                "restored": len(self.state.blockers),
                "skipped": 0,
                "failed": 0,
                "windows": [],
            }
        if method == "activate_window":
            payload = dict(params or {})
            self.state.activations.append(payload)
            hwnd = int(payload.get("window_hwnd", 0))
            self.state.foreground = {
                "hwnd": hwnd,
                "title": "Target",
                "rect": list(self.state.rect),
            }
            return {"ok": True, "foreground": self.state.foreground}
        if method == "watch_start":
            return {"ok": True, "watch_id": "watch-mcp-1"}
        if method == "watch_status":
            return {
                "ok": True,
                "watcher": {
                    "target_window": {"rect": list(self.state.rect)},
                    "last": {
                        "seq": self.state.watch_seq,
                        "motion": self.state.motion,
                    },
                },
            }
        if method == "watch_stop":
            return {"ok": True, "stopped": True}
        if method == "window_status":
            return {
                "ok": True,
                "target": {"hwnd": 42, "rect": list(self.state.rect)},
                "foreground": dict(self.state.foreground),
            }
        if method == "status":
            return {"ok": True, "visual_world": {"scene_rev": self.state.watch_seq}}
        if method == "draft_status":
            return {
                "ok": True,
                "draft_monitor": self._draft_status(),
            }
        if method == "acknowledge_draft":
            revision = int((params or {}).get("revision", -1))
            if revision < 0 or revision > self.state.draft_revision:
                return {
                    "ok": False,
                    "error": {
                        "kind": "invalid_draft_revision",
                        "message": "draft revision does not exist",
                    },
                }
            self.state.draft_acknowledged = max(
                self.state.draft_acknowledged, revision
            )
            return {
                "ok": True,
                "acknowledged_revision": self.state.draft_acknowledged,
                "current_revision": self.state.draft_revision,
                "draft_monitor": self._draft_status(),
            }
        if method == "action":
            if self.state.action_error is not None:
                return {
                    "ok": False,
                    "error": dict(self.state.action_error),
                }
            self.state.version += 1
            self.state.watch_seq += 1
            self.state.motion = 2.0
            self.state.actions.append(dict(params or {}))
            return {
                "ok": True,
                "result": {
                    "post_observation": {
                        "foreground": {"rect": list(self.state.rect)}
                    }
                },
            }
        return {"ok": True}

    def _draft_status(self):
        pending = (
            bool(self.state.draft_value.strip())
            and self.state.draft_revision > self.state.draft_acknowledged
        )
        return {
            "enabled": True,
            "running": True,
            "revision": self.state.draft_revision,
            "acknowledged_revision": self.state.draft_acknowledged,
            "pending_intervention": pending,
            "current": {
                "revision": self.state.draft_revision,
                "value": self.state.draft_value,
                "length": len(self.state.draft_value),
                "focused": True,
                "truncated": False,
            },
            "samples": 99,
        }

    def observe(self, method="snapshot", params=None):
        self.state.observe_calls += 1
        version = self.state.version
        metadata = {
            "ok": True,
            "request_id": "req-%d" % version,
            "snapshot": {
                "captured_ms": 1000 + version,
                "target_window": {"hwnd": 42, "title": "Target", "rect": list(self.state.rect)},
                "window_rect": list(self.state.rect),
                "foreground": {"hwnd": 42, "title": "Target", "rect": list(self.state.rect), "foreground": True},
                "cursor": {"x": 1, "y": 2, "space": "screen_px"},
                "observation": {
                    "coverage": {"image": True},
                    "missing": [],
                    "occlusion": {"masked": False},
                    "sources": {
                        "uia": {"status": "empty", "element_count": 0, "cached": False, "age_ms": 0, "latency_ms": 1},
                        "ocr": {"status": "ok", "language": "zh-Hans-CN", "line_count": 0, "cached": False, "age_ms": 0, "latency_ms": 1, "lines": []},
                    }
                },
            },
            "timings_ms": {"rpc_total_ms": 1.0},
        }
        images = [{"mime_type": "image/jpeg", "data": bytes([version, 1, 2, 3])}]
        return ModelObservation(metadata, images)


class DeferredBridge(FakeBridge):
    def __init__(self, state):
        super().__init__(state)
        self.enrichment_polls = 0

    def observe(self, method="snapshot", params=None):
        self.state.observe_calls += 1
        metadata = {
            "ok": True,
            "snapshot": {
                "captured_ms": 2000,
                "target_window": {"hwnd": 42, "title": "Target", "rect": [0, 0, 1000, 800]},
                "window_rect": [0, 0, 1000, 800],
                "foreground": {"hwnd": 42, "title": "Target", "rect": [0, 0, 1000, 800], "foreground": True},
                "cursor": {"x": 1, "y": 2, "space": "screen_px"},
                "observation": {
                    "observation_id": "frame-1",
                    "enrichment_pending": True,
                    "enrichment_complete": False,
                    "coverage": {"image": True, "uia_nodes": 0, "ocr_lines": 0},
                    "missing": ["semantic_tree", "text_boxes"],
                    "occlusion": {"masked": False},
                    "sources": {
                        "uia": {"status": "pending", "element_count": 0, "cached": False},
                        "ocr": {"status": "pending", "line_count": 0, "cached": False, "lines": []},
                    },
                },
            },
        }
        return ModelObservation(metadata, [{"mime_type": "image/jpeg", "data": b"base-image"}])

    def call(self, method, params=None):
        if method == "snapshot" and (params or {}).get("observation_id"):
            self.enrichment_polls += 1
            return {
                "ok": True,
                "snapshot": {"observation": {
                    "enrichment_pending": False,
                    "enrichment_complete": True,
                    "coverage": {"image": True, "uia_nodes": 0, "ocr_lines": 1},
                    "missing": [],
                    "sources": {
                        "uia": {"status": "empty", "element_count": 0, "cached": False},
                        "ocr": {"status": "ok", "line_count": 1, "cached": False, "lines": [{"text": "OK", "bbox": [1, 1, 10, 10]}]},
                    },
                    "timings_ms": {"deferred_enrichment_ms": 12.0},
                }},
            }
        return super().call(method, params)


class MCPServerTests(unittest.TestCase):
    def setUp(self):
        self.state = FakeState()
        self.notifications = []
        self.server = DesktopMCPServer(bridge_factory=lambda: FakeBridge(self.state))
        self.server.session.notify = lambda method, params: self.notifications.append((method, params))

    def tearDown(self):
        self.server.session.release()

    def rpc(self, request_id, method, params=None):
        return self.server.process({
            "jsonrpc": "2.0", "id": request_id, "method": method,
            "params": params or {},
        })

    def test_initialize_and_tools_list_expose_native_session_tools(self):
        initialized = self.rpc(1, "initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        })
        listed = self.rpc(2, "tools/list")
        self.assertEqual(initialized["result"]["serverInfo"]["name"], "ai-desktop-agent")
        self.assertIn(
            "Honor an explicitly requested interaction method",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "desktop_acknowledge_draft",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "Default to quiet execution until completion",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "never claim completion from input dispatch alone",
            initialized["result"]["instructions"].lower(),
        )
        self.assertIn(
            "never query windows through a shell first",
            initialized["result"]["instructions"],
        )
        names = [item["name"] for item in listed["result"]["tools"]]
        self.assertEqual(names, [item["name"] for item in TOOLS])
        self.assertIn("desktop_observe", names)
        self.assertIn("desktop_acknowledge_draft", names)

    def test_image_diff_reports_only_material_changed_region(self):
        before = Image.new("RGB", (200, 120), "white")
        after = before.copy()
        for x in range(40, 80):
            for y in range(30, 55):
                after.putpixel((x, y), (0, 0, 0))
        first = BytesIO(); before.save(first, format="PNG")
        second = BytesIO(); after.save(second, format="PNG")
        result = DesktopMCPSession._image_diff_bbox(first.getvalue(), second.getvalue())
        self.assertIsNotNone(result)
        x, y, width, height = result["bbox"]
        self.assertLessEqual(x, 40)
        self.assertLessEqual(y, 30)
        self.assertGreaterEqual(x + width, 80)
        self.assertGreaterEqual(y + height, 55)
        self.assertLess(width, 100)
        self.assertLess(height, 70)

    def test_two_phase_observe_returns_base_then_enriches_same_frame_without_duplicate_image(self):
        bridge = DeferredBridge(self.state)
        session = DesktopMCPSession(bridge_factory=lambda: bridge)
        session.session_id = "session-test"
        session.foreground = bridge
        session.background = bridge
        session.target_hwnd = 42
        try:
            session._refresh(bridge, "session_start")
            with session.lock:
                self.assertEqual(session.base_revision, 1)
                self.assertEqual(session.enrichment_revision, 0)
                self.assertTrue(session.enrichment_polling)
                pending = session.latest.metadata["snapshot"]["observation"]
                self.assertTrue(pending["enrichment_pending"])
            changed, complete = session._poll_enrichment(bridge)
            self.assertTrue(changed)
            self.assertTrue(complete)
            metadata, images = session.observe({"since_revision": 1, "image_mode": "auto"})
            self.assertEqual(images, [])
            self.assertEqual(metadata["session"]["base_revision"], 1)
            self.assertEqual(metadata["session"]["enrichment_revision"], 1)
            self.assertTrue(metadata["session"]["newer_than_requested"])
            self.assertFalse(metadata["snapshot"]["observation"]["enrichment_pending"])
            self.assertEqual(bridge.enrichment_polls, 1)
        finally:
            session.release()

    def test_session_observation_returns_native_image_content(self):
        started = self.rpc(1, "tools/call", {
            "name": "desktop_session",
            "arguments": {"window_hwnd": 42},
        })
        observed = self.rpc(2, "tools/call", {
            "name": "desktop_observe",
            "arguments": {"since_revision": 0},
        })
        start_text = started["result"]["content"][0]["text"]
        self.assertIn("desktop-session", start_text)
        content = observed["result"]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image")
        self.assertEqual(content[1]["mimeType"], "image/jpeg")
        self.assertEqual(content[1]["data"], "AAECAw==")
        metadata = json.loads(content[0]["text"])
        self.assertTrue(metadata["draft_monitor"]["available"])
        self.assertEqual(
            metadata["draft_monitor"]["current"]["value"],
            "先按滚动方法找",
        )
        self.assertTrue(metadata["draft_monitor"]["pending_intervention"])
        self.assertNotIn("samples", metadata["draft_monitor"])

    def test_unacknowledged_draft_is_visible_and_can_be_acknowledged_by_revision(self):
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        status = json.loads(self.rpc(2, "tools/call", {
            "name": "desktop_observe", "arguments": {"include_image": False},
        })["result"]["content"][0]["text"])
        revision = status["draft_monitor"]["revision"]
        self.assertTrue(status["draft_monitor"]["pending_intervention"])

        acknowledged = self.rpc(3, "tools/call", {
            "name": "desktop_acknowledge_draft",
            "arguments": {"revision": revision},
        })
        payload = json.loads(acknowledged["result"]["content"][0]["text"])
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["acknowledged_revision"], revision)
        self.assertFalse(payload["draft_monitor"]["pending_intervention"])
        cached = json.loads(self.rpc(4, "tools/call", {
            "name": "desktop_observe", "arguments": {"include_image": False},
        })["result"]["content"][0]["text"])
        self.assertFalse(cached["draft_monitor"]["pending_intervention"])
        self.assertEqual(cached["draft_monitor"]["acknowledged_revision"], revision)

        self.state.draft_revision = revision + 1
        self.state.draft_value = "不要改成搜索"
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            with self.server.session.lock:
                latest = self.server.session.latest
                draft = (
                    latest.metadata.get("draft_monitor", {})
                    if latest is not None else {}
                )
                if draft.get("revision") == revision + 1:
                    break
            time.sleep(0.03)
        status = json.loads(self.rpc(5, "tools/call", {
            "name": "desktop_observe", "arguments": {"include_image": False},
        })["result"]["content"][0]["text"])
        self.assertEqual(
            status["draft_monitor"]["current"]["value"],
            "不要改成搜索",
        )
        self.assertTrue(status["draft_monitor"]["pending_intervention"])
        self.assertTrue(any(
            method == "notifications/message"
            and params["data"].get("type") == "desktop_draft"
            for method, params in self.notifications
        ))

    def test_draft_intervention_error_keeps_its_structured_kind(self):
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        self.state.action_error = {
            "kind": "draft_intervention",
            "message": "latest unsent draft changed during during_scroll",
            "hint": "Read the draft and acknowledge it only after incorporating it.",
        }
        result = self.rpc(2, "tools/call", {
            "name": "desktop_act",
            "arguments": {"op": "scroll", "params": {"steps": -2}},
        })
        self.assertTrue(result["result"]["isError"])
        payload = json.loads(result["result"]["content"][0]["text"])
        self.assertEqual(payload["kind"], "draft_intervention")
        self.assertIn("Read the draft", payload["hint"])

    def test_action_returns_without_stability_wait_and_background_advances_revision(self):
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        acted = self.rpc(2, "tools/call", {
            "name": "desktop_act",
            "arguments": {"op": "scroll", "params": {"steps": -2}},
        })
        payload = json.loads(acted["result"]["content"][0]["text"])
        self.assertTrue(payload["input_dispatched"])
        self.assertEqual(payload["before_revision"], 1)
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            with self.server.session.lock:
                if self.server.session.revision >= 2 and not self.server.session.pending_actions:
                    break
            time.sleep(0.03)
        observed = self.rpc(3, "tools/call", {
            "name": "desktop_observe",
            "arguments": {"since_revision": 1},
        })
        metadata = json.loads(observed["result"]["content"][0]["text"])
        self.assertGreaterEqual(metadata["session"]["revision"], 2)
        self.assertTrue(metadata["session"]["newer_than_requested"])
        self.assertTrue(any(
            method == "notifications/message" and params["data"].get("type") == "desktop_action_observed"
            for method, params in self.notifications
        ))

    def test_sequence_dispatches_all_actions_without_waiting_for_each_frame(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        result = self.rpc(2, "tools/call", {
            "name": "desktop_sequence",
            "arguments": {"actions": [
                {"op": "move", "params": {"x": 10, "y": 20}},
                {"op": "scroll", "params": {"steps": -2}},
            ]},
        })
        payload = json.loads(result["result"]["content"][0]["text"])
        self.assertEqual([item["op"] for item in payload["actions"]], ["move", "scroll"])
        self.assertEqual(len(self.state.actions), 2)
        self.assertEqual(self.state.actions[0]["window_hwnd"], 42)

    def test_observe_since_current_revision_omits_duplicate_image(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        observed = self.rpc(2, "tools/call", {
            "name": "desktop_observe",
            "arguments": {"since_revision": 1, "image_mode": "auto"},
        })
        content = observed["result"]["content"]
        metadata = json.loads(content[0]["text"])
        self.assertTrue(metadata["session"]["unchanged"])
        self.assertEqual(metadata["image"]["mode"], "none")
        self.assertEqual([item["type"] for item in content], ["text"])
        self.assertEqual(self.state.observe_calls, 1)

    def test_idle_background_uses_light_checks_not_full_snapshots(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        time.sleep(0.85)
        with self.server.session.lock:
            stats = dict(self.server.session.stats)
            watcher = self.server.session.watcher_id
        self.assertEqual(self.state.observe_calls, 1)
        self.assertGreaterEqual(stats["light_checks"], 1)
        self.assertEqual(stats["background_full_observations"], 0)
        self.assertEqual(watcher, "watch-mcp-1")

    def test_changed_geometry_rejects_stale_absolute_coordinates_until_observed(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        self.state.rect = [0, 0, 900, 800]
        rejected = self.rpc(2, "tools/call", {
            "name": "desktop_act",
            "arguments": {"op": "click", "params": {"x": 10, "y": 20}},
        })
        self.assertTrue(rejected["result"]["isError"])
        payload = json.loads(rejected["result"]["content"][0]["text"])
        self.assertEqual(payload["kind"], "stale_coordinates")
        self.assertEqual(self.state.actions, [])
        refreshed = self.rpc(3, "tools/call", {
            "name": "desktop_observe", "arguments": {"image_mode": "none"},
        })
        self.assertFalse(refreshed["result"]["isError"])
        allowed = self.rpc(4, "tools/call", {
            "name": "desktop_act",
            "arguments": {"op": "click", "params": {"fx": 0.2, "fy": 0.2}},
        })
        self.assertFalse(allowed["result"]["isError"])

    def test_idle_lease_stops_background_observer(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.state.blockers = [{
            "hwnd": 77,
            "title": "Overlapping popup",
            "status": "minimized",
        }]
        with mock.patch("desktop_agent.mcp_session.IDLE_LEASE_S", 0.1):
            self.server.session.start({"window_hwnd": 42})
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                with self.server.session.lock:
                    if self.server.session.background_sleeping:
                        break
                time.sleep(0.03)
            with self.server.session.lock:
                self.assertTrue(self.server.session.background_sleeping)
                self.assertIsNone(self.server.session.watcher_id)
            self.assertEqual(self.state.restorations[-1]["reason"], "idle_expiration")

    def test_sequence_aborts_before_next_action_when_draft_arrives(self):
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        result = self.rpc(2, "tools/call", {
            "name": "desktop_sequence",
            "arguments": {"actions": [
                {"op": "scroll", "params": {"steps": -1}},
                {"op": "scroll", "params": {"steps": -1}},
            ]},
        })
        payload = json.loads(result["result"]["content"][0]["text"])
        self.assertTrue(payload["aborted"])
        self.assertEqual(len(self.state.actions), 0)

    def test_session_initializes_by_title_and_restores_minimized_blockers(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.state.blockers = [{
            "hwnd": 77,
            "title": "Overlapping popup",
            "status": "minimized",
            "overlap_ratio": 0.25,
            "covers_target_centre": False,
        }]
        started = self.rpc(1, "tools/call", {
            "name": "desktop_session",
            "arguments": {"window_title_contains": "Target"},
        })
        payload = json.loads(started["result"]["content"][0]["text"])
        self.assertEqual(payload["window_hwnd"], 42)
        initialization = payload["initialization"]
        self.assertEqual(initialization["target"]["hwnd"], 42)
        self.assertEqual(initialization["focus"]["method"], "set_foreground")
        self.assertEqual(
            initialization["managed_blockers"],
            [{"hwnd": 77, "title": "Overlapping popup"}],
        )
        self.assertEqual(
            self.state.initializations[-1]["window_title_contains"],
            "Target",
        )

        released = self.rpc(2, "tools/call", {
            "name": "desktop_release", "arguments": {},
        })
        summary = json.loads(released["result"]["content"][0]["text"])
        self.assertEqual(summary["restoration"]["reason"], "release")
        self.assertEqual(summary["restoration"]["restored"], 1)
        self.assertEqual(self.state.restorations[-1]["reason"], "release")

    def test_native_action_delegates_foreground_ownership_to_daemon(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        self.state.foreground = {
            "hwnd": 900,
            "title": "ChatGPT",
            "rect": [0, 0, 600, 800],
        }
        acted = self.rpc(2, "tools/call", {
            "name": "desktop_act",
            "arguments": {
                "op": "scroll",
                "params": {
                    "steps": -2,
                    "allow_foreground_takeover": True,
                },
            },
        })
        payload = json.loads(acted["result"]["content"][0]["text"])
        self.assertTrue(payload["input_dispatched"])
        self.assertNotIn("foreground_recovery", payload)
        self.assertEqual(self.state.activations, [])
        self.assertTrue(self.state.actions[-1]["session_id"].startswith("desktop-session-"))

    def test_external_foreground_is_not_stolen_during_action_recovery(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        self.state.foreground = {
            "hwnd": 800,
            "title": "User editor",
            "rect": [0, 0, 600, 800],
        }
        acted = self.rpc(2, "tools/call", {
            "name": "desktop_act",
            "arguments": {"op": "scroll", "params": {"steps": -2}},
        })
        payload = json.loads(acted["result"]["content"][0]["text"])
        self.assertNotIn("foreground_recovery", payload)
        self.assertEqual(self.state.activations, [])


if __name__ == "__main__":
    unittest.main()
