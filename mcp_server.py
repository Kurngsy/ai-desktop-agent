#!/usr/bin/env python3
"""Codex-native stdio MCP session for the resident Desktop Agent."""

import argparse
import base64
import hashlib
import json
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
SERVER_VERSION = "1.0.0"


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
            "auto mode returns only a changed-region crop when practical. No stability wait is added."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "since_revision": {"type": "integer", "minimum": 0},
                "image_mode": {"type": "string", "enum": ["auto", "full", "none"], "default": "auto"},
                "include_image": {"type": "boolean", "description": "Compatibility alias; false selects image_mode=none."},
            },
        },
    },
    {
        "name": "desktop_act",
        "description": (
            "Dispatch one real mouse or keyboard action. Returns when input is dispatched; "
            "background observation continues independently."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["move", "click", "drag", "scroll", "key", "type"]},
                "params": {"type": "object"},
                "window_hwnd": {"type": "integer"},
            },
            "required": ["op"],
        },
    },
    {
        "name": "desktop_sequence",
        "description": (
            "Dispatch a bounded sequence of deterministic actions in one call. "
            "No UI stability wait is added; background observation remains active."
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
            },
            "required": ["actions"],
        },
    },
    {
        "name": "desktop_acknowledge_draft",
        "description": (
            "Acknowledge the exact unsent draft revision already observed. "
            "Call only after incorporating that draft; newer revisions remain pending."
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
        "name": "desktop_release",
        "description": "Release the active desktop session and stop its background observer.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class DesktopMCPServer:
    def __init__(self, bridge_factory=None, output=None):
        self.output = output or sys.stdout
        self.write_lock = threading.Lock()
        self.session = DesktopMCPSession(bridge_factory=bridge_factory, notify=self.notify)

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

    def _tool_result(self, name, arguments):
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
            return self._text(self.session.act(arguments))
        if name == "desktop_sequence":
            return self._text(self.session.sequence(arguments))
        if name == "desktop_acknowledge_draft":
            return self._text(self.session.acknowledge_draft(arguments))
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
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "ai-desktop-agent", "version": SERVER_VERSION},
                    "instructions": (
                        "Use desktop_session, desktop_observe, desktop_act and desktop_sequence. "
                        "Call desktop_session once with window_hwnd or window_title_contains; never query windows through a shell first. "
                        "Session initialization owns one safe focus handoff, temporary blocker minimization and release restoration. "
                        "Do not add allow_foreground_takeover to ordinary actions unless the initialization explicitly deferred an external foreground. "
                        "Actions return after physical input dispatch; background observations update independently. "
                        "Pass since_revision to desktop_observe for incremental text and image output. "
                        "Honor an explicitly requested interaction method for every phase until the user changes it; "
                        "choose your own method only where the user left it unspecified. "
                        "desktop_observe includes draft_monitor; treat an unacknowledged nonempty draft as live user steering. "
                        "After incorporating it, call desktop_acknowledge_draft with the exact observed revision. Never send it."
                        " Default to quiet execution until completion: after a tool result, immediately call the next necessary tool "
                        "without narrating progress, restating the plan, or summarizing intermediate phases. "
                        "Emit text before completion only for a blocker requiring user action, genuine confirmation, a live draft change, "
                        "or a brief progress note after substantial time. On completion, report the concrete outcome, selected items, "
                        "independent readback, timing summary, and failures once. Quiet execution never permits skipping observation, "
                        "playback readback, draft acknowledgement, or safety checks; never claim completion from input dispatch alone."
                    ),
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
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
    parser.add_argument("--runtime-dir", default=str(ROOT / "runtime"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=17832)
    args = parser.parse_args()
    factory = lambda: DesktopBridge(args.runtime_dir, host=args.host, port=args.port)
    server = DesktopMCPServer(bridge_factory=factory)
    try:
        server.serve()
    finally:
        try:
            server.session.release()
        except Exception:
            pass


if __name__ == "__main__":
    main()
