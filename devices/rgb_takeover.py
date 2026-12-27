r"""RGB 灯光接管监测与权限拿回。

后台定时回读真实 RGB 硬件当前灯效并与 MXDex 最近一次下发目标比对；
同时检查已知冲突灯控程序（iGameCenter / ASRRGBLED / SignalRGB / OpenRGB /
罗技 G HUB）是否正在运行。发现硬件被接管时通知面板弹出提示，用户点击
「拿回灯光控制权」后结束冲突进程（必要时通过 UAC 提权）并重新下发目标灯效。
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import constants as C

IS_WIN = sys.platform == "win32"
TAKEOVER_CHECK_INTERVAL = 5.0
TAKEOVER_INITIAL_DELAY = 4.0
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_INVALID_HANDLE = 0xFFFFFFFFFFFFFFFF

_MONITOR_LOCK = threading.RLock()

# exe 名称（小写）-> 展示名称与对应适配器（"*" 表示全部真实 RGB 适配器）
PROCESS_RULES: Dict[str, Dict[str, Any]] = {
    "igamecenter.exe": {
        "label": "七彩虹 iGameCenter",
        "adapters": ("colorful_gpu", "ene_dram"),
    },
    "igamecenter.service.exe": {
        "label": "七彩虹 iGameCenter 服务",
        "adapters": ("colorful_gpu", "ene_dram"),
    },
    "igamecenter.presentmon.exe": {
        "label": "七彩虹 iGameCenter",
        "adapters": ("colorful_gpu", "ene_dram"),
    },
    "asrrgbled.exe": {
        "label": "华擎 ASRRGBLED",
        "adapters": ("asrock_polychrome_usb", "asrock_rgb", "ene_dram"),
    },
    "asrpolychromergb.exe": {
        "label": "华擎 Polychrome RGB",
        "adapters": ("asrock_polychrome_usb", "asrock_rgb", "ene_dram"),
    },
    "asrpolychromeled.exe": {
        "label": "华擎 Polychrome RGB",
        "adapters": ("asrock_polychrome_usb", "asrock_rgb", "ene_dram"),
    },
    "signalrgb.exe": {
        "label": "SignalRGB",
        "adapters": ("*",),
    },
    "openrgb.exe": {
        "label": "OpenRGB",
        "adapters": ("*",),
    },
    "lghub.exe": {
        "label": "罗技 G HUB",
        "adapters": ("logitech_lightspeed",),
    },
}

# 已知占用 GPU 灯控 I2C 的后台服务（SYSTEM 权限运行，需要提权才能停止）
CONFLICT_SERVICES: Dict[str, Dict[str, Any]] = {
    "iGameCenterService": {
        "label": "七彩虹 iGameCenter 服务",
        "adapters": ("colorful_gpu", "ene_dram"),
    },
}

SERVICE_QUERY_STATUS = 0x0004
SERVICE_STOP = 0x0020
SC_MANAGER_CONNECT = 0x0001
SERVICE_CONTROL_STOP = 0x00000001
SERVICE_STOPPED = 0x00000001


class _SERVICE_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", ctypes.c_uint32),
        ("dwCurrentState", ctypes.c_uint32),
        ("dwControlsAccepted", ctypes.c_uint32),
        ("dwWin32ExitCode", ctypes.c_uint32),
        ("dwServiceSpecificExitCode", ctypes.c_uint32),
        ("dwCheckPoint", ctypes.c_uint32),
        ("dwWaitHint", ctypes.c_uint32),
    ]


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32), ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_uint32), ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32), ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_uint32), ("szExeFile", ctypes.c_wchar * 260),
    ]


def list_processes() -> List[Dict[str, Any]]:
    """返回当前系统进程列表（pid 与 exe 文件名）。"""
    if not IS_WIN:
        return []
    try:
        k32 = ctypes.windll.kernel32
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == _INVALID_HANDLE:
            return []
        result: List[Dict[str, Any]] = []
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                name = entry.szExeFile or ""
                if name:
                    result.append({"pid": int(entry.th32ProcessID), "name": name})
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(ctypes.c_void_p(snap))
        return result
    except Exception:  # noqa: BLE001
        return []


def _adapter_matches(adapter: str, scopes: Tuple[str, ...]) -> bool:
    name = str(adapter or "").lower()
    if not name:
        return False
    for scope in scopes:
        key = str(scope).lower()
        if key == "*" or name == key or name.startswith(key + "_"):
            return True
    return False


def conflicting_processes(adapter: str,
                          processes: Optional[List[Dict[str, Any]]] = None
                          ) -> List[Dict[str, Any]]:
    """返回与指定适配器冲突且正在运行的已知灯控进程列表。"""
    procs = list_processes() if processes is None else processes
    rules = {exe: rule for exe, rule in PROCESS_RULES.items()
             if _adapter_matches(adapter, tuple(rule.get("adapters", ())))}
    if not rules:
        return []
    found: List[Dict[str, Any]] = []
    seen = set()
    for proc in procs:
        exe = str(proc.get("name") or "").lower()
        rule = rules.get(exe)
        if rule is None:
            continue
        pid = int(proc.get("pid", 0) or 0)
        key = (pid, exe)
        if key in seen:
            continue
        seen.add(key)
        found.append({"pid": pid, "name": exe, "label": str(rule.get("label") or exe)})
    return found


def _empty_snapshot(now: float) -> Dict[str, Any]:
    return {"active": False, "devices": [], "processes": [], "signature": "",
            "message": "", "checked_at": now}


def detect(mgr: Any, processes: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """扫描一次 RGB 硬件，返回接管状态快照（不修改硬件）。"""
    with _MONITOR_LOCK:
        now = time.time()
        if mgr is None:
            return _empty_snapshot(now)
        procs = list_processes() if processes is None else list(processes)
        try:
            rgb_devices = list(mgr.list_devices(C.Category.RGB))
        except Exception:  # noqa: BLE001
            rgb_devices = []
        devices: List[Dict[str, Any]] = []
        used_procs: Dict[int, Dict[str, Any]] = {}
        applying = getattr(mgr, "_rgb_applying", None)
        for st in rgb_devices:
            if applying:
                try:
                    if st.descriptor.id in applying:
                        continue
                except Exception:  # noqa: BLE001
                    pass
            try:
                if st.descriptor.adapter == "virtual" or not st.online:
                    continue
                if hasattr(mgr, "is_controllable") and not mgr.is_controllable(st.descriptor.id):
                    continue
            except Exception:  # noqa: BLE001
                continue
            adapter = getattr(mgr, "adapter_map", {}).get(st.descriptor.id)
            # 桥接等非 real 模式不做硬件状态回读，但仍按进程规则监测占用程序
            result: Optional[Dict[str, Any]] = None
            check = getattr(adapter, "takeover_state", None) if st.mode == "real" else None
            if adapter is None and st.mode == "real":
                continue
            if callable(check):
                try:
                    result = check(dict(st.target))
                except Exception:  # noqa: BLE001
                    result = None
            taken = False
            if isinstance(result, dict) and result.get("supported", True) is not False:
                if result.get("taken_over"):
                    taken = True
                    reason = str(result.get("reason") or "硬件灯效状态已被其他程序改写")
                else:
                    reason = ""
            else:
                reason = ""
            matched = conflicting_processes(st.descriptor.adapter, procs)
            if matched:
                labels = "、".join(dict.fromkeys(p["label"] for p in matched))
                if taken:
                    reason = f"{reason}；占用程序：{labels}" if reason else f"占用程序：{labels}"
                else:
                    taken = True
                    reason = f"检测到 {labels} 正在运行，可能已接管该硬件"
            if not taken:
                continue
            for proc in matched:
                used_procs[int(proc.get("pid", 0) or 0)] = proc
            devices.append({
                "id": st.descriptor.id,
                "name": st.descriptor.name,
                "adapter": st.descriptor.adapter,
                "reason": reason or "硬件灯效状态已被其他程序改写",
            })
        if not devices:
            return _empty_snapshot(now)
        processes_out = sorted(used_procs.values(), key=lambda p: (p.get("name", ""), p.get("pid", 0)))
        names = "、".join(d["name"] for d in devices[:6])
        if len(devices) > 6:
            names += f" 等 {len(devices)} 个设备"
        proc_labels = "、".join(dict.fromkeys(p["label"] for p in processes_out))
        if proc_labels:
            message = (f"检测到 RGB 硬件被其他程序接管：{names}（占用程序：{proc_labels}）。"
                       f"请点击「拿回灯光控制权」结束占用程序并重新应用灯光。")
        else:
            message = (f"检测到 RGB 硬件已被其他程序接管或修改：{names}。"
                       f"请点击「拿回灯光控制权」重新应用灯光。")
        sig_parts = [f"{d['id']}:{d['reason']}" for d in devices]
        sig_parts += [f"proc:{p['pid']}:{p['name']}" for p in processes_out]
        return {
            "active": True,
            "devices": devices,
            "processes": processes_out,
            "signature": "|".join(sig_parts),
            "message": message,
            "checked_at": now,
        }


# ---------------------------------------------------------------------------
# 拿回控制权：结束后台灯控进程 + 重新应用目标灯效
# ---------------------------------------------------------------------------
def _terminate_pid(pid: int) -> bool:
    if not IS_WIN:
        return False
    try:
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        handle = k32.OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
        if not handle:
            return False
        try:
            k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            return bool(k32.TerminateProcess(handle, 0))
        finally:
            k32.CloseHandle(ctypes.c_void_p(handle))
    except Exception:  # noqa: BLE001
        return False


def _wait_pid_gone(pids: set, timeout: float = 1.5) -> None:
    if not pids or not IS_WIN:
        return
    deadline = time.time() + max(0.1, timeout)
    while time.time() < deadline:
        alive = {int(p.get("pid", 0)) for p in list_processes()}
        if not (pids & alive):
            return
        time.sleep(0.08)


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


def _elevated_python() -> str:
    py = sys.executable or "python.exe"
    if os.name == "nt":
        candidate = os.path.join(os.path.dirname(py), "pythonw.exe")
        if os.path.exists(candidate):
            return candidate
    return py


def run_elevated_stop_rgb_conflicts(timeout_ms: int = 45000) -> bool:
    """通过 UAC 提权执行 ``stop-rgb-conflicts`` 结束占用灯控进程。"""
    if not IS_WIN:
        raise RuntimeError("仅 Windows 支持拿回 RGB 灯光控制权")
    script = _PROJECT_ROOT / "MXDexDeviceController.py"
    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = _elevated_python()
    sei.lpParameters = f'"{script}" stop-rgb-conflicts'
    sei.lpDirectory = str(script.parent)
    sei.nShow = 0  # SW_HIDE
    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = ctypes.c_int
    ok = shell32.ShellExecuteExW(ctypes.byref(sei))
    if not ok:
        err = ctypes.get_last_error()
        if err == 1223:  # ERROR_CANCELLED
            raise RuntimeError("已取消管理员授权，无法结束占用程序")
        raise RuntimeError(f"请求管理员权限失败（WinError {err}）")
    proc = sei.hProcess
    if proc:
        try:
            k32 = ctypes.windll.kernel32
            k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            k32.WaitForSingleObject.restype = ctypes.c_uint32
            k32.WaitForSingleObject(proc, timeout_ms)
            k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            code = ctypes.c_uint32(1)
            k32.GetExitCodeProcess(proc, ctypes.byref(code))
            return code.value == 0
        finally:
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(proc))
    return True


def _stop_service(name: str, timeout: float = 3.0) -> bool:
    """停止指定 Windows 服务（需要管理员权限），成功或已停止返回 True。"""
    if not IS_WIN:
        return False
    try:
        adv = ctypes.windll.advapi32
        adv.OpenSCManagerW.restype = ctypes.c_void_p
        adv.OpenSCManagerW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
        adv.OpenServiceW.restype = ctypes.c_void_p
        adv.OpenServiceW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32]
        adv.ControlService.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                       ctypes.POINTER(_SERVICE_STATUS)]
        adv.QueryServiceStatus.argtypes = [ctypes.c_void_p, ctypes.POINTER(_SERVICE_STATUS)]
        adv.CloseServiceHandle.argtypes = [ctypes.c_void_p]
        scm = adv.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
        if not scm:
            return False
        try:
            svc = adv.OpenServiceW(scm, name, SERVICE_STOP | SERVICE_QUERY_STATUS)
            if not svc:
                return False
            try:
                status = _SERVICE_STATUS()
                if not adv.QueryServiceStatus(svc, ctypes.byref(status)):
                    return False
                if status.dwCurrentState == SERVICE_STOPPED:
                    return True
                adv.ControlService(svc, SERVICE_CONTROL_STOP, ctypes.byref(status))
                deadline = time.time() + max(0.2, timeout)
                while time.time() < deadline:
                    if not adv.QueryServiceStatus(svc, ctypes.byref(status)):
                        break
                    if status.dwCurrentState == SERVICE_STOPPED:
                        return True
                    time.sleep(0.1)
                return status.dwCurrentState == SERVICE_STOPPED
            finally:
                adv.CloseServiceHandle(svc)
        finally:
            adv.CloseServiceHandle(scm)
    except Exception:  # noqa: BLE001
        return False


def stop_conflicting_services(timeout: float = 3.0) -> List[str]:
    """停止所有已知冲突灯控服务，返回实际已停止（或本就未运行）的服务名列表。"""
    stopped: List[str] = []
    for name in CONFLICT_SERVICES:
        if _stop_service(name, timeout=timeout):
            stopped.append(name)
    return stopped


def kill_all_conflicting_processes(timeout: float = 2.0) -> bool:
    """停止冲突灯控服务并结束所有已知冲突灯控进程（供提权助手与面板按钮使用）。"""
    stop_conflicting_services()
    processes = list_processes()
    targets = [p for p in processes
               if str(p.get("name") or "").lower() in PROCESS_RULES]
    if not targets:
        return True
    pids = {int(p.get("pid", 0) or 0) for p in targets}
    for pid in pids:
        _terminate_pid(pid)
    deadline = time.time() + max(0.2, timeout)
    while time.time() < deadline:
        alive = {int(p.get("pid", 0)) for p in list_processes()} & pids
        if not alive:
            return True
        time.sleep(0.08)
    return not ({int(p.get("pid", 0)) for p in list_processes()} & pids)


def _terminate_processes(procs: List[Dict[str, Any]]
                         ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """结束指定进程（失败时尝试 UAC 提权），返回 (已结束, 未结束)。"""
    if not procs:
        return [], []
    by_pid: Dict[int, Dict[str, Any]] = {}
    for proc in procs:
        pid = int(proc.get("pid", 0) or 0)
        if pid > 0:
            by_pid[pid] = proc
    if not by_pid:
        return [], []
    # 占用进程可能由 SYSTEM 服务托管：先尝试停服务（无权限时静默失败，随后走 UAC 提权）
    try:
        stop_conflicting_services()
    except Exception:  # noqa: BLE001
        pass
    for pid in by_pid:
        _terminate_pid(pid)
    _wait_pid_gone(set(by_pid), 1.5)
    alive = {int(p.get("pid", 0)) for p in list_processes()}
    remaining = [proc for pid, proc in by_pid.items() if pid in alive]
    if remaining:
        try:
            run_elevated_stop_rgb_conflicts()
        except Exception as exc:  # noqa: BLE001
            failed = [dict(proc, error=str(exc)) for pid, proc in by_pid.items()
                      if pid in alive]
            stopped = [proc for pid, proc in by_pid.items() if pid not in alive]
            return stopped, failed
        _wait_pid_gone({int(proc.get("pid", 0)) for proc in remaining}, 1.5)
        alive = {int(p.get("pid", 0)) for p in list_processes()}
    stopped = [proc for pid, proc in by_pid.items() if pid not in alive]
    failed = [proc for pid, proc in by_pid.items() if pid in alive]
    return stopped, failed


def reclaim(mgr: Any, snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """拿回灯光控制权：结束占用进程并重新应用被接管设备的当前目标灯效。

    ``snapshot`` 为面板当前锁定的接管快照：即使用户点击按钮时瞬时检测已正常，
    也仍会按快照重新初始化硬件会话并强制重新下发目标灯效。
    """
    with _MONITOR_LOCK:
        if mgr is None:
            raise RuntimeError("设备管理器未就绪")
        fresh = detect(mgr)
        devices: List[Dict[str, Any]] = []
        if isinstance(snapshot, dict) and snapshot.get("active") and snapshot.get("devices"):
            devices = [dict(d) for d in snapshot.get("devices", [])]
            snap_processes = list(snapshot.get("processes") or [])
        elif fresh.get("active"):
            devices = [dict(d) for d in fresh.get("devices", [])]
            snap_processes = list(fresh.get("processes") or [])
        else:
            return {
                "reclaimed": False, "stopped": [], "failed_processes": [],
                "reapplied": [], "failed_devices": [], "still_active": False,
                "message": "当前未检测到 RGB 硬件被其他程序接管",
            }
        procs_now = list_processes()
        target_procs: List[Dict[str, Any]] = []
        seen_pids = set()
        for dev in devices:
            for proc in conflicting_processes(str(dev.get("adapter") or ""), procs_now):
                pid = int(proc.get("pid", 0) or 0)
                if pid not in seen_pids:
                    seen_pids.add(pid)
                    target_procs.append(proc)
        # 快照里记录但当前进程列表仍存活的同名冲突进程也纳入结束范围
        alive_names = {str(p.get("name") or "").lower() for p in procs_now}
        for proc in snap_processes:
            name = str(proc.get("name") or "").lower()
            if name in PROCESS_RULES and name in alive_names:
                for live in procs_now:
                    if str(live.get("name") or "").lower() != name:
                        continue
                    pid = int(live.get("pid", 0) or 0)
                    if pid not in seen_pids:
                        seen_pids.add(pid)
                        target_procs.append({
                            "pid": pid, "name": name,
                            "label": str(PROCESS_RULES[name].get("label") or name),
                        })
        stopped, failed_procs = _terminate_processes(target_procs)

        reapplied: List[str] = []
        failed_devices: List[Dict[str, str]] = []
        for dev in devices:
            dev_id = str(dev.get("id") or "")
            if not dev_id:
                continue
            try:
                st = mgr.get(dev_id)
                adapter = getattr(mgr, "adapter_map", {}).get(dev_id)
                reinit = getattr(adapter, "reclaim_control", None)
                if callable(reinit):
                    reinit()
                mgr.set_rgb(dev_id, **dict(st.target))
                reapplied.append(dev_id)
            except Exception as exc:  # noqa: BLE001
                failed_devices.append({"id": dev_id, "error": str(exc)})

        try:
            still = detect(mgr)
        except Exception:  # noqa: BLE001
            still = None
        still_active = bool(still and still.get("active")) or bool(failed_devices)
        parts: List[str] = []
        if stopped:
            parts.append("已结束占用程序：" + "、".join(
                f"{p.get('label') or p.get('name')}({p.get('name')})" for p in stopped))
        if failed_procs:
            err = failed_procs[0].get("error") if failed_procs else ""
            parts.append("未能结束占用程序：" + "、".join(
                f"{p.get('name')}" for p in failed_procs) + (f"（{err}）" if err else ""))
        if reapplied:
            parts.append(f"已重新应用 {len(reapplied)} 个设备的灯光")
        if failed_devices:
            parts.append(f"{len(failed_devices)} 个设备重新应用失败")
        if still_active:
            parts.append("仍检测到接管，请检查是否还有其他灯控程序")
        elif still is not None or reapplied:
            parts.append("灯光控制权已拿回")
        return {
            "reclaimed": bool(reapplied) and not still_active,
            "stopped": stopped,
            "failed_processes": failed_procs,
            "reapplied": reapplied,
            "failed_devices": failed_devices,
            "still_active": still_active,
            "message": "；".join(parts) or "未发现需要处理的接管程序",
        }
