import json
from pathlib import Path
import unittest

from desktop_agent import daemon as agent_daemon


ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "integration" / "codex-prism.json"


class CodexPrismContractTests(unittest.TestCase):
    def test_one_way_integration_contract_is_complete_and_versioned(self):
        contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
        self.assertEqual(contract["schemaVersion"], 1)
        self.assertEqual(contract["provider"], "codex-prism")
        self.assertEqual(
            contract["direction"], "codex-prism-owns-ui-and-lifecycle"
        )
        self.assertEqual(contract["desktopAgent"]["name"], "ai-desktop-agent")
        self.assertEqual(contract["desktopAgent"]["apiVersion"], 1)
        self.assertIn(
            agent_daemon.VERSION,
            contract["desktopAgent"]["versionRange"],
        )

        runtime = contract["runtime"]
        self.assertEqual(runtime["port"], 17832)
        self.assertEqual(runtime["agentTitleContains"], "ChatGPT")
        self.assertTrue(Path(runtime["python"]).exists())

        follower = contract["workspaceFollower"]
        self.assertEqual(follower["interval"], 0.25)
        self.assertEqual(follower["stablePolls"], 2)
        self.assertEqual(follower["rightEdgeTolerance"], 40)

        lifecycle = contract["lifecycle"]
        self.assertEqual(lifecycle["enable"][0], "start-daemon")
        self.assertIn("configure-workspace-follower", lifecycle["enable"])
        self.assertIn("write-managed-codex-instructions", lifecycle["enable"])
        self.assertIn("disable-workspace-follower", lifecycle["disable"])
        self.assertIn("stop-daemon", lifecycle["disable"])
        self.assertIn("remove-managed-codex-instructions", lifecycle["disable"])

        manual = ROOT / contract["desktopAgent"]["documentation"]
        self.assertTrue(manual.is_file())
        self.assertTrue((ROOT / "integration" / "codex-prism.json").is_file())


if __name__ == "__main__":
    unittest.main()
