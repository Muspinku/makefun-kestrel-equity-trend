#!/usr/bin/env python3
"""Sandbox entrypoint: copy the bind receipt to /output/PREDICTED.json.

The live trading bot (python/main.py) runs on the entrant's own machine
against predicted.gg; nothing else in the sandbox is scored.
"""
import os
import shutil
import sys


def main() -> int:
    bot_dir = os.environ.get("MAKEFUN_BOT_DIR", "/bot")
    output_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    src = os.path.join(bot_dir, "PREDICTED.json")
    if not os.path.exists(src):
        src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")
    os.makedirs(output_dir, exist_ok=True)
    shutil.copyfile(src, os.path.join(output_dir, "PREDICTED.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
