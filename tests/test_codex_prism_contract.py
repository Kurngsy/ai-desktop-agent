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
        version = tuple(int(part) for part in agent_daemon.VERSION.split("."))
        self.assertGreaterEqual(version, (1, 0, 0))
        self.assertLess(version, (2, 0, 0))
        self.assertEqual(contract["mcpServer"]["name"], "ai-desktop-agent")
        self.assertEqual(contract["mcpServer"]["script"], "mcp_server.py")
        self.assertEqual(contract["mcpServer"]["transport"], "stdio")

        runtime = contract["runtime"]
        self.assertEqual(runtime["port"], 17832)
        self.assertEqual(runtime["agentTitleContains"], "ChatGPT")
        self.assertEqual(runtime["python"], "python")

        follower = contract["workspaceFollower"]
        self.assertEqual(follower["interval"], 0.25)
        self.assertEqual(follower["stablePolls"], 2)
        self.assertEqual(follower["rightEdgeTolerance"], 40)

        draft_monitor = contract["draftMonitor"]
        self.assertEqual(draft_monitor["interval"], 1.0)
        self.assertEqual(draft_monitor["foregroundInterval"], 0.5)
        self.assertIsNone(draft_monitor["idleInterval"])

        session_init = contract["sessionInitialization"]
        self.assertEqual(session_init["blockerPolicy"], "minimize_and_restore")
        self.assertEqual(session_init["minOverlapRatio"], 0.05)
        self.assertEqual(
            session_init["focusFrom"],
            "agent_or_managed_blockers_only",
        )
        self.assertEqual(
            session_init["restoreOn"],
            ["release", "idle_expiration", "daemon_shutdown", "startup_recovery"],
        )

        lifecycle = contract["lifecycle"]
        self.assertEqual(lifecycle["prismOpen"][0], "start-daemon")
        self.assertIn("register-mcp", lifecycle["prismOpen"])
        self.assertIn("write-managed-codex-instructions", lifecycle["prismOpen"])
        self.assertIn("apply-desktop-control-access", lifecycle["prismOpen"])
        self.assertIn("clear-desktop-control-access", lifecycle["prismClose"])
        self.assertIn("remove-mcp", lifecycle["prismClose"])
        self.assertIn("stop-daemon", lifecycle["prismClose"])
        self.assertIn("remove-managed-codex-instructions", lifecycle["prismClose"])
        self.assertIn("show-mcp-tools", lifecycle["accessEnable"])
        self.assertIn("allow-mcp-calls", lifecycle["accessEnable"])
        self.assertIn("hide-mcp-tools", lifecycle["accessDisable"])
        self.assertIn("block-desktop-calls-except-release", lifecycle["accessDisable"])

        manual = ROOT / contract["desktopAgent"]["documentation"]
        self.assertTrue(manual.is_file())
        self.assertTrue((ROOT / "integration" / "codex-prism.json").is_file())

    def test_manual_title_matches_runtime_version(self):
        manual = (ROOT / "AI_USAGE.md").read_text(encoding="utf-8")
        title = manual.splitlines()[0]
        self.assertEqual(
            title,
            "# AI Desktop Agent %s 操作手册" % agent_daemon.VERSION,
        )


if __name__ == "__main__":
    unittest.main()
