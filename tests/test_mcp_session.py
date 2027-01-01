import json
from io import BytesIO, StringIO
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from PIL import Image

from desktop_agent.bridge import ModelObservation
from desktop_agent.errors import AgentRequestError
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
        self.observe_params = []
        self.action_window_telemetry = None
        self.action_record_id = "ar-1"
        self.skill_calls = []
        self.skill_status_calls = 0
        self.record_calls = []


class FakeBridge:
    def __init__(self, state):
        self.state = state
        self.closed = False

    def connect(self):
        return self

    def close(self):
        self.closed = True

    def call(self, method, params=None):
        if method in (
            "record_history", "motion_record_create", "motion_record_run",
            "motion_record_get", "motion_record_list", "motion_record_delete",
        ):
            payload = dict(params or {})
            self.state.record_calls.append((method, payload))
            if method == "record_history":
                return {"ok": True, "count": 2, "retained": 2, "actions": [
                    {"record_id": "ar-1", "op": "move", "params": {"op": "move", "x": 10, "y": 20}},
                    {"record_id": "ar-2", "op": "drag", "params": {"op": "drag", "x1": 30, "y1": 40, "x2": 80, "y2": 90}},
                ]}
            if method == "motion_record_create":
                return {"ok": True, "block": {"name": payload.get("name"), "action_count": 2}}
            if method == "motion_record_run":
                return {"ok": True, "run_id": "mr-1", "input_mode": "direct", "executed_count": 2}
            if method == "motion_record_list":
                return {"ok": True, "count": 1, "blocks": [{"name": "stroke"}]}
            if method == "motion_record_get":
                return {"ok": True, "block": {"name": payload.get("name")}}
            if method == "motion_record_delete":
                return {"ok": True, "deleted": True, "name": payload.get("name")}
        if method.startswith("visual_skill_"):
            payload = dict(params or {})
            self.state.skill_calls.append((method, payload))
            if method == "visual_skill_define":
                return {"ok": True, "skill": {"name": payload.get("name"), "steps": payload.get("steps")}}
            if method == "visual_skill_run":
                return {"ok": True, "run": {"run_id": "run-1", "status": "running"}}
            if method == "visual_skill_status":
                self.state.skill_status_calls += 1
                return {
                    "ok": True,
                    "run": {
                        "run_id": payload.get("run_id"),
                        "status": "running" if self.state.skill_status_calls == 1 else "completed",
                        "verification": {"status": "unverified", "level": 2},
                    },
                }
            if method == "visual_skill_list":
                return {"ok": True, "skills": [{"name": "paint-strokes"}], "count": 1}
            if method == "visual_skill_get":
                return {"ok": True, "skill": {"name": payload.get("name")}}
            if method == "visual_skill_delete":
                return {"ok": True, "deleted": payload.get("name")}
            if method == "visual_skill_stop":
                return {"ok": True, "stopped_run": {"run_id": payload.get("run_id")}}
            if method == "visual_skill_receipts":
                return {"ok": True, "receipt": {"run_id": payload.get("run_id")}}
            return {"ok": True}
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
                    "action_record_id": self.state.action_record_id,
                    "window_telemetry": dict(self.state.action_window_telemetry or {}),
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
        params = dict(params or {})
        self.state.observe_params.append(params)
        version = self.state.version
        requested_region = params.get("region")
        target_rect = list(self.state.rect)
        if requested_region:
            source_width = int(requested_region[2])
            source_height = int(requested_region[3])
            physical_region = [
                int(target_rect[0]) + int(requested_region[0]),
                int(target_rect[1]) + int(requested_region[1]),
                source_width,
                source_height,
            ]
        else:
            source_width = int(target_rect[2] - target_rect[0])
            source_height = int(target_rect[3] - target_rect[1])
            physical_region = list(target_rect)
        max_width = int(params.get("max_width", source_width) or source_width)
        image_width = min(source_width, max_width)
        image_height = max(1, int(round(source_height * image_width / float(max(1, source_width)))))
        metadata = {
            "ok": True,
            "request_id": "req-%d" % version,
            "snapshot": {
                "captured_ms": 1000 + version,
                "target_window": {"hwnd": 42, "title": "Target", "rect": list(target_rect)},
                "window_rect": list(target_rect),
                "region": physical_region,
                "source_width": source_width,
                "source_height": source_height,
                "image_width": image_width,
                "image_height": image_height,
                "foreground": {"hwnd": 42, "title": "Target", "rect": list(target_rect), "foreground": True},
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
        self.assertIn(
            "image_mode=detail",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "input_routing",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "desktop_skill",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "desktop_record",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "desktop_release",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "unfinished IME/composition fragment",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "type a concise question directly into the same draft box",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "wrapped in square brackets",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "total scheduled span is capped at 30 seconds",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "compact dispatch summary, not per-action logs",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "set pace_ms (0..1000) when the target drops fast input",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "readback.expect_color",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "closed-loop observe-act-collect-reassess cycles",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "desktop_record supports retroactive capture",
            initialized["result"]["instructions"],
        )
        self.assertIn(
            "sparse, arbitrary subset of meaningful record_ids",
            initialized["result"]["instructions"],
        )
        self.assertNotIn("Never send or edit", initialized["result"]["instructions"])
        names = [item["name"] for item in listed["result"]["tools"]]
        self.assertEqual(names, [item["name"] for item in TOOLS])
        self.assertIn("desktop_observe", names)
        self.assertIn("desktop_acknowledge_draft", names)
        self.assertIn("desktop_skill", names)
        self.assertIn("desktop_record", names)
        acknowledge = next(item for item in TOOLS if item["name"] == "desktop_acknowledge_draft")
        self.assertIn("re-observe first", acknowledge["description"])
        observe = next(item for item in TOOLS if item["name"] == "desktop_observe")
        self.assertIn("transient IME/composition fragments", observe["description"])
        self.assertIn("continuous monitor across actions", observe["description"])
        self.assertIn("closed-loop observe-act-collect-reassess", observe["description"])
        release = next(item for item in TOOLS if item["name"] == "desktop_release")
        self.assertIn("clear observation series", release["description"])
        record = next(item for item in TOOLS if item["name"] == "desktop_record")
        self.assertIn("Supports retroactive capture", record["description"])
        self.assertIn("arbitrary sparse, non-contiguous subset", record["description"])
        sequence = next(item for item in TOOLS if item["name"] == "desktop_sequence")
        self.assertIn("compact dispatch summary", sequence["description"])
        self.assertIn("pace_ms", sequence["description"])
        act = next(item for item in TOOLS if item["name"] == "desktop_act")
        self.assertIn(
            "expect_color",
            act["inputSchema"]["properties"]["readback"]["properties"],
        )

    def test_prism_switch_hides_and_gates_tools_while_mcp_stays_registered(self):
        with tempfile.TemporaryDirectory() as temporary:
            access_file = Path(temporary) / "desktop-control-access.json"
            server = DesktopMCPServer(
                bridge_factory=lambda: FakeBridge(self.state),
                access_file=access_file,
            )
            try:
                access_file.write_text(json.dumps({
                    "managedBy": "codex-prism",
                    "prismRunning": True,
                    "enabled": False,
                }), encoding="utf-8")
                initialized = server.process({
                    "jsonrpc": "2.0", "id": 0, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05"},
                })
                self.assertTrue(initialized["result"]["capabilities"]["tools"]["listChanged"])
                self.assertIn("switch is OFF", initialized["result"]["instructions"])
                self.assertIn("Do not call or probe", initialized["result"]["instructions"])
                listed = server.process({
                    "jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {},
                })
                self.assertEqual(listed["result"]["tools"], [])
                blocked = server.process({
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {
                        "name": "desktop_session",
                        "arguments": {"window_hwnd": 123},
                    },
                })
                self.assertTrue(blocked["result"]["isError"])
                payload = json.loads(blocked["result"]["content"][0]["text"])
                self.assertEqual(payload["kind"], "desktop_control_disabled")

                access_file.write_text(json.dumps({
                    "managedBy": "codex-prism",
                    "prismRunning": True,
                    "enabled": True,
                }), encoding="utf-8")
                listed = server.process({
                    "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {},
                })
                self.assertEqual(
                    [item["name"] for item in listed["result"]["tools"]],
                    [item["name"] for item in TOOLS],
                )
                started = server.process({
                    "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {
                        "name": "desktop_session",
                        "arguments": {"window_hwnd": 123},
                    },
                })
                self.assertFalse(started["result"]["isError"])

                server.session.release()
                access_file.unlink()
                listed = server.process({
                    "jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {},
                })
                self.assertEqual(listed["result"]["tools"], [])
                closed = server.process({
                    "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                    "params": {"name": "desktop_observe", "arguments": {}},
                })
                self.assertTrue(closed["result"]["isError"])
                self.assertEqual(
                    json.loads(closed["result"]["content"][0]["text"])["kind"],
                    "desktop_control_disabled",
                )
            finally:
                server.session.release()

    def test_access_watcher_announces_live_tool_list_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            access_file = Path(temporary) / "desktop-control-access.json"
            access_file.write_text(json.dumps({
                "managedBy": "codex-prism",
                "prismRunning": True,
                "enabled": False,
            }), encoding="utf-8")
            output = StringIO()
            server = DesktopMCPServer(
                bridge_factory=lambda: FakeBridge(self.state),
                output=output,
                access_file=access_file,
            )
            watcher = threading.Thread(target=server.watch_access, daemon=True)
            watcher.start()
            try:
                self.assertTrue(server.access_watcher_started.wait(1.0))
                access_file.write_text(json.dumps({
                    "managedBy": "codex-prism",
                    "prismRunning": True,
                    "enabled": True,
                }), encoding="utf-8")
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if "notifications/tools/list_changed" in output.getvalue():
                        break
                    time.sleep(0.05)
                self.assertIn("notifications/tools/list_changed", output.getvalue())
                access_file.write_text(json.dumps({
                    "managedBy": "codex-prism",
                    "prismRunning": True,
                    "enabled": False,
                }), encoding="utf-8")
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if output.getvalue().count("notifications/tools/list_changed") >= 2:
                        break
                    time.sleep(0.05)
                self.assertGreaterEqual(
                    output.getvalue().count("notifications/tools/list_changed"),
                    2,
                )
            finally:
                server.stop_event.set()
                watcher.join(timeout=1.0)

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

    def test_observe_series_releases_input_path_after_first_frame(self):
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        before_observes = self.state.observe_calls
        before_details = self.server.session.stats["detail_observations"]
        observed = self.rpc(2, "tools/call", {
            "name": "desktop_observe",
            "arguments": {
                "count": 3,
                "interval_ms": 200,
                "image_mode": "detail",
                "max_width": 800,
            },
        })
        content = observed["result"]["content"]
        self.assertEqual([item["type"] for item in content], ["text", "image"])
        payload = json.loads(content[0]["text"])
        self.assertTrue(payload["ok"])
        series_id = payload["series_id"]
        self.assertEqual(payload["requested_count"], 3)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["remaining"], 2)
        self.assertFalse(payload["complete"])
        self.assertEqual(payload["interval_ms"], 200.0)
        self.assertEqual(payload["image_count"], 1)
        self.assertEqual([item["sample_index"] for item in payload["observations"]], [0])
        self.assertEqual([item["image_indices"] for item in payload["observations"]], [[0]])

        acted = self.rpc(3, "tools/call", {
            "name": "desktop_act",
            "arguments": {"op": "click", "params": {"x": 10, "y": 20}},
        })
        acted_payload = json.loads(acted["result"]["content"][0]["text"])
        self.assertTrue(acted_payload["input_dispatched"])
        self.assertEqual(len(self.state.actions), 1)

        deadline = time.monotonic() + 2.0
        collected = None
        while time.monotonic() < deadline:
            fetched = self.rpc(4, "tools/call", {
                "name": "desktop_observe",
                "arguments": {"series_id": series_id},
            })
            collected_content = fetched["result"]["content"]
            collected = json.loads(collected_content[0]["text"])
            if collected["complete"] and collected["count"] == 3:
                break
            time.sleep(0.03)
        self.assertIsNotNone(collected)
        self.assertTrue(collected["complete"])
        self.assertEqual(collected["requested_count"], 3)
        self.assertEqual(collected["count"], 3)
        self.assertEqual(collected["remaining"], 0)
        self.assertEqual(collected["image_count"], 3)
        self.assertEqual([item["sample_index"] for item in collected["observations"]], [0, 1, 2])
        self.assertEqual([item["image_indices"] for item in collected["observations"]], [[0], [1], [2]])
        offsets = [item["offset_ms"] for item in collected["observations"]]
        self.assertEqual(offsets, sorted(offsets))
        self.assertGreaterEqual(offsets[-1], 350.0)
        self.assertEqual([item["type"] for item in collected_content], ["text", "image", "image", "image"])
        self.assertEqual(content[1]["data"], "AAECAw==")
        self.assertEqual(collected_content[1]["data"], "AAECAw==")
        self.assertEqual(collected_content[-1]["data"], "AQECAw==")
        elapsed_at_completion = collected["elapsed_ms"]
        time.sleep(0.1)
        again = self.rpc(5, "tools/call", {
            "name": "desktop_observe",
            "arguments": {"series_id": series_id},
        })
        self.assertEqual(
            json.loads(again["result"]["content"][0]["text"])["elapsed_ms"],
            elapsed_at_completion,
        )
        self.assertGreaterEqual(self.state.observe_calls, before_observes + 3)
        self.assertEqual(
            self.server.session.stats["detail_observations"],
            before_details + 3,
        )
        self.assertTrue(all("count" not in item and "interval_ms" not in item for item in self.state.observe_params[-3:]))

    def test_release_stops_active_background_observation_series(self):
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        started = self.rpc(2, "tools/call", {
            "name": "desktop_observe",
            "arguments": {"count": 3, "interval_ms": 500, "image_mode": "detail"},
        })
        payload = json.loads(started["result"]["content"][0]["text"])
        self.assertFalse(payload["complete"])
        with self.server.session.lock:
            threads = list(self.server.session.observation_series_threads)
        self.assertTrue(any(thread.is_alive() for thread in threads))
        before = time.monotonic()
        self.server.session.release()
        self.assertLess(time.monotonic() - before, 1.5)
        self.assertEqual(self.server.session.observation_series, {})
        self.assertFalse(any(thread.is_alive() for thread in threads))

    def test_observation_series_marks_revoked_access_as_cancelled(self):
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        first, _images = self.server.session.observe({
            "count": 3,
            "interval_ms": 500,
            "image_mode": "detail",
        })
        series_id = first["series_id"]
        self.server.session.access_check = lambda: False
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with self.server.session.lock:
                series = self.server.session.observation_series[series_id]
                if series["complete"]:
                    break
            time.sleep(0.02)
        view, _images = self.server.session.observe({"series_id": series_id})
        self.assertTrue(view["complete"])
        self.assertTrue(view["cancelled"])
        self.assertEqual(view["count"], 1)
        self.assertEqual(view["remaining"], 2)

    def test_observe_series_rejects_invalid_count_interval_and_total_budget(self):
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        before_details = self.server.session.stats["detail_observations"]
        invalid = (
            {"count": 0},
            {"count": 9},
            {"count": True},
            {"count": 2, "interval_ms": -1},
            {"count": 2, "interval_ms": 5001},
            {"count": 2, "interval_ms": True},
            {"count": 8, "interval_ms": 5000},
        )
        for index, arguments in enumerate(invalid):
            result = self.rpc(10 + index, "tools/call", {
                "name": "desktop_observe", "arguments": dict(arguments),
            })
            self.assertTrue(result["result"]["isError"])
            payload = json.loads(result["result"]["content"][0]["text"])
            self.assertEqual(payload["kind"], "invalid_observation_options")
        self.assertEqual(
            self.server.session.stats["detail_observations"],
            before_details,
        )
        self.assertEqual(self.state.actions, [])
        missing = self.rpc(99, "tools/call", {
            "name": "desktop_observe",
            "arguments": {"series_id": "obs-series-missing"},
        })
        self.assertTrue(missing["result"]["isError"])
        missing_payload = json.loads(missing["result"]["content"][0]["text"])
        self.assertEqual(missing_payload["kind"], "observation_series_not_found")

    def test_detail_observation_uses_fresh_per_call_width_quality_and_region(self):
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        before_revision = self.server.session.revision
        observed = self.rpc(2, "tools/call", {
            "name": "desktop_observe",
            "arguments": {
                "image_mode": "detail",
                "max_width": 1800,
                "quality": 88,
                "region": [100, 50, 400, 220],
            },
        })
        content = observed["result"]["content"]
        metadata = json.loads(content[0]["text"])
        self.assertEqual(content[1]["type"], "image")
        image = metadata["image"]
        self.assertEqual(image["mode"], "detail")
        self.assertTrue(image["fresh"])
        self.assertEqual(image["requested_max_width"], 1800)
        self.assertEqual(image["quality"], 88)
        self.assertEqual(image["requested_region"], [100, 50, 400, 220])
        self.assertEqual(image["width"], 400)
        self.assertEqual(image["source_width"], 400)
        params = self.state.observe_params[-1]
        self.assertEqual(params["max_width"], 1800)
        self.assertEqual(params["quality"], 88)
        self.assertEqual(params["region"], [100, 50, 400, 220])
        self.assertFalse(params["defer_enrichment"])
        self.assertEqual(self.server.session.revision, before_revision)
        self.assertEqual(self.server.session.stats["detail_observations"], 1)

    def test_detail_defaults_are_high_resolution_and_options_apply_only_to_that_call(self):
        self.rpc(1, "tools/call", {
            "name": "desktop_session",
            "arguments": {"window_hwnd": 42, "max_width": 700, "quality": 45},
        })
        observed = self.rpc(2, "tools/call", {
            "name": "desktop_observe", "arguments": {"image_mode": "detail"},
        })
        metadata = json.loads(observed["result"]["content"][0]["text"])
        self.assertEqual(metadata["image"]["requested_max_width"], 2000)
        self.assertEqual(metadata["image"]["quality"], 85)
        self.assertIsNone(metadata["image"]["requested_region"])
        self.assertEqual(self.state.observe_params[-1]["max_width"], 2000)
        self.assertEqual(self.state.observe_params[-1]["quality"], 85)
        self.assertEqual(self.server.session.max_width, 700)
        self.assertEqual(self.server.session.quality, 45)

    def test_detail_observation_rejects_invalid_region_and_quality(self):
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        for arguments in (
            {"image_mode": "detail", "region": [0, 0, 0, 10]},
            {"image_mode": "detail", "quality": 5},
            {"image_mode": "detail", "max_width": 9000},
        ):
            result = self.rpc(3, "tools/call", {
                "name": "desktop_observe", "arguments": arguments,
            })
            self.assertTrue(result["result"]["isError"])
            payload = json.loads(result["result"]["content"][0]["text"])
            self.assertEqual(payload["kind"], "invalid_observation_options")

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
        self.assertEqual(payload["action_count"], 2)
        self.assertEqual(payload["dispatched_count"], 2)
        self.assertFalse(payload["aborted"])
        self.assertNotIn("actions", payload)
        self.assertEqual(len(self.state.actions), 2)
        self.assertEqual(self.state.actions[0]["window_hwnd"], 42)

    def test_sequence_pace_delays_between_actions_and_rejects_invalid_values(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        with mock.patch.object(self.server.session.stop_event, "wait", return_value=False) as wait:
            result = self.rpc(2, "tools/call", {
                "name": "desktop_sequence",
                "arguments": {
                    "actions": [
                        {"op": "key", "params": {"combo": "right"}},
                        {"op": "key", "params": {"combo": "right"}},
                        {"op": "key", "params": {"combo": "right"}},
                    ],
                    "pace_ms": 25,
                },
            })
        payload = json.loads(result["result"]["content"][0]["text"])
        self.assertEqual(payload["dispatched_count"], 3)
        self.assertEqual(
            sum(call.args and call.args[0] == 0.025 for call in wait.call_args_list),
            2,
        )
        for invalid in (-1, 1001, True, "25"):
            rejected = self.rpc(3, "tools/call", {
                "name": "desktop_sequence",
                "arguments": {"actions": [{"op": "key", "params": {"combo": "right"}}], "pace_ms": invalid},
            })
            self.assertTrue(rejected["result"]["isError"])
            error = json.loads(rejected["result"]["content"][0]["text"])
            self.assertEqual(error["kind"], "invalid_sequence")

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
        self.assertEqual(payload["dispatched_count"], 0)
        self.assertEqual(payload["remaining_actions"], 2)
        self.assertEqual(payload["reason"], "draft_pending")
        self.assertNotIn("actions", payload)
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

    def test_release_notifies_daemon_when_session_owns_no_managed_blockers(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.state.blockers = []
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        released = self.rpc(2, "tools/call", {
            "name": "desktop_release", "arguments": {},
        })
        summary = json.loads(released["result"]["content"][0]["text"])
        self.assertEqual(summary["restoration"]["reason"], "release")
        self.assertEqual(self.state.restorations[-1]["reason"], "release")
        self.assertIsNone(self.server.session.session_id)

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

    def test_action_response_exposes_modal_input_routing(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        self.state.action_window_telemetry = {
            "target_hwnd": 42,
            "input_surface_hwnd": 77,
            "input_routing": "foreground_modal",
            "foreground_relation": "owned_dialog",
        }
        acted = self.rpc(2, "tools/call", {
            "name": "desktop_act",
            "arguments": {"op": "click", "params": {"x": 10, "y": 20}},
        })
        payload = json.loads(acted["result"]["content"][0]["text"])
        self.assertEqual(payload["input_routing"], "foreground_modal")
        self.assertEqual(payload["logical_target_hwnd"], 42)
        self.assertEqual(payload["input_surface_hwnd"], 77)
        self.assertEqual(payload["foreground_relation"], "owned_dialog")
        self.assertEqual(payload["action_record_id"], "ar-1")

    def test_action_readback_returns_fresh_high_resolution_image_atomically(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        acted = self.rpc(2, "tools/call", {
            "name": "desktop_act",
            "arguments": {
                "op": "click",
                "params": {"x": 500, "y": 400},
                "readback": {
                    "region": [100, 50, 300, 180],
                    "delay_ms": 0,
                    "max_width": 1400,
                    "quality": 92,
                },
            },
        })
        content = acted["result"]["content"]
        self.assertEqual([item["type"] for item in content], ["text", "image"])
        payload = json.loads(content[0]["text"])
        self.assertTrue(payload["input_dispatched"])
        readback = payload["readback"]
        self.assertEqual(readback["delay_ms"], 0)
        image = readback["observation"]["image"]
        self.assertEqual(image["mode"], "detail")
        self.assertEqual(image["requested_region"], [100, 50, 300, 180])
        self.assertEqual(image["requested_max_width"], 1400)
        self.assertEqual(image["quality"], 92)
        params = self.state.observe_params[-1]
        self.assertEqual(params["region"], [100, 50, 300, 180])
        self.assertEqual(params["max_width"], 1400)
        self.assertEqual(params["quality"], 92)

    def test_readback_expect_color_confirms_or_rejects_explicit_rgb(self):
        image = Image.new("RGB", (64, 64), (245, 25, 20))
        encoded = BytesIO()
        image.save(encoded, format="JPEG", quality=95)
        images = [{"mime_type": "image/jpeg", "data": encoded.getvalue()}]

        expected = self.server.session._prepare_color_expectation({
            "rgb": [240, 30, 25],
            "tolerance": 35,
        })
        confirmed = self.server.session._evaluate_color_expectation(expected, images)
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertLessEqual(confirmed["distance"], 35)
        self.assertEqual(confirmed["method"], "mean_rgb_64x64")

        wrong = self.server.session._prepare_color_expectation({
            "rgb": [20, 30, 240],
            "tolerance": 35,
        })
        failed = self.server.session._evaluate_color_expectation(wrong, images)
        self.assertEqual(failed["status"], "failed")
        self.assertGreater(failed["distance"], 35)

        prepared = self.server.session._prepare_action_readback({
            "region": [0, 0, 64, 64],
            "delay_ms": 0,
            "expect_color": {"rgb": [240, 30, 25]},
        })
        self.assertEqual(prepared["expect_color"]["tolerance"], 35.0)
        self.assertNotIn("expect_color", prepared["detail_arguments"])
        with mock.patch.object(
            self.server.session,
            "_detail_snapshot",
            return_value=({"ok": True, "image": {"mode": "detail"}}, images),
        ):
            attached, returned_images = self.server.session._attach_action_readback(
                {"ok": True}, prepared
            )
        self.assertEqual(attached["verification"]["status"], "confirmed")
        self.assertEqual(attached["readback"]["expect_color"]["status"], "confirmed")
        self.assertEqual(returned_images, images)

        with self.assertRaises(AgentRequestError):
            self.server.session._prepare_color_expectation({"rgb": [1, 2]})

    def test_sequence_readback_runs_once_after_all_key_nudges(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        before_observes = self.state.observe_calls
        result = self.rpc(2, "tools/call", {
            "name": "desktop_sequence",
            "arguments": {
                "actions": [
                    {"op": "key", "params": {"combo": "right"}},
                    {"op": "key", "params": {"combo": "right"}},
                    {"op": "key", "params": {"combo": "right"}},
                ],
                "readback": {
                    "region": [200, 80, 180, 120],
                    "delay_ms": 0,
                },
            },
        })
        content = result["result"]["content"]
        self.assertEqual([item["type"] for item in content], ["text", "image"])
        payload = json.loads(content[0]["text"])
        self.assertEqual(payload["action_count"], 3)
        self.assertEqual(payload["dispatched_count"], 3)
        self.assertFalse(payload["aborted"])
        self.assertNotIn("actions", payload)
        self.assertEqual(payload["readback"]["observation"]["image"]["mode"], "detail")
        self.assertEqual(self.state.observe_calls, before_observes + 1)
        self.assertEqual(len(self.state.actions), 3)

    def test_readback_rejects_invalid_delay(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        result = self.rpc(2, "tools/call", {
            "name": "desktop_act",
            "arguments": {
                "op": "click",
                "params": {"x": 10, "y": 20},
                "readback": {"delay_ms": 9000},
            },
        })
        self.assertTrue(result["result"]["isError"])
        payload = json.loads(result["result"]["content"][0]["text"])
        self.assertEqual(payload["kind"], "invalid_observation_options")
        self.assertEqual(self.state.actions, [])

    def test_desktop_skill_authors_persistent_skill_and_runs_with_session_binding(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        definition = {
            "name": "paint-strokes",
            "description": "Repeat three deterministic drag strokes",
            "require_confirmation": False,
            "steps": [
                {"type": "action", "params": {"op": "drag", "x1": 10, "y1": 10, "x2": 100, "y2": 10, "duration": 0.1}},
                {"type": "action", "params": {"op": "drag", "x1": 10, "y1": 30, "x2": 100, "y2": 30, "duration": 0.1}},
            ],
        }
        defined = self.rpc(2, "tools/call", {
            "name": "desktop_skill",
            "arguments": {"operation": "define", "definition": definition},
        })
        payload = json.loads(defined["result"]["content"][0]["text"])
        self.assertEqual(payload["skill"]["name"], "paint-strokes")
        self.assertEqual(self.state.skill_calls[-1][1]["steps"], definition["steps"])

        ran = self.rpc(3, "tools/call", {
            "name": "desktop_skill",
            "arguments": {
                "operation": "run",
                "name": "paint-strokes",
                "wait": True,
                "wait_timeout_s": 1.0,
            },
        })
        run_payload = json.loads(ran["result"]["content"][0]["text"])
        self.assertEqual(run_payload["run"]["status"], "completed")
        run_call = next(call for call in self.state.skill_calls if call[0] == "visual_skill_run")
        self.assertEqual(run_call[1]["bindings"]["window_hwnd"], 42)
        self.assertGreaterEqual(self.state.skill_status_calls, 2)

        listed = self.rpc(4, "tools/call", {
            "name": "desktop_skill",
            "arguments": {"operation": "list"},
        })
        listed_payload = json.loads(listed["result"]["content"][0]["text"])
        self.assertEqual(listed_payload["count"], 1)

    def test_desktop_record_history_create_and_direct_run_use_session_target(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        history = self.rpc(2, "tools/call", {
            "name": "desktop_record",
            "arguments": {"operation": "history", "limit": 25},
        })
        history_payload = json.loads(history["result"]["content"][0]["text"])
        self.assertEqual(history_payload["count"], 2)
        self.assertEqual(self.state.record_calls[-1][1]["limit"], 25)

        created = self.rpc(3, "tools/call", {
            "name": "desktop_record",
            "arguments": {
                "operation": "create",
                "name": "stroke",
                "purpose": "setup",
                "record_ids": ["ar-1", "ar-2"],
                "offsets": [{"record_id": "ar-2", "dx": 5, "dy_param": "shadow_dy"}],
                "bindings": [{"record_id": "ar-1", "field": "text", "parameter": "color"}],
                "parameters": {"shadow_dy": {"default": 0}},
            },
        })
        created_payload = json.loads(created["result"]["content"][0]["text"])
        self.assertEqual(created_payload["block"]["name"], "stroke")
        create_call = self.state.record_calls[-1][1]
        self.assertEqual(create_call["offsets"][0]["dy_param"], "shadow_dy")
        self.assertEqual(create_call["bindings"][0]["parameter"], "color")
        self.assertEqual(create_call["purpose"], "setup")

        ran = self.rpc(4, "tools/call", {
            "name": "desktop_record",
            "arguments": {
                "operation": "run",
                "name": "stroke",
                "parameters": {"shadow_dy": 12, "origin_x": 100},
                "pace_ms": 0,
                "batch_points": 32,
            },
        })
        ran_payload = json.loads(ran["result"]["content"][0]["text"])
        self.assertEqual(ran_payload["input_mode"], "direct")
        run_call = self.state.record_calls[-1][1]
        self.assertEqual(run_call["window_hwnd"], 42)
        self.assertEqual(run_call["session_id"], self.server.session.session_id)
        self.assertEqual(run_call["pace_ms"], 0.0)
        self.assertEqual(run_call["batch_points"], 32)
        self.assertEqual(run_call["parameters"]["shadow_dy"], 12)

        listed = self.rpc(5, "tools/call", {
            "name": "desktop_record", "arguments": {"operation": "list"},
        })
        listed_payload = json.loads(listed["result"]["content"][0]["text"])
        self.assertEqual(listed_payload["count"], 1)

    def test_sparse_meaningful_actions_can_be_grouped_into_one_record(self):
        self.state.draft_acknowledged = self.state.draft_revision
        self.rpc(1, "tools/call", {
            "name": "desktop_session", "arguments": {"window_hwnd": 42},
        })
        created = self.rpc(2, "tools/call", {
            "name": "desktop_record",
            "arguments": {
                "operation": "create",
                "name": "verified-workflow",
                "record_ids": ["ar-3", "ar-1"],
            },
        })
        created_payload = json.loads(created["result"]["content"][0]["text"])
        self.assertEqual(created_payload["block"]["name"], "verified-workflow")
        self.assertEqual(
            self.state.record_calls[-1][1]["record_ids"],
            ["ar-3", "ar-1"],
        )


if __name__ == "__main__":
    unittest.main()
