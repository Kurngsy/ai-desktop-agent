#!/usr/bin/env python3
"""Codex-native stdio MCP session for the resident Desktop Agent."""

import argparse
import base64
import hashlib
import json
import os
import secrets
from pathlib import Path
import sys
import threading
import time


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktop_agent.bridge import DesktopBridge  # noqa: E402
from desktop_agent.errors import AgentRequestError, serialize_error  # noqa: E402
from desktop_agent.mcp_session import DesktopMCPSession  # noqa: E402


PROTOCOL_VERSION = "2024-11-05"
SERVER_VERSION = "1.0.3"
PRISM_STATE_DIR = Path(os.environ.get("CODEX_PRISM_STATE_DIR") or (Path.home() / ".codex-prism"))
DEFAULT_ACCESS_FILE = PRISM_STATE_DIR / "desktop-control-access.json"


TOOLS = [
    {
        "name": "desktop_session",
        "description": (
            "Initialize and bind a visible desktop window to a persistent Codex session. "
            "Resolves a title matcher internally, repairs layout, temporarily minimizes "
            "eligible blockers, focuses once when safe and starts background observation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_hwnd": {"type": "integer"},
                "window_title_contains": {"type": "string", "minLength": 1},
                "agent_title_contains": {"type": "string"},
                "min_overlap_ratio": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.05},
                "region": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                "max_width": {"type": "integer", "minimum": 320, "maximum": 2560, "default": 1100},
                "quality": {"type": "integer", "minimum": 20, "maximum": 90, "default": 62},
            },
            "anyOf": [
                {"required": ["window_hwnd"]},
                {"required": ["window_title_contains"]}
            ],
        },
    },
    {
        "name": "desktop_observe",
        "description": (
            "Read cached desktop state incrementally. Unchanged revisions omit duplicate images; "
            "auto mode returns only a changed-region crop when practical. Use image_mode=detail "
            "for a fresh high-resolution full image, optionally with max_width/quality/region "
            "for this call only. Set count>1 and interval_ms to start a continuous monitor across actions: "
            "the first frame returns synchronously with a series_id, then remaining frames continue "
            "in the background while you act. Poll series_id, feed new frames into the next decision, "
            "and prefer closed-loop observe-act-collect-reassess cycles. This is ongoing monitoring, "
            "not only post-action validation; use readback for an immediate action result. "
            "This dispatches no input. No stability wait is added. The returned draft_monitor may "
            "contain transient IME/composition fragments; re-observe if it is still changing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "since_revision": {"type": "integer", "minimum": 0},
                "image_mode": {"type": "string", "enum": ["auto", "detail", "full", "none"], "default": "auto"},
                "max_width": {
                    "type": "integer", "minimum": 320, "maximum": 3840,
                    "description": "Fresh detail capture width cap; defaults to 2000 without changing session defaults.",
                },
                "quality": {
                    "type": "integer", "minimum": 20, "maximum": 95,
                    "description": "Fresh detail JPEG quality; defaults to 85.",
                },
                "region": {
                    "type": "array", "items": {"type": "integer"},
                    "minItems": 4, "maxItems": 4,
                    "description": "Target-window-relative [x,y,width,height] crop for the fresh detail image.",
                },
                "include_image": {"type": "boolean", "description": "Compatibility alias; false selects image_mode=none."},
                "series_id": {
                    "type": "string",
                    "description": "Retrieve an observation series started by an earlier count>1 call without starting new captures.",
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 8,
                    "default": 1,
                    "description": "Total observations to schedule. Values >1 capture the first frame synchronously and return a series_id while remaining frames continue in the background.",
                },
                "interval_ms": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 5000,
                    "default": 250,
                    "description": "Delay when count>1 (default 250; ignored for count 1). The total series is capped at 30 seconds.",
                },
            },
        },
    },
    {
        "name": "desktop_act",
        "description": (
            "Dispatch one real mouse or keyboard action. Returns when input is dispatched; "
            "background observation continues independently. Add readback for a fresh "
            "high-resolution crop after the action, especially for self-drawn sliders and knobs. "
            "The result exposes its action_record_id, which can later be selected for retroactive "
            "desktop_record capture if that action proves part of a reusable workflow."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["move", "click", "drag", "scroll", "key", "type"]},
                "params": {"type": "object"},
                "window_hwnd": {"type": "integer"},
                "readback": {
                    "type": "object",
                    "properties": {
                        "region": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                        "delay_ms": {"type": "number", "minimum": 0, "maximum": 5000, "default": 250},
                        "max_width": {"type": "integer", "minimum": 320, "maximum": 3840},
                        "quality": {"type": "integer", "minimum": 20, "maximum": 95},
                        "expect_color": {
                            "type": "object",
                            "description": "Optional explicit color assertion for the returned readback crop.",
                            "properties": {
                                "rgb": {
                                    "type": "array",
                                    "items": {"type": "integer", "minimum": 0, "maximum": 255},
                                    "minItems": 3,
                                    "maxItems": 3,
                                },
                                "tolerance": {"type": "number", "minimum": 0, "maximum": 255, "default": 35},
                            },
                            "required": ["rgb"],
                        },
                    },
                },
            },
            "required": ["op"],
        },
    },
    {
        "name": "desktop_sequence",
        "description": (
            "Dispatch a bounded sequence of deterministic actions in one call. "
            "Returns only a compact dispatch summary, not per-action logs. No UI stability "
            "wait is added; rely on desktop_observe continuous monitoring or a final readback "
            "to detect missed or partial effects. Set pace_ms when the target drops fast input."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_hwnd": {"type": "integer"},
                "actions": {
                    "type": "array", "minItems": 1, "maxItems": 20,
                    "items": {
                        "type": "object",
                        "properties": {"op": {"type": "string"}, "params": {"type": "object"}},
                        "required": ["op"],
                    },
                },
                "pace_ms": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 1000,
                    "default": 0,
                    "description": "Optional delay between dispatched actions when the target application drops fast input.",
                },
                "readback": {
                    "type": "object",
                    "properties": {
                        "region": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                        "delay_ms": {"type": "number", "minimum": 0, "maximum": 5000, "default": 250},
                        "max_width": {"type": "integer", "minimum": 320, "maximum": 3840},
                        "quality": {"type": "integer", "minimum": 20, "maximum": 95},
                        "expect_color": {
                            "type": "object",
                            "description": "Optional explicit color assertion for the returned readback crop.",
                            "properties": {
                                "rgb": {
                                    "type": "array",
                                    "items": {"type": "integer", "minimum": 0, "maximum": 255},
                                    "minItems": 3,
                                    "maxItems": 3,
                                },
                                "tolerance": {"type": "number", "minimum": 0, "maximum": 255, "default": 35},
                            },
                            "required": ["rgb"],
                        },
                    },
                },
            },
            "required": ["actions"],
        },
    },
    {
        "name": "desktop_acknowledge_draft",
        "description": (
            "Acknowledge the exact unsent draft revision already observed. "
            "Call only after incorporating a meaningful revision; if the composer is "
            "still changing or shows an unfinished IME/composition fragment, re-observe "
            "first. Newer revisions remain pending."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "revision": {"type": "integer", "minimum": 0},
            },
            "required": ["revision"],
        },
    },
    {
        "name": "desktop_skill",
        "description": (
            "Author and run reusable bounded local desktop skills. When the same "
            "multi-step UI workflow is likely to repeat, define a deterministic skill "
            "instead of issuing the same actions manually each time."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["define", "run", "list", "get", "delete", "status", "stop", "receipts"],
                },
                "definition": {
                    "type": "object",
                    "description": "visual_skill_define payload: name, description, steps, optional require_confirmation.",
                },
                "name": {"type": "string"},
                "run_id": {"type": "string"},
                "bindings": {"type": "object"},
                "allow_foreground_takeover": {"type": "boolean", "default": False},
                "wait": {"type": "boolean", "default": True},
                "wait_timeout_s": {"type": "number", "minimum": 0.01, "maximum": 120},
            },
            "required": ["operation"],
        },
    },
    {
        "name": "desktop_record",
        "description": (
            "Turn any demonstrated UI workflow into a reusable parameterized template. "
            "Use history to inspect real action records and their parameterizable_fields, "
            "then select the complete successful trace. Bind recorded semantic fields to "
            "typed, domain-named runtime parameters and express coordinate alternatives with "
            "dx/dy parameters. Works for forms, settings, selectors, batch operations, "
            "canvas tools and navigation; direct replay is an execution detail, not the purpose. "
            "Supports retroactive capture: after a task is verified, record_ids can select an "
            "arbitrary sparse, non-contiguous subset of meaningful actions from history and combine "
            "them into one block. This can be especially useful for precision pointer work, fragile "
            "custom controls or long repetitive batches. "
            "Blocks are session-scoped and are released with desktop_release."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "operation": {"type": "string", "enum": ["history", "create", "run", "get", "list", "delete"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 256},
                "name": {"type": "string", "description": "Recorded workflow name."},
                "description": {"type": "string", "description": "What reusable outcome this workflow performs."},
                "purpose": {"type": "string", "description": "Optional category such as setup, submit or export."},
                "record_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Create: arbitrary sparse subset of meaningful action_record_ids, in desired execution order; non-contiguous IDs are allowed.",
                },
                "start_record_id": {"type": "string"},
                "end_record_id": {"type": "string"},
                "origin": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                "offsets": {
                    "type": "array",
                    "description": (
                        "Create: adjust specific recorded coordinates. dx_param/dy_param expose "
                        "a numeric offset as a runtime parameter and are the coordinate counterpart "
                        "to semantic bindings."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "record_id": {"type": "string"},
                            "dx": {"type": "number"},
                            "dy": {"type": "number"},
                            "dx_param": {"type": "string"},
                            "dy_param": {"type": "string"},
                        },
                        "required": ["record_id"],
                    },
                },
                "bindings": {
                    "type": "array",
                    "description": (
                        "Create: replace recorded semantic fields with runtime parameters, e.g. "
                        "{record_id,field:'text',parameter:'filename'}, field:'count' -> copies, "
                        "field:'steps' -> page_steps, field:'combo' -> submit_shortcut."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "record_id": {"type": "string"},
                            "field": {
                                "type": "string",
                                "enum": [
                                    "text", "combo", "button", "count",
                                    "steps", "horizontal", "use_clipboard",
                                ],
                            },
                            "parameter": {"type": "string"},
                        },
                        "required": ["record_id", "field", "parameter"],
                    },
                },
                "parameters": {
                    "type": "object",
                    "description": (
                        "Create: declarations keyed by parameter name with type (number/string/choice/boolean), "
                        "default and optional min/max/max_length/choices. Run: runtime values keyed by name."
                    ),
                },
                "pace_ms": {"type": "number", "minimum": 0, "maximum": 1000, "default": 0},
                "batch_points": {"type": "integer", "minimum": 1, "maximum": 512, "default": 64},
                "max_duration_s": {"type": "number", "minimum": 0.01, "maximum": 120, "default": 30},
                "allow_target_rebind": {"type": "boolean", "default": False},
            },
            "required": ["operation"],
        },
    },
    {
        "name": "desktop_release",
        "description": (
            "Release the active desktop session, stop its background observer, "
            "clear observation series and restore temporarily minimized windows."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class DesktopMCPServer:
    def __init__(self, bridge_factory=None, output=None, access_file=None):
        self.output = output or sys.stdout
        self.write_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.access_watcher_started = threading.Event()
        self.access_file = Path(access_file) if access_file else None
        self.session = DesktopMCPSession(
            bridge_factory=bridge_factory,
            notify=self.notify,
            access_check=self.access_enabled if self.access_file else None,
        )

    def access_enabled(self):
        if self.access_file is None:
            return True
        try:
            payload = json.loads(self.access_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return False
        return (
            payload.get("managedBy") == "codex-prism"
            and payload.get("prismRunning") is True
            and payload.get("enabled") is True
        )

    def write(self, payload):
        encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":")) + "\n"
        with self.write_lock:
            self.output.write(encoded)
            self.output.flush()

    def notify(self, method, params):
        self.write({"jsonrpc": "2.0", "method": method, "params": params})

    @staticmethod
    def _text(value, is_error=False):
        return {
            "content": [{
                "type": "text",
                "text": json.dumps(value, ensure_ascii=False, separators=(",", ":")),
            }],
            "isError": bool(is_error),
        }

    @staticmethod
    def _content(value, images=None):
        content = [{
            "type": "text",
            "text": json.dumps(value, ensure_ascii=False, separators=(",", ":")),
        }]
        for image in images or []:
            content.append({
                "type": "image",
                "mimeType": image["mime_type"],
                "data": base64.b64encode(image["data"]).decode("ascii"),
            })
        return {"content": content, "isError": False}

    def watch_access(self):
        previous = self.access_enabled()
        self.access_watcher_started.set()
        while not self.stop_event.wait(0.25):
            current = self.access_enabled()
            if current == previous:
                continue
            previous = current
            try:
                self.notify("notifications/tools/list_changed", {})
            except Exception:
                return

    def _tool_result(self, name, arguments):
        if name != "desktop_release" and not self.access_enabled():
            if self.session.session_id is not None:
                try:
                    self.session.release()
                except Exception:
                    pass
            raise AgentRequestError(
                "Codex Prism desktop control is disabled",
                kind="desktop_control_disabled",
                hint=(
                    "Enable the desktop-control switch in Codex Prism, then retry. "
                    "Do not bypass the switch through the shell or CLI fallback."
                ),
            )
        if name == "desktop_session":
            return self._text(self.session.start(arguments))
        if name == "desktop_observe":
            metadata, images = self.session.observe(arguments)
            content = [{
                "type": "text",
                "text": json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
            }]
            for image in images:
                content.append({
                    "type": "image",
                    "mimeType": image["mime_type"],
                    "data": base64.b64encode(image["data"]).decode("ascii"),
                })
            return {"content": content, "isError": False}
        if name == "desktop_act":
            payload, images = self.session.act_with_readback(arguments)
            return self._content(payload, images)
        if name == "desktop_sequence":
            payload, images = self.session.sequence_with_readback(arguments)
            return self._content(payload, images)
        if name == "desktop_acknowledge_draft":
            return self._text(self.session.acknowledge_draft(arguments))
        if name == "desktop_skill":
            return self._text(self.session.skill(arguments))
        if name == "desktop_record":
            return self._text(self.session.record(arguments))
        if name == "desktop_release":
            return self._text(self.session.release())
        raise AgentRequestError("unknown MCP tool: %s" % name, kind="unknown_tool")

    def process(self, message):
        if not isinstance(message, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        method = message.get("method")
        request_id = message.get("id")
        if request_id is None:
            if method == "notifications/initialized":
                return None
            return None
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": message.get("params", {}).get("protocolVersion") or PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": self.access_file is not None}},
                    "serverInfo": {"name": "ai-desktop-agent", "version": SERVER_VERSION},
                    "instructions": (
                        "Use desktop_session, desktop_observe, desktop_act and desktop_sequence. "
                        "desktop_sequence returns only a compact dispatch summary, not per-action logs; verify effects through continuous monitoring or readback and set pace_ms (0..1000) when the target drops fast input. "
                        "Call desktop_session once with window_hwnd or window_title_contains; never query windows through a shell first. "
                        "Call desktop_release when the desktop task is finished or abandoned. "
                        "Session initialization owns one safe focus handoff, temporary blocker minimization and release restoration. "
                        "Do not add allow_foreground_takeover to ordinary actions unless the initialization explicitly deferred an external foreground. "
                        "Actions return after physical input dispatch; background observations update independently. "
                        "Actions bound to a main window automatically route to its foreground owned modal popup; inspect input_routing and input_surface_hwnd, then verify the resulting controls or dialog state. "
                        "Pass since_revision to desktop_observe for incremental text and image output. "
                        "When text is too small, call desktop_observe with image_mode=detail for a fresh "
                        "high-resolution view; max_width, quality and a target-relative region apply to that call only. "
                        "To continuously monitor a changing UI across actions, call desktop_observe with count (1..8) and interval_ms (0..5000). For count>1 the first frame returns immediately with a series_id, while remaining frames continue in the background as you act. Poll desktop_observe(series_id:...) to collect new frames and feed them into the next decision; prefer closed-loop observe-act-collect-reassess cycles. Treat the series as an ongoing monitor, not only post-action validation; use readback for an immediate action result. Each sample lists its image_indices, and the total scheduled span is capped at 30 seconds. "
                        "For self-drawn sliders, knobs and pixel-size controls, attach readback:{region,delay_ms,max_width,quality} "
                        "to desktop_act or desktop_sequence, inspect the returned image after every adjustment, and only then "
                        "nudge again. Re-read the control after app restart, tool switch or undo instead of assuming prior state. "
                        "When the expected outcome has an explicit color, add readback.expect_color:{rgb:[r,g,b],tolerance:35}; it returns mechanical confirmed/failed/unverified evidence for that crop instead of inferring semantics from generic visual change. "
                        "When the same multi-step UI workflow is likely to repeat (for example many drawing strokes or repeated "
                        "control adjustments), define a bounded reusable desktop_skill instead of issuing the same actions manually "
                        "each time, then run it by name. Use require_confirmation:false only for deterministic bounded sequences "
                        "and verify their visual outcome separately; skip skill authoring when the workflow is one-off or unstable. "
                        "Use desktop_record as a general demonstrated-workflow templating mechanism for forms, settings, selectors, batch operations, canvas tools and navigation; speed is not its purpose. "
                        "desktop_record supports retroactive capture: after a task has been verified, select a sparse, arbitrary subset of meaningful record_ids from action history and pass them in execution order to desktop_record create so several discontinuous actions become one reusable block. This can be especially useful for precision pointer work, fragile custom controls or long repetitive batches. "
                        "Inspect parameterizable_fields and infer which values vary between invocations. "
                        "Abstract every value that should vary between invocations: bind recorded text or key/button choices as string/choice, counts or steps as number, booleans as boolean, and use dx_param/dy_param when alternatives are chosen by clicking different positions. "
                        "Name parameters by domain role (for example filename, copies, page_steps, option_dx/option_dy), store a clear description/purpose, and do not reduce arbitrary workflows to generic coordinates or one example's semantics. "
                        "Recorded replay is direct without human-like smoothing, 60Hz stepping, speed caps or settle waits; use pace_ms only if the app drops fast input, and always verify the result. "
                        "Recorded blocks stay in daemon memory for the active desktop session and are cleared on desktop_release or session expiry. "
                        "Honor an explicitly requested interaction method for every phase until the user changes it; "
                        "choose your own method only where the user left it unspecified. "
                        "desktop_observe includes draft_monitor; treat an actionable unacknowledged draft as live user steering. "
                        "If the value is clearly an unfinished IME/composition fragment and is still changing, re-observe before consequential actions. "
                        "After incorporating the latest meaningful revision, call desktop_acknowledge_draft with that exact observed revision. "
                        "If any draft instruction is unclear, do not guess: type a concise question directly into the same draft box after the instruction, wrapped in square brackets, and wait for the user; never send the draft."
                        " Default to quiet execution until completion: after a tool result, immediately call the next necessary tool "
                        "without narrating progress, restating the plan, or summarizing intermediate phases. "
                        "Emit text before completion only for a blocker requiring user action, genuine confirmation, a live draft change, "
                        "or a brief progress note after substantial time. On completion, report the concrete outcome, selected items, "
                        "independent readback, timing summary, and failures once. Quiet execution never permits skipping observation, "
                        "playback readback, draft acknowledgement, or safety checks; never claim completion from input dispatch alone."
                        " Desktop tool calls are permitted only while Codex Prism's desktop-control switch is enabled. "
                        "If a call returns desktop_control_disabled, stop and ask the user to enable the switch."
                    ),
                }
                if not self.access_enabled():
                    result["instructions"] = (
                        "The Codex Prism desktop-control switch is OFF. Desktop tools are intentionally "
                        "hidden and unavailable. Do not call or probe desktop tools, and do not use the "
                        "agent.py/agent_safe.py CLI fallback. If desktop control is needed, tell the user "
                        "to enable the switch first."
                    )
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS if self.access_enabled() else []}
            elif method == "tools/call":
                params = message.get("params") or {}
                result = self._tool_result(str(params.get("name") or ""), params.get("arguments") or {})
            else:
                return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}}
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        except Exception as error:
            payload = serialize_error(error)
            if method == "tools/call":
                return {"jsonrpc": "2.0", "id": request_id, "result": self._text(payload, True)}
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32603, "message": payload.get("message", str(error))}}

    def serve(self, input_stream=None):
        if self.access_file is not None:
            threading.Thread(
                target=self.watch_access,
                name="mcp-access-watch",
                daemon=True,
            ).start()
        stream = input_stream or sys.stdin
        for line in stream:
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except Exception:
                self.write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                continue
            response = self.process(message)
            if response is not None:
                self.write(response)


def main():
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = argparse.ArgumentParser()
    runtime_dir = os.environ.get("DESKTOP_AGENT_RUNTIME_DIR") or str(ROOT / "runtime")
    parser.add_argument("--runtime-dir", default=runtime_dir)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=17832)
    parser.add_argument("--access-file", default=str(DEFAULT_ACCESS_FILE))
    args = parser.parse_args()
    factory = lambda: DesktopBridge(args.runtime_dir, host=args.host, port=args.port)
    server = DesktopMCPServer(bridge_factory=factory, access_file=args.access_file)
    try:
        server.serve()
    finally:
        try:
            server.session.release()
        except Exception:
            pass


if __name__ == "__main__":
    main()
