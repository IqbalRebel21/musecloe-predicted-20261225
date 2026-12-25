"""Sandbox entrypoint for predicted-stocks-week-01 (program/v1, Python 3.13).

The make.fun grader runs this offline with no secrets, twice, and expects a
byte-identical /output/PREDICTED.json. All live trading happens outside the
sandbox (bot/live.py on the entrant's machine); this program only copies the
bind-by-receipt file. It looks in /bot first (the grader's mount), then next
to itself, so the same file also works from a plain checkout.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    here = Path(__file__).resolve().parent
    candidates = [
        Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot")) / "PREDICTED.json",
        here / "PREDICTED.json",
        Path.cwd() / "PREDICTED.json",
    ]
    src = next((p for p in candidates if p.is_file()), None)
    if src is None:
        print("PREDICTED.json not found in /bot or beside main.py", file=sys.stderr)
        return 1
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, output_dir / "PREDICTED.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
