import io
import json
import sys
import tempfile
import unittest
from unittest import mock

import agent
from desktop_agent import __version__
from desktop_agent import daemon as agent_daemon


class VisualClientContractTests(unittest.TestCase):
    def test_user_facing_ping_reports_visual_memory_release(self):
        with tempfile.TemporaryDirectory() as tempdir:
            daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, tempdir)
            try:
                ping = daemon.handle({"method": "ping", "params": {}})
            finally:
                daemon.close()

        self.assertEqual(ping["version"], "0.6.0")
        self.assertEqual(agent.VERSION, "0.6.0")
        self.assertEqual(__version__, "0.6.0")

    def test_generic_client_forwards_visual_brief_without_a_special_transport(self):
        response = {"ok": True, "scene_rev": 7}
        output = io.StringIO()
        argv = ["agent.py", "call", "visual_brief", "{\"max_regions\":3}"]
        with mock.patch.object(agent, "request_with_autostart", return_value=response) as request, \
                mock.patch.object(sys, "argv", argv), \
                mock.patch.object(sys, "stdout", output):
            status = agent.main()

        self.assertEqual(status, 0)
        request.assert_called_once()
        self.assertEqual(request.call_args.args[0], "visual_brief")
        self.assertEqual(request.call_args.args[1], {"max_regions": 3})
        self.assertEqual(json.loads(output.getvalue())["scene_rev"], 7)


if __name__ == "__main__":
    unittest.main()
