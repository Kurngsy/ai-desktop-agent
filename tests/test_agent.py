import base64
import contextlib
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest import mock

import agent


class AgentParameterTests(unittest.TestCase):
    def test_params_file_preserves_unicode(self):
        params = {"window_title_contains": "文件资源管理器", "note": "动物"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "params.json"
            path.write_text(json.dumps(params, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(agent.load_params(params_file=str(path)), params)

    def test_base64_params_preserve_unicode(self):
        params = {"op": "type", "text": "动物", "use_clipboard": True}
        encoded = base64.b64encode(json.dumps(params, ensure_ascii=False).encode("utf-8")).decode("ascii")
        self.assertEqual(agent.load_params(params_base64=encoded), params)

    def test_conflicting_parameter_sources_are_rejected(self):
        with self.assertRaises(agent.ClientInputError) as caught:
            agent.load_params(param_text="{}", params_file="unused.json")
        self.assertEqual(caught.exception.kind, "conflicting_param_sources")
        self.assertIn("Choose exactly one", caught.exception.hint)

    def test_invalid_json_returns_actionable_error(self):
        with self.assertRaises(agent.ClientInputError) as caught:
            agent.load_params(param_text="not-json")
        payload = agent.client_error_payload(caught.exception)
        self.assertEqual(payload["kind"], "invalid_json")
        self.assertIn("UTF-8", payload["hint"])

    def test_non_object_json_is_rejected(self):
        with self.assertRaises(agent.ClientInputError) as caught:
            agent.load_params(param_text="[1,2,3]")
        self.assertEqual(caught.exception.kind, "invalid_params_shape")

    def test_unsafe_question_mark_runs_are_rejected_as_possible_mojibake(self):
        with self.assertRaises(agent.ClientInputError) as caught:
            agent.load_params(param_text='{"text":"????"}')
        self.assertEqual(caught.exception.kind, "possible_powershell_encoding_corruption")
        self.assertIn("agent.ps1", caught.exception.hint)

    def test_unicode_objects_remain_valid(self):
        parsed = agent.load_params(param_text='{"text":"动物世界"}')
        self.assertEqual(parsed["text"], "动物世界")

    def test_timeout_error_has_actionable_kind(self):
        payload = agent.client_error_payload(socket.timeout("timed out"))
        self.assertEqual(payload["kind"], "rpc_timeout")
        self.assertIn("--timeout", payload["hint"])

    def test_cli_invalid_port_is_structured_json(self):
        output = io.StringIO()
        with mock.patch.object(sys, "argv", ["agent.py", "status", "--port", "invalid"]), \
                contextlib.redirect_stdout(output):
            code = agent.main()
        response = json.loads(output.getvalue())
        self.assertEqual(code, 2)
        self.assertFalse(response["ok"])
        self.assertEqual(response["error"]["kind"], "invalid_port")


if __name__ == "__main__":
    unittest.main()
