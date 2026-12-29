"""Run PocketWin Next bridge from a source checkout: python run_bridge.py serve ..."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from pocketwin_bridge.main import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
