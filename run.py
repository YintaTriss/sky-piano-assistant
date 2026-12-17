# -*- coding: utf-8 -*-
"""开发/打包通用入口：python run.py [--server-only] [--port 8765]；打包后为 Sky弹琴助手.exe。"""
import os
import sys

_ROOT = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.join(_ROOT, "src")
if os.path.isdir(_SRC) and _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from sky_helper.app import main  # noqa: E402

if __name__ == "__main__":
    main()
