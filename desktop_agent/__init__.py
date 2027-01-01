"""Headless AI-first Windows desktop automation agent."""

from pathlib import Path
import sys


__version__ = "1.0.3"

# The release bundles CPython 3.8 Windows wheels. Other interpreters may use
# their installed packages instead of loading ABI-incompatible extensions.
_BUNDLED_LIBS = Path(__file__).resolve().parent / "libs"
if sys.version_info[:2] == (3, 8) and _BUNDLED_LIBS.is_dir():
    _libs_text = str(_BUNDLED_LIBS)
    if _libs_text not in sys.path:
        sys.path.insert(0, _libs_text)
