import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent.parent


class ManagedRuntimeEnvironmentTests(unittest.TestCase):
    def test_managed_host_paths_follow_environment_overrides(self):
        with tempfile.TemporaryDirectory() as temp:
            runtime_dir = Path(temp) / "agent-runtime"
            state_dir = Path(temp) / "prism-state"
            env = dict(os.environ)
            env["DESKTOP_AGENT_RUNTIME_DIR"] = str(runtime_dir)
            env["CODEX_PRISM_STATE_DIR"] = str(state_dir)
            script = (
                "import json, agent, mcp_server; "
                "print(json.dumps({'agent': str(agent.RUNTIME_DIR), "
                "'access': str(mcp_server.DEFAULT_ACCESS_FILE)}))"
            )
            output = subprocess.check_output(
                [sys.executable, "-B", "-c", script],
                cwd=str(ROOT),
                env=env,
                text=True,
            )
            paths = json.loads(output.strip().splitlines()[-1])
            self.assertEqual(Path(paths["agent"]), runtime_dir.resolve())
            self.assertEqual(
                Path(paths["access"]),
                state_dir.resolve() / "desktop-control-access.json",
            )


if __name__ == "__main__":
    unittest.main()
