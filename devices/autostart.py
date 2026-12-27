"""Windows 开机自启动管理（HKCU Run 项，无需管理员权限）。

自启命令使用 pythonw.exe 启动入口脚本并带 --background 参数，
实现开机后无控制台窗口、后台常驻系统托盘 + 实时监测。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_RUN_NAME = "MXDexDeviceController"

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENTRY_SCRIPT = PROJECT_ROOT / "MXDexDeviceController.py"


def pythonw_path() -> str:
    """返回同 Python 安装目录下的 pythonw.exe，缺失时退回当前解释器。"""
    candidate = Path(sys.executable).with_name("pythonw.exe")
    return str(candidate) if candidate.exists() else sys.executable


def startup_command(script: Path | None = None, background: bool = True) -> str:
    target = Path(script) if script else ENTRY_SCRIPT
    exe = pythonw_path() if background else sys.executable
    args = "--background" if background else "--panel"
    return f'"{exe}" "{target}" {args}'


def _open_run_key(write: bool = False):
    if os.name != "nt":
        raise RuntimeError("开机自启动仅支持 Windows 平台")
    import winreg
    access = winreg.KEY_SET_VALUE if write else winreg.KEY_READ
    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, access)


def get_command() -> str:
    try:
        with _open_run_key() as key:
            value, _ = __import__("winreg").QueryValueEx(key, APP_RUN_NAME)
            return str(value)
    except FileNotFoundError:
        return ""
    except OSError:
        return ""


def is_enabled() -> bool:
    return bool(get_command())


def enable(script: Path | None = None) -> str:
    import winreg
    cmd = startup_command(script, background=True)
    with _open_run_key(write=True) as key:
        winreg.SetValueEx(key, APP_RUN_NAME, 0, winreg.REG_SZ, cmd)
    return cmd


def disable() -> None:
    import winreg
    try:
        with _open_run_key(write=True) as key:
            winreg.DeleteValue(key, APP_RUN_NAME)
    except FileNotFoundError:
        pass


def status_text() -> str:
    cmd = get_command()
    if not cmd:
        return "开机自启动: 未启用"
    expected = startup_command(background=True)
    if cmd == expected:
        return f"开机自启动: 已启用 (后台常驻)\n  命令: {cmd}"
    return f"开机自启动: 已启用 (自定义命令)\n  命令: {cmd}\n  推荐: {expected}"
