#!/usr/bin/env python3
"""MXDexDeviceController 入口（控制台 + 可视化面板 + 后台托盘）。

直接运行进入交互式控制台；带子命令参数时按 CLI 模式执行一次。
    python MXDexDeviceController.py                  # 交互式控制台（命令行）
    python MXDexDeviceController.py panel            # 打开可视化控制面板
    python MXDexDeviceController.py background       # 后台常驻托盘（无窗口）
    pythonw MXDexDeviceController.py --background    # 开机自启使用（无控制台）
    python MXDexDeviceController.py autostart enable # 启用开机自启动
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# pythonw.exe 下 sys.stdout / sys.stderr 为 None，需安全重定向
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from devices.constants import APP_NAME, APP_VERSION  # noqa: E402
from devices.ui.cli import run  # noqa: E402

if __name__ == "__main__":
    print(f"{APP_NAME} v{APP_VERSION}")
    sys.exit(run())
