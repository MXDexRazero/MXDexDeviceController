"""单实例控制：同一时间只允许运行一个 MXDexDeviceController。

实现方式：
1. Windows 命名互斥量（Local\\MXDexDeviceController_SingleInstance），进程退出自动释放；
2. 兼容旧版本实例：检测 runtime/panel.port、runtime/panel.pid 与托盘/宿主窗口是否存在；
3. 新实例发现已有实例时不启动第二套托盘/服务，而是唤起已有实例的面板窗口后退出。
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import time
import urllib.request
from ctypes import wintypes as W
from pathlib import Path
from typing import Optional

IS_WIN = sys.platform == "win32"
RUNTIME_DIR = Path(__file__).resolve().parents[1] / "runtime"
PID_FILE = RUNTIME_DIR / "panel.pid"
PORT_FILE = RUNTIME_DIR / "panel.port"

MUTEX_NAME = "Local\\MXDexDeviceController_SingleInstance"
ERROR_ALREADY_EXISTS = 183
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
WM_TRAY = 0x8000 + 1
WM_LBUTTONDBLCLK = 0x0203

if IS_WIN:
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, W.BOOL, W.LPCWSTR]
    _kernel32.CreateMutexW.restype = W.HANDLE
    _kernel32.CloseHandle.argtypes = [W.HANDLE]
    _kernel32.CloseHandle.restype = W.BOOL
    _kernel32.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    _kernel32.OpenProcess.restype = W.HANDLE
    _kernel32.GetExitCodeProcess.argtypes = [W.HANDLE, ctypes.POINTER(W.DWORD)]
    _kernel32.GetExitCodeProcess.restype = W.BOOL
    _user32.FindWindowW.argtypes = [W.LPCWSTR, W.LPCWSTR]
    _user32.FindWindowW.restype = W.HWND
    _user32.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    _user32.PostMessageW.restype = W.BOOL
    _user32.ShowWindow.argtypes = [W.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = W.BOOL
    _user32.SetForegroundWindow.argtypes = [W.HWND]
    _user32.SetForegroundWindow.restype = W.BOOL


class SingleInstance:
    """命名互斥量守卫；进程退出或 close() 后自动释放。"""

    def __init__(self, name: str = MUTEX_NAME):
        self.handle = None
        self.already_running = False
        if not IS_WIN:
            return
        handle = _kernel32.CreateMutexW(None, True, name)
        err = ctypes.get_last_error()
        self.handle = handle
        self.already_running = err == ERROR_ALREADY_EXISTS

    def close(self) -> None:
        if IS_WIN and self.handle:
            _kernel32.CloseHandle(self.handle)
            self.handle = None


def _pid_alive(pid: int) -> bool:
    if not IS_WIN or pid <= 0:
        return False
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = W.DWORD()
        if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        _kernel32.CloseHandle(handle)


def _read_runtime_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def wait_for_pid_exit(pid: int, timeout: float = 20.0) -> bool:
    """等待指定进程退出（用于重启程序时等待旧实例释放单实例互斥量与端口）。"""
    if pid <= 0:
        return True
    deadline = time.monotonic() + timeout
    while True:
        if not _pid_alive(pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def existing_instance_running() -> bool:
    """不依赖互斥量，额外检测旧版本/残留运行实例。"""
    if not IS_WIN:
        return False
    port_text = _read_runtime_file(PORT_FILE)
    if port_text.isdigit():
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{int(port_text)}/api/state", timeout=0.8
            ) as resp:
                if resp.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            pass
    pid_text = _read_runtime_file(PID_FILE)
    if pid_text.isdigit() and _pid_alive(int(pid_text)):
        return True
    if _user32.FindWindowW("MXDexTrayWindowClass", None):
        return True
    return False


def focus_existing_instance() -> bool:
    """唤起正在运行的实例面板：优先本地控制端口，其次托盘消息/宿主窗口。"""
    if not IS_WIN:
        return False
    # 轮询等待：应对已有实例刚启动尚未写完端口文件的短暂竞态
    for attempt in range(16):
        # 1) 通过已运行实例的本地 HTTP 控制端口请求显示面板（后台实例会按需拉起 WebView2 窗口）
        port_text = _read_runtime_file(PORT_FILE)
        if port_text.isdigit():
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{int(port_text)}/api/action",
                    data=json.dumps({"action": "show"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    if resp.status == 200:
                        time.sleep(0.3)
                        return True
            except Exception:  # noqa: BLE001
                pass
        # 2) 回退：向托盘隐藏窗口发送双击消息触发 on_open -> show_panel
        tray = _user32.FindWindowW("MXDexTrayWindowClass", None)
        if tray:
            _user32.PostMessageW(tray, WM_TRAY, 0, WM_LBUTTONDBLCLK)
            return True
        # 3) 回退：WebView2 宿主窗口已存在则直接置前
        host = _user32.FindWindowW("MXDexWebView2HostClass", None)
        if host:
            _user32.ShowWindow(host, 9)  # SW_RESTORE
            _user32.SetForegroundWindow(host)
            return True
        if attempt < 15:
            time.sleep(0.15)
    return False
