import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
ACTIVE_FILES = [
    ROOT / "README.md",
    ROOT / "AI_USAGE.md",
    ROOT / "CONTRIBUTING.md",
    ROOT / "SECURITY.md",
    ROOT / "agent.py",
    ROOT / "agent.ps1",
    ROOT / "start.ps1",
    ROOT / "stop.ps1",
    ROOT / "demo" / "README.md",
    ROOT / "integration" / "codex-prism.json",
]


class ReleaseHygieneTests(unittest.TestCase):
    def test_active_files_do_not_embed_developer_machine_paths(self):
        pattern = re.compile(r"[A-Za-z]:[\\/](?:cc|python38)[\\/]", re.IGNORECASE)
        for path in ACTIVE_FILES:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(pattern.search(text), "machine-specific path in %s" % path)

    def test_integration_contract_uses_portable_python_command(self):
        contract = json.loads(
            (ROOT / "integration" / "codex-prism.json").read_text(encoding="utf-8")
        )
        python = contract["runtime"]["python"]
        self.assertEqual(python, "python")
        self.assertFalse(Path(python).is_absolute())

    def test_documentation_uses_separate_human_and_agent_roles(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        manual = (ROOT / "AI_USAGE.md").read_text(encoding="utf-8")
        self.assertIn("[AI_USAGE.md](AI_USAGE.md)", readme)
        self.assertIn("[INSTALL_PROMPT.md](INSTALL_PROMPT.md)", readme)
        self.assertTrue((ROOT / "INSTALL_PROMPT.md").is_file())
        self.assertIn("阅读与冲突处理", manual)
        self.assertIn("Windows 本机 OCR", manual)
        self.assertNotIn("没有内置 OCR", manual)

    def test_project_license_is_declared_consistently(self):
        license_path = ROOT / "LICENSE"
        self.assertTrue(license_path.is_file())
        license_text = license_path.read_text(encoding="utf-8")
        self.assertIn("GNU GENERAL PUBLIC LICENSE", license_text)
        self.assertIn("Version 3, 29 June 2007", license_text)

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("GPL-3.0-only", readme)
        self.assertIn("Copyright (C) 2026 Kurngsy", readme)

        notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertNotIn("must be selected", notices)
        self.assertIn("AI Desktop Agent itself is licensed under GPL-3.0-only", notices)

        contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        self.assertIn("contribution is provided under the same license", contributing)


if __name__ == "__main__":
    unittest.main()
