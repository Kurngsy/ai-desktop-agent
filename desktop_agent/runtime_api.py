"""Load the vendored Win32 capture and input implementation once per process."""

import os
from pathlib import Path
import sys


SKILL_SCRIPTS = Path(os.environ.get(
    "DESKTOP_CONTROL_SCRIPTS",
    str(Path(__file__).resolve().parent / "vendor"),
))
if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

import desktop_control as BASE  # noqa: E402


__all__ = ["BASE", "SKILL_SCRIPTS"]
