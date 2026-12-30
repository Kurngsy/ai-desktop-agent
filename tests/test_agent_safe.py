import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import agent_safe


class AgentSafeWrapperTests(unittest.TestCase):
    def test_repeated_question_marks_are_rejected_as_possible_mojibake(self):
        with self.assertRaises(agent_safe.SafeClientInputError) as caught:
            agent_safe.parse_params('{"text":"????"}')
        self.assertEqual(caught.exception.kind, "possible_powershell_encoding_corruption")

    def test_unicode_json_is_preserved_through_native_argument(self):
        params = agent_safe.parse_params('{"text":"动物世界","title":"嘉立创EDA"}')
        self.assertEqual(params["text"], "动物世界")
        self.assertEqual(params["title"], "嘉立创EDA")

    def test_utf8_file_shortcut_preserves_unicode(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "params.json"
            path.write_text('{"text":"情感题材"}', encoding="utf-8")
            params = agent_safe.parse_params("@" + str(path))
        self.assertEqual(params["text"], "情感题材")

    def test_quote_free_native_assignments_parse_unicode_numbers_and_lists(self):
        params = agent_safe.parse_assignments([
            "op=click",
            "window_hwnd=1508122",
            "center_of=92,40,126,76",
            "zh=动物世界",
            "use_clipboard=true",
            "duration=0.15",
        ])
        self.assertEqual(params["window_hwnd"], 1508122)
        self.assertEqual(params["center_of"], [92, 40, 126, 76])
        self.assertEqual(params["zh"], "动物世界")
        self.assertTrue(params["use_clipboard"])
        self.assertEqual(params["duration"], 0.15)

    def test_main_calls_rpc_directly_without_stdin_pipe(self):
        output = io.StringIO()
        with mock.patch.object(
            agent_safe.agent,
            "request_with_autostart",
            return_value={"ok": True, "echo": "动物世界"},
        ) as request, contextlib.redirect_stdout(output):
            code = agent_safe.main(["sleep", '{"seconds":0.01,"note":"中文"}'])
        self.assertEqual(code, 0)
        request.assert_called_once()
        self.assertEqual(request.call_args[0][0], "sleep")
        self.assertEqual(request.call_args[0][1]["note"], "中文")
        self.assertEqual(json.loads(output.getvalue())["echo"], "动物世界")


if __name__ == "__main__":
    unittest.main()
