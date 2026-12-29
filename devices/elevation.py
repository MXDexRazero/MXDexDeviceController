"""启动时自动获取管理员权限（可选，通过 UAC 以管理员身份重启自身）。

仅在设置中开启「自动获取管理员权限」且当前进程未提权时，在每次启动
（面板 / 后台常驻 / 交互式控制台 / 托盘重启）通过 ShellExecuteExW 的
``runas`` 动词重新启动同一命令；原进程退出，新进程继承管理员令牌，
随后由正常的启动流程自动连接并恢复设备。

为避免死循环：
- 提权后的子进程会带上 ``--no-auto-elevate`` 参数（同时设置环境变量），
  即使因某种原因未获得管理员令牌也不会再次弹 UAC；
- 子进程启动后先等待原进程退出（``--elevate-wait-pid``），避免单实例
  互斥量/端口文件竞态导致新实例误判"已在运行"而退出；
- 用户取消 UAC 或提权失败时返回结果，由调用方以普通权限继续启动。
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

IS_WIN = sys.platform == "win32"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_SKIP = "MXDEX_NO_AUTO_ELEVATE"
ERROR_CANCELLED = 1223
SEE_MASK_NOCLOSEPROCESS = 0x00000040

if IS_WIN:
    from ctypes import wintypes as W

    class _SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_uint32), ("fMask", ctypes.c_uint32),
            ("hwnd", ctypes.c_void_p), ("lpVerb", ctypes.c_wchar_p),
            ("lpFile", ctypes.c_wchar_p), ("lpParameters", ctypes.c_wchar_p),
            ("lpDirectory", ctypes.c_wchar_p), ("nShow", ctypes.c_int),
            ("hInstApp", ctypes.c_void_p), ("lpIDList", ctypes.c_void_p),
            ("lpClass", ctypes.c_wchar_p), ("hkeyClass", ctypes.c_void_p),
            ("dwHotKey", ctypes.c_uint32), ("hIconOrMonitor", ctypes.c_void_p),
            ("hProcess", ctypes.c_void_p),
        ]

    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    _kernel32.CloseHandle.restype = ctypes.c_int
else:  # pragma: no cover - 非 Windows 仅保留占位
    _SHELLEXECUTEINFOW = None
    _shell32 = None
    _kernel32 = None


def is_elevated() -> bool:
    """当前进程是否已拥有管理员权限。"""
    if not IS_WIN:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _launcher_exe(console: bool = False) -> str:
    """面板/后台优先使用 pythonw.exe；交互式控制台保留 python.exe 以显示控制台。"""
    exe = sys.executable or "python.exe"
    if console:
        return exe
    if os.name == "nt":
        try:
            cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
            if os.path.isfile(cand):
                return cand
        except OSError:
            pass
    return exe


def _write_log(message: str) -> None:
    try:
        log = PROJECT_ROOT / "runtime" / "auto_admin.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


def launch_elevated(argv: List[str], background: bool = False,
                    console: bool = False) -> Dict[str, Any]:
    """通过 UAC 以管理员身份重启自身，返回 {launched, cancelled, error}。"""
    if not IS_WIN:
        return {"launched": False, "cancelled": False, "error": "仅 Windows 支持管理员提权"}
    script = PROJECT_ROOT / "MXDexDeviceController.py"
    exe = _launcher_exe(console=console)
    child_args: List[str] = ["--no-auto-elevate"]
    if IS_WIN:
        child_args += ["--elevate-wait-pid", str(os.getpid())]
    child_args += [str(arg) for arg in argv]
    params = subprocess.list2cmdline([str(script), *child_args])
    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = exe
    sei.lpParameters = params
    sei.lpDirectory = str(PROJECT_ROOT)
    sei.nShow = 0 if background else 1
    _shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    _shell32.ShellExecuteExW.restype = ctypes.c_int
    ok = _shell32.ShellExecuteExW(ctypes.byref(sei))
    if not ok:
        err = ctypes.get_last_error()
        if err == ERROR_CANCELLED:
            return {"launched": False, "cancelled": True, "error": ""}
        return {"launched": False, "cancelled": False, "error": f"WinError {err}"}
    if sei.hProcess:
        try:
            _kernel32.CloseHandle(sei.hProcess)
        except Exception:  # noqa: BLE001
            pass
    return {"launched": True, "cancelled": False, "error": ""}


def maybe_elevate_on_startup(argv: Optional[List[str]] = None,
                             background: bool = False,
                             console: bool = False) -> Dict[str, Any]:
    """根据「自动获取管理员权限」设置决定是否通过 UAC 重启为管理员进程。

    返回字典：
      enabled  - 设置是否开启
      elevated - 当前进程是否已经是管理员
      needed   - 是否需要请求提权
      launched - 是否已成功启动提权后的新进程（调用方应退出原进程）
      cancelled / error - 取消或失败信息（调用方可继续以普通权限运行）
    """
    result: Dict[str, Any] = {
        "enabled": False, "elevated": False, "needed": False,
        "launched": False, "cancelled": False, "error": "",
    }
    try:
        from . import preferences
        enabled = preferences.auto_admin_enabled()
    except Exception:  # noqa: BLE001
        enabled = False
    elevated = is_elevated()
    result["enabled"] = enabled
    result["elevated"] = elevated
    if not enabled or not IS_WIN or elevated:
        return result
    args = list(sys.argv[1:] if argv is None else argv)
    if ENV_SKIP in os.environ or "--no-auto-elevate" in args:
        return result
    result["needed"] = True
    res = launch_elevated(args, background=background, console=console)
    result.update({
        "launched": bool(res.get("launched")),
        "cancelled": bool(res.get("cancelled")),
        "error": str(res.get("error") or ""),
    })
    if result["launched"]:
        _write_log(f"launched elevated process: args={args!r} background={background}")
    elif result["cancelled"]:
        _write_log("elevation cancelled by user; continue non-elevated")
    else:
        _write_log(f"elevation failed: {result['error']}; continue non-elevated")
    return result
