"""Sandbox entrypoint for predicted-stocks-week-01 (Python 3.13, stdlib only).

The make.fun sandbox runs offline with no secrets; it only copies the
bind-by-receipt file PREDICTED.json to /output/PREDICTED.json, byte for
byte, so the house scorer can read the bound predicted.gg agent's signed
window snapshot. Live trading runs outside the sandbox via bot.py.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(bot_dir / "PREDICTED.json", output_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"PREDICTED.json could not be copied from {bot_dir}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
