"""NVIDIA GPU 超频调校核心（NVML 直控 + 提权助手 + 模拟后端）。

类七彩虹 iGC「硬件调控」：核心/显存频率偏移、功耗上限、核心温度上限、安全时间
（应用后倒计时内未确认自动恢复默认）、风扇自动/手动/自定义曲线与风扇停转。

底层通过系统自带 ``nvml.dll``（NVIDIA 驱动）的 ctypes 接口读写：
- 时钟偏移：``nvmlDeviceGetClockOffsets`` / ``nvmlDeviceSetClockOffsets``（P0，Graphics/Mem）
- 功耗上限：``nvmlDeviceSetPowerManagementLimit``（毫瓦）
- 温度上限：``nvmlDeviceSetTemperatureThreshold``（ACOUSTIC 阈值）
- 风扇：``nvmlDeviceSetFanSpeed_v2`` / ``nvmlDeviceSetDefaultFanSpeed_v2``

NVML 写操作需要管理员权限：非提权面板通过 UAC 启动一次性本机回环提权助手
``pythonw MXDexDeviceController.py gpu-oc-helper --port N --token T``（仅监听 127.0.0.1，
token 鉴权），读写分离：非提权进程只读探测，写入/恢复交给助手执行。
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import secrets
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from . import constants as C
from .models import compute_gpu_fan_speed

IS_WIN = sys.platform == "win32"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = PROJECT_ROOT / "runtime"
GPU_HELPER_FILE = RUNTIME_DIR / "gpu_oc_helper.json"
GPU_HELPER_LOG = RUNTIME_DIR / "gpu_oc_helper.log"

# NVML 常量
NVML_TEMPERATURE_GPU = 0
NVML_CLOCK_GRAPHICS = 0
NVML_CLOCK_SMEM = 1
NVML_CLOCK_MEM = 2
NVML_PSTATE_0 = 0
NVML_TEMP_THRESHOLD_GPU_MAX = 3
NVML_TEMP_THRESHOLD_ACOUSTIC_MIN = 4
NVML_TEMP_THRESHOLD_ACOUSTIC_CURR = 5
NVML_TEMP_THRESHOLD_ACOUSTIC_MAX = 6

_NVML_ERROR_NAMES = {
    0: "NVML_SUCCESS",
    1: "NVML_ERROR_UNINITIALIZED",
    2: "NVML_ERROR_INVALID_ARGUMENT",
    3: "NVML_ERROR_NOT_SUPPORTED",
    4: "NVML_ERROR_NO_PERMISSION",
    5: "NVML_ERROR_ALREADY_INITIALIZED",
    6: "NVML_ERROR_NOT_FOUND",
    7: "NVML_ERROR_INSUFFICIENT_SIZE",
    8: "NVML_ERROR_INSUFFICIENT_POWER",
    9: "NVML_ERROR_DRIVER_NOT_LOADED",
    10: "NVML_ERROR_TIMEOUT",
    11: "NVML_ERROR_IRQ_ISSUE",
    12: "NVML_ERROR_LIBRARY_NOT_FOUND",
    13: "NVML_ERROR_FUNCTION_NOT_FOUND",
    14: "NVML_ERROR_CORRUPTED_INFOROM",
    15: "NVML_ERROR_GPU_IS_LOST",
    16: "NVML_ERROR_RESET_REQUIRED",
    17: "NVML_ERROR_OPERATING_SYSTEM",
    18: "NVML_ERROR_LIB_RM_VERSION_MISMATCH",
    19: "NVML_ERROR_IN_USE",
    20: "NVML_ERROR_MEMORY",
    21: "NVML_ERROR_NO_DATA",
    999: "NVML_ERROR_UNKNOWN",
}


class NvmlError(RuntimeError):
    """NVML 调用返回非 0 错误码。"""

    def __init__(self, code: int, action: str):
        self.code = int(code)
        self.action = action
        self.name = _NVML_ERROR_NAMES.get(self.code, f"NVML_ERROR_{self.code}")
        super().__init__(f"{action} 失败: {self.name} ({self.code})")


# ------------------------------------------------------------------ Win32 工具
if IS_WIN:
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _INVALID_HANDLE = ctypes.c_void_p(-1).value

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


def is_elevated() -> bool:
    if not IS_WIN:
        return False
    try:
        return bool(_shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _pid_alive(pid: int) -> bool:
    if not IS_WIN or not pid:
        return False
    try:
        _k32.OpenProcess.restype = ctypes.c_void_p
        _k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        handle = _k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle or handle == _INVALID_HANDLE:
            return False
        try:
            _k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            code = ctypes.c_uint32(0)
            ok = _k32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok and code.value == 259)  # STILL_ACTIVE
        finally:
            _k32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return False


def _entry_script() -> str:
    return str(PROJECT_ROOT / "MXDexDeviceController.py")


def _elevated_python() -> str:
    py = sys.executable or "python.exe"
    if os.name == "nt":
        candidate = os.path.join(os.path.dirname(py), "pythonw.exe")
        if os.path.exists(candidate):
            return candidate
    return py


def _helper_log(message: str) -> None:
    try:
        GPU_HELPER_LOG.parent.mkdir(parents=True, exist_ok=True)
        with GPU_HELPER_LOG.open("a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + message + "\n")
    except OSError:
        pass


# ------------------------------------------------------------------ NVML 结构体
if IS_WIN:
    class _NvmlClockOffset(ctypes.Structure):
        _fields_ = [
            ("version", ctypes.c_uint),
            ("type", ctypes.c_int),
            ("pstate", ctypes.c_int),
            ("clockOffsetMHz", ctypes.c_int),
            ("minClockOffsetMHz", ctypes.c_int),
            ("maxClockOffsetMHz", ctypes.c_int),
        ]

        @property
        def ver(self) -> int:
            return (ctypes.sizeof(self) & 0xFFFF) | (1 << 24)

    class _NvmlUtilization(ctypes.Structure):
        _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

    class _NvmlMemory(ctypes.Structure):
        _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong),
                    ("used", ctypes.c_ulonglong)]
else:  # pragma: no cover - 非 Windows 仅保留占位
    _NvmlClockOffset = _NvmlUtilization = _NvmlMemory = None


class NvmlBackend:
    """NVIDIA NVML 真实硬件后端（只读探测普通权限即可，写入需要管理员）。"""

    def __init__(self, device_index: int = 0, dll_path: Optional[str] = None):
        if not IS_WIN:
            raise RuntimeError("GPU 超频仅支持 Windows + NVIDIA 显卡")
        self.device_index = int(device_index)
        self._lib = None
        self._fns: Dict[str, Any] = {}
        self._handle: Optional[ctypes.c_void_p] = None
        self._closed = False
        self._defaults: Dict[str, Any] = {}
        self.gpu_name = ""
        self.driver = ""
        candidates = [dll_path] if dll_path else []
        if not dll_path:
            try:
                from . import preferences
                configured = preferences.dependency_path("nvml")
                if configured:
                    candidates.append(configured)
            except Exception:  # noqa: BLE001
                pass
        candidates += [
            str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvml.dll"),
            "nvml.dll",
        ]
        last_exc: Optional[Exception] = None
        for cand in candidates:
            try:
                self._lib = ctypes.WinDLL(cand)
                break
            except OSError as exc:  # noqa: PERF203
                last_exc = exc
        if self._lib is None:
            raise RuntimeError(f"未找到 nvml.dll（请确认已安装 NVIDIA 显卡驱动）: {last_exc}")
        self._chk(self._raw("nvmlInit_v2", [])(), "初始化 NVML")
        try:
            self._init_device()
        except Exception:
            self.close()
            raise

    # ---- 基础调用封装 ----
    def _raw(self, name: str, argtypes: list):
        fn = self._fns.get(name)
        if fn is False:
            raise AttributeError(name)
        if fn is None:
            try:
                fn = getattr(self._lib, name)
            except AttributeError:
                self._fns[name] = False
                raise
            fn.argtypes = argtypes
            fn.restype = ctypes.c_int
            self._fns[name] = fn
        return fn

    def _opt(self, name: str, argtypes: list):
        """可选函数：驱动过旧不存在时返回 None。"""
        try:
            return self._raw(name, argtypes)
        except AttributeError:
            return None

    @staticmethod
    def _chk(ret: int, action: str) -> None:
        if ret != 0:
            raise NvmlError(ret, action)

    def _ensure_open(self) -> None:
        if self._closed or self._handle is None:
            raise RuntimeError("NVML 后端已关闭")

    def _init_device(self) -> None:
        count = ctypes.c_uint(0)
        self._chk(self._raw("nvmlDeviceGetCount_v2", [ctypes.POINTER(ctypes.c_uint)])(
            ctypes.byref(count)), "枚举 NVIDIA GPU")
        if count.value == 0:
            raise RuntimeError("未发现 NVIDIA GPU")
        if self.device_index >= count.value:
            raise RuntimeError(f"GPU 序号 {self.device_index} 超出范围（共 {count.value} 块）")
        handle = ctypes.c_void_p()
        self._chk(self._raw("nvmlDeviceGetHandleByIndex_v2", [
            ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)])(
            self.device_index, ctypes.byref(handle)), "打开 NVIDIA GPU")
        self._handle = handle
        buf = ctypes.create_string_buffer(96)
        if self._raw("nvmlDeviceGetName", [
                ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint])(handle, buf, 96) == 0:
            self.gpu_name = buf.value.decode("utf-8", "replace")
        else:
            self.gpu_name = f"NVIDIA GPU #{self.device_index}"
        dbuf = ctypes.create_string_buffer(80)
        if self._opt("nvmlSystemGetDriverVersion", [ctypes.c_char_p, ctypes.c_uint]) is not None:
            if self._fns["nvmlSystemGetDriverVersion"](dbuf, 80) == 0:
                self.driver = dbuf.value.decode("utf-8", "replace")
        self._capture_defaults()

    def _capture_defaults(self) -> None:
        """记录驱动默认值（默认功耗、默认温度上限、默认时钟偏移），用于「默认/自动回滚」。"""
        defaults: Dict[str, Any] = {
            "core_offset": 0, "mem_offset": 0,
            "power_limit_mw": None, "temp_limit": C.GPU_OC_TEMP_DEFAULT,
        }
        pw = ctypes.c_uint(0)
        fn = self._opt("nvmlDeviceGetPowerManagementDefaultLimit",
                       [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)])
        if fn is not None and fn(self._handle, ctypes.byref(pw)) == 0 and pw.value > 0:
            defaults["power_limit_mw"] = int(pw.value)
        tv = ctypes.c_int(0)
        fn = self._opt("nvmlDeviceGetTemperatureThreshold",
                       [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)])
        if fn is not None and fn(self._handle, NVML_TEMP_THRESHOLD_ACOUSTIC_CURR,
                                 ctypes.byref(tv)) == 0 and tv.value > 0:
            defaults["temp_limit"] = int(tv.value)
        get = self._opt("nvmlDeviceGetClockOffsets",
                        [ctypes.c_void_p, ctypes.POINTER(_NvmlClockOffset)])
        if get is not None:
            for key, ctype in (("core_offset", NVML_CLOCK_GRAPHICS), ("mem_offset", NVML_CLOCK_MEM)):
                info = _NvmlClockOffset()
                info.version = info.ver
                info.type = ctype
                info.pstate = NVML_PSTATE_0
                if get(self._handle, ctypes.byref(info)) == 0:
                    defaults[key] = int(info.clockOffsetMHz)
        self._defaults = defaults

    # ---- 只读遥测/能力 ----
    def _clock_info(self, names: tuple, ctype: int) -> Optional[int]:
        for name in names:
            fn = self._opt(name, [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])
            if fn is None:
                continue
            value = ctypes.c_uint(0)
            if fn(self._handle, ctype, ctypes.byref(value)) == 0:
                return int(value.value)
        return None

    def _read_clock_offsets(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        get = self._opt("nvmlDeviceGetClockOffsets",
                        [ctypes.c_void_p, ctypes.POINTER(_NvmlClockOffset)])
        supported = False
        for key, ctype, fallback in (
            ("core", NVML_CLOCK_GRAPHICS, (C.GPU_OC_CORE_OFFSET_MIN, C.GPU_OC_CORE_OFFSET_MAX)),
            ("mem", NVML_CLOCK_MEM, (C.GPU_OC_MEM_OFFSET_MIN, C.GPU_OC_MEM_OFFSET_MAX)),
        ):
            value, lo, hi = 0, None, None
            if get is not None:
                info = _NvmlClockOffset()
                info.version = info.ver
                info.type = ctype
                info.pstate = NVML_PSTATE_0
                if get(self._handle, ctypes.byref(info)) == 0:
                    value = int(info.clockOffsetMHz)
                    lo, hi = int(info.minClockOffsetMHz), int(info.maxClockOffsetMHz)
                    supported = True
            if lo is None:
                legacy = self._opt(
                    "nvmlDeviceGetGpcClkMinMaxVfOffset" if ctype == NVML_CLOCK_GRAPHICS
                    else "nvmlDeviceGetMemClkMinMaxVfOffset",
                    [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)])
                if legacy is not None:
                    a, b = ctypes.c_int(0), ctypes.c_int(0)
                    if legacy(self._handle, ctypes.byref(a), ctypes.byref(b)) == 0 and b.value > a.value:
                        lo, hi = int(a.value), int(b.value)
                        supported = True
            if lo is None:
                lo, hi = fallback
            result[f"{key}_offset"] = value
            result[f"{key}_offset_min"] = lo
            result[f"{key}_offset_max"] = hi
        result["clock_supported"] = supported
        return result

    def _read_power(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "power_w": None, "power_limit_w": None, "power_default_w": None,
            "power_min_pct": C.GPU_OC_POWER_MIN, "power_max_pct": C.GPU_OC_POWER_MAX,
            "power_supported": False,
        }
        usage = ctypes.c_uint(0)
        fn = self._opt("nvmlDeviceGetPowerUsage", [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)])
        if fn is not None and fn(self._handle, ctypes.byref(usage)) == 0:
            out["power_w"] = round(usage.value / 1000.0, 1)
        limit = ctypes.c_uint(0)
        fn = self._opt("nvmlDeviceGetPowerManagementLimit",
                       [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)])
        if fn is not None and fn(self._handle, ctypes.byref(limit)) == 0:
            out["power_limit_w"] = round(limit.value / 1000.0, 1)
        default_mw = self._defaults.get("power_limit_mw")
        if default_mw:
            out["power_default_w"] = round(default_mw / 1000.0, 1)
            fn = self._opt("nvmlDeviceGetPowerManagementLimitConstraints",
                           [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)])
            if fn is not None:
                lo, hi = ctypes.c_uint(0), ctypes.c_uint(0)
                if fn(self._handle, ctypes.byref(lo), ctypes.byref(hi)) == 0 and lo.value <= hi.value:
                    out["power_min_pct"] = max(1, int(math.ceil(lo.value * 100.0 / default_mw)))
                    out["power_max_pct"] = max(1, int(math.floor(hi.value * 100.0 / default_mw)))
                    out["power_supported"] = True
        return out

    def _read_temperature(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "temp_c": None, "temp_limit": C.GPU_OC_TEMP_DEFAULT,
            "temp_limit_default": C.GPU_OC_TEMP_DEFAULT,
            "temp_limit_min": C.GPU_OC_TEMP_MIN, "temp_limit_max": C.GPU_OC_TEMP_MAX,
            "temp_supported": False,
        }
        temp = ctypes.c_uint(0)
        fn = self._opt("nvmlDeviceGetTemperature",
                       [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])
        if fn is not None and fn(self._handle, NVML_TEMPERATURE_GPU, ctypes.byref(temp)) == 0:
            out["temp_c"] = round(float(temp.value), 1)
        get = self._opt("nvmlDeviceGetTemperatureThreshold",
                        [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)])
        if get is not None:
            vals: Dict[str, int] = {}
            for key, code in (("cur", NVML_TEMP_THRESHOLD_ACOUSTIC_CURR),
                              ("min", NVML_TEMP_THRESHOLD_ACOUSTIC_MIN),
                              ("max", NVML_TEMP_THRESHOLD_ACOUSTIC_MAX)):
                v = ctypes.c_int(0)
                if get(self._handle, code, ctypes.byref(v)) == 0 and v.value > 0:
                    vals[key] = int(v.value)
            out["temp_limit_default"] = int(self._defaults.get("temp_limit", C.GPU_OC_TEMP_DEFAULT))
            if "cur" in vals:
                out["temp_limit"] = vals["cur"]
            if "min" in vals and "max" in vals and vals["max"] >= vals["min"]:
                out["temp_limit_min"] = vals["min"]
                out["temp_limit_max"] = vals["max"]
            out["temp_supported"] = "cur" in vals and "min" in vals and "max" in vals
        return out

    def _read_fan(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "fan_count": 0, "fan_speed": None, "fan_policy": "unknown",
            "fan_supported": False,
        }
        count = ctypes.c_uint(0)
        fn = self._opt("nvmlDeviceGetNumFans", [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)])
        if fn is not None and fn(self._handle, ctypes.byref(count)) == 0:
            out["fan_count"] = int(count.value)
        if not out["fan_count"]:
            return out
        speed = ctypes.c_uint(0)
        fn = self._opt("nvmlDeviceGetFanSpeed_v2",
                       [ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)])
        if fn is not None and fn(self._handle, 0, ctypes.byref(speed)) == 0:
            out["fan_speed"] = int(speed.value)
            out["fan_supported"] = True
        policy = ctypes.c_int(0)
        fn = self._opt("nvmlDeviceGetFanControlPolicy_v2",
                       [ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_int)])
        if fn is not None and fn(self._handle, 0, ctypes.byref(policy)) == 0:
            out["fan_policy"] = "auto" if policy.value == 1 else "manual"
        return out

    def read_state(self) -> Dict[str, Any]:
        self._ensure_open()
        state: Dict[str, Any] = {
            "gpu_name": self.gpu_name,
            "driver": self.driver,
            "voltage_supported": False,
        }
        pstate = ctypes.c_int(0)
        fn = self._opt("nvmlDeviceGetPerformanceState",
                       [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)])
        state["pstate"] = int(pstate.value) if (fn is not None and fn(
            self._handle, ctypes.byref(pstate)) == 0) else None
        state["core_clock"] = self._clock_info(("nvmlDeviceGetClockInfo",), NVML_CLOCK_GRAPHICS)
        state["mem_clock"] = self._clock_info(("nvmlDeviceGetClockInfo",), NVML_CLOCK_MEM)
        state["core_max_clock"] = self._clock_info(("nvmlDeviceGetMaxClockInfo",), NVML_CLOCK_GRAPHICS)
        state["mem_max_clock"] = self._clock_info(("nvmlDeviceGetMaxClockInfo",), NVML_CLOCK_MEM)
        state.update(self._read_clock_offsets())
        state.update(self._read_power())
        state.update(self._read_temperature())
        state.update(self._read_fan())
        util = _NvmlUtilization()
        fn = self._opt("nvmlDeviceGetUtilizationRates",
                       [ctypes.c_void_p, ctypes.POINTER(_NvmlUtilization)])
        if fn is not None and fn(self._handle, ctypes.byref(util)) == 0:
            state["gpu_usage"] = int(util.gpu)
        else:
            state["gpu_usage"] = None
        mem = _NvmlMemory()
        fn = self._opt("nvmlDeviceGetMemoryInfo", [ctypes.c_void_p, ctypes.POINTER(_NvmlMemory)])
        if fn is not None and fn(self._handle, ctypes.byref(mem)) == 0:
            state["mem_used_mb"] = round(mem.used / 1048576.0, 0)
            state["mem_total_mb"] = round(mem.total / 1048576.0, 0)
        else:
            state["mem_used_mb"] = state["mem_total_mb"] = None
        if state["core_clock"] is None or state["mem_clock"] is None:
            raise RuntimeError("NVML 无法读取 GPU 时钟（驱动可能未就绪）")
        return state

    # ---- 写入 ----
    def set_clock_offsets(self, core_mhz: int, mem_mhz: int) -> None:
        self._ensure_open()
        setter = self._opt("nvmlDeviceSetClockOffsets",
                           [ctypes.c_void_p, ctypes.POINTER(_NvmlClockOffset)])
        if setter is not None:
            for label, ctype, value in (("核心", NVML_CLOCK_GRAPHICS, core_mhz),
                                        ("显存", NVML_CLOCK_MEM, mem_mhz)):
                info = _NvmlClockOffset()
                info.version = info.ver
                info.type = ctype
                info.pstate = NVML_PSTATE_0
                info.clockOffsetMHz = int(value)
                self._chk(setter(self._handle, ctypes.byref(info)), f"设置{label}时钟偏移 {int(value):+d} MHz")
            return
        for name, label, value in (("nvmlDeviceSetGpcClkVfOffset", "核心", core_mhz),
                                   ("nvmlDeviceSetMemClkVfOffset", "显存", mem_mhz)):
            fn = self._opt(name, [ctypes.c_void_p, ctypes.c_int])
            if fn is None:
                raise RuntimeError("当前 NVML 驱动不支持设置时钟偏移（需要 R555 及以上驱动）")
            self._chk(fn(self._handle, int(value)), f"设置{label} VF 偏移 {int(value):+d} MHz")

    def set_power_limit_mw(self, milliwatts: int) -> None:
        self._ensure_open()
        fn = self._opt("nvmlDeviceSetPowerManagementLimit", [ctypes.c_void_p, ctypes.c_uint])
        if fn is None:
            raise RuntimeError("当前 NVML 不支持设置功耗上限")
        self._chk(fn(self._handle, ctypes.c_uint(int(milliwatts))), f"设置功耗上限 {milliwatts / 1000.0:.1f} W")

    def set_temp_limit_c(self, temp_c: int) -> None:
        self._ensure_open()
        fn = self._opt("nvmlDeviceSetTemperatureThreshold",
                       [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)])
        if fn is None:
            raise RuntimeError("当前 NVML 不支持设置温度上限")
        value = ctypes.c_int(int(temp_c))
        self._chk(fn(self._handle, NVML_TEMP_THRESHOLD_ACOUSTIC_CURR, ctypes.byref(value)),
                  f"设置温度上限 {temp_c}°C")

    def set_fan_manual(self, speed: int) -> None:
        self._ensure_open()
        fn = self._opt("nvmlDeviceSetFanSpeed_v2",
                       [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint])
        if fn is None:
            raise RuntimeError("当前 NVML 不支持风扇调速（需要 R515 及以上驱动）")
        self._chk(fn(self._handle, 0, ctypes.c_uint(int(speed))), f"设置风扇转速 {speed}%")

    def set_fan_auto(self) -> None:
        self._ensure_open()
        fn = self._opt("nvmlDeviceSetDefaultFanSpeed_v2", [ctypes.c_void_p, ctypes.c_uint])
        if fn is None:
            raise RuntimeError("当前 NVML 不支持恢复默认风扇策略")
        self._chk(fn(self._handle, 0), "恢复默认风扇策略")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._handle = None
        try:
            fn = self._fns.get("nvmlShutdown")
            if fn is None:
                fn = getattr(self._lib, "nvmlShutdown", None)
                if fn is not None:
                    fn.argtypes = []
                    fn.restype = ctypes.c_int
            if fn is not None:
                fn()
        except Exception:  # noqa: BLE001
            pass


class SimulatedNvmlBackend:
    """内存模拟后端：无 NVIDIA 硬件/单元测试时完整演示超频流程（options.simulate）。"""

    def __init__(self):
        self._base = {
            "gpu_name": "Simulated GeForce RTX 4070",
            "driver": "sim-nvml",
            "core_base": 2490, "mem_base": 10501,
            "core_max_clock": 3105, "mem_max_clock": 10501,
            "power_default_w": 200.0, "power_min_w": 100.0, "power_max_w": 230.0,
            "temp_limit_default": 84, "temp_limit_min": 65, "temp_limit_max": 88,
            "fan_count": 1,
        }
        self.core_offset = 0
        self.mem_offset = 0
        self.power_w = 200.0
        self.temp_limit = 84
        self.fan_speed = 30
        self.fan_policy = "auto"
        self.temp_c = 38.0
        self.core_clock_override: Optional[int] = None

    def read_state(self) -> Dict[str, Any]:
        b = self._base
        return {
            "gpu_name": b["gpu_name"],
            "driver": b["driver"],
            "pstate": 0,
            "core_clock": b["core_base"] + self.core_offset,
            "mem_clock": b["mem_base"] + self.mem_offset,
            "core_max_clock": b["core_max_clock"],
            "mem_max_clock": b["mem_max_clock"],
            "core_offset": self.core_offset,
            "mem_offset": self.mem_offset,
            "core_offset_min": C.GPU_OC_CORE_OFFSET_MIN,
            "core_offset_max": C.GPU_OC_CORE_OFFSET_MAX,
            "mem_offset_min": C.GPU_OC_MEM_OFFSET_MIN,
            "mem_offset_max": C.GPU_OC_MEM_OFFSET_MAX,
            "clock_supported": True,
            "power_w": round(self.power_w, 1),
            "power_limit_w": round(self.power_w, 1),
            "power_default_w": b["power_default_w"],
            "power_min_pct": int(math.ceil(b["power_min_w"] * 100.0 / b["power_default_w"])),
            "power_max_pct": int(math.floor(b["power_max_w"] * 100.0 / b["power_default_w"])),
            "power_supported": True,
            "temp_c": self.temp_c,
            "temp_limit": self.temp_limit,
            "temp_limit_default": b["temp_limit_default"],
            "temp_limit_min": b["temp_limit_min"],
            "temp_limit_max": b["temp_limit_max"],
            "temp_supported": True,
            "fan_count": b["fan_count"],
            "fan_speed": self.fan_speed,
            "fan_policy": self.fan_policy,
            "fan_supported": True,
            "voltage_supported": False,
            "gpu_usage": 12,
            "mem_used_mb": 1024.0,
            "mem_total_mb": 12288.0,
        }

    def set_clock_offsets(self, core_mhz: int, mem_mhz: int) -> None:
        self.core_offset = int(core_mhz)
        self.mem_offset = int(mem_mhz)

    def set_power_limit_mw(self, milliwatts: int) -> None:
        lo = self._base["power_min_w"]
        hi = self._base["power_max_w"]
        self.power_w = min(hi, max(lo, milliwatts / 1000.0))

    def set_temp_limit_c(self, temp_c: int) -> None:
        self.temp_limit = max(self._base["temp_limit_min"],
                              min(self._base["temp_limit_max"], int(temp_c)))

    def set_fan_manual(self, speed: int) -> None:
        self.fan_speed = max(0, min(100, int(speed)))
        self.fan_policy = "manual"

    def set_fan_auto(self) -> None:
        self.fan_policy = "auto"
        self.fan_speed = 30

    def close(self) -> None:
        pass


# ------------------------------------------------------------------ 超频控制器
class GpuOcController:
    """在 NVML/模拟后端之上实现 iGC 风格的原子应用、回读校验与默认回滚。"""

    def __init__(self, backend: Any):
        self.backend = backend
        first = backend.read_state()
        self._baseline = {
            "core_offset": int(first.get("core_offset") or 0),
            "mem_offset": int(first.get("mem_offset") or 0),
            "power_w": float(first.get("power_limit_w") or first.get("power_default_w")
                             or C.GPU_OC_POWER_DEFAULT),
            "temp_limit": int(first.get("temp_limit") or C.GPU_OC_TEMP_DEFAULT),
        }
        self._fan_touched = False

    @staticmethod
    def _translate(exc: Exception) -> Exception:
        if isinstance(exc, NvmlError) and exc.code == 4:
            return PermissionError(
                "GPU 超频写入需要管理员权限：请在面板点击「管理员授权（GPU 超频）」并同意 UAC，"
                "或右键以管理员身份运行本程序")
        return exc

    def state(self) -> Dict[str, Any]:
        try:
            return self.backend.read_state()
        except Exception as exc:  # noqa: BLE001
            raise self._translate(exc) from exc

    def apply(self, target: Dict[str, Any]) -> Dict[str, Any]:
        state = self.state()
        voltage = int(target.get("voltage", C.GPU_OC_VOLTAGE_DEFAULT))
        if voltage != C.GPU_OC_VOLTAGE_DEFAULT:
            raise ValueError("当前显卡/驱动未暴露核心电压调节接口（NVML/NVAPI 电压域不可用），电压百分比请保持 100%")
        core_off = int(target["core_offset"])
        mem_off = int(target["mem_offset"])
        cmin, cmax = int(state["core_offset_min"]), int(state["core_offset_max"])
        if not cmin <= core_off <= cmax:
            raise ValueError(f"核心频率偏移超出本卡驱动允许范围 {cmin:+d}..{cmax:+d} MHz: {core_off:+d}")
        mmin, mmax = int(state["mem_offset_min"]), int(state["mem_offset_max"])
        if not mmin <= mem_off <= mmax:
            raise ValueError(f"显存频率偏移超出本卡驱动允许范围 {mmin:+d}..{mmax:+d} MHz: {mem_off:+d}")
        pmin, pmax = int(state["power_min_pct"]), int(state["power_max_pct"])
        pct = int(target["power_limit"])
        if not pmin <= pct <= pmax:
            raise ValueError(f"功耗上限超出本卡允许范围 {pmin}..{pmax}%: {pct}%")
        tmin, tmax = int(state["temp_limit_min"]), int(state["temp_limit_max"])
        tlim = int(target["temp_limit"])
        if not tmin <= tlim <= tmax:
            raise ValueError(f"温度上限超出本卡允许范围 {tmin}..{tmax}°C: {tlim}°C")
        fan_mode = str(target.get("fan_mode", "auto"))
        has_fan = bool(state.get("fan_supported"))
        if fan_mode != "auto" and not has_fan:
            raise ValueError("当前显卡未暴露风扇调速接口，仅支持自动风扇策略")
        default_w = float(state.get("power_default_w") or self._baseline["power_w"])
        min_w = default_w * pmin / 100.0
        max_w = default_w * pmax / 100.0
        want_w = round(min(max_w, max(min_w, default_w * pct / 100.0)), 1)
        fan_target = compute_gpu_fan_speed(target, float(state.get("temp_c") or 40.0))
        power_supported = bool(state.get("power_supported"))
        clock_supported = bool(state.get("clock_supported"))
        temp_supported = bool(state.get("temp_supported"))
        cur_core = int(state.get("core_offset") or 0)
        cur_mem = int(state.get("mem_offset") or 0)
        cur_w = state.get("power_limit_w")
        cur_temp = int(state.get("temp_limit") or C.GPU_OC_TEMP_DEFAULT)
        if pct != C.GPU_OC_POWER_DEFAULT and not power_supported:
            raise ValueError("当前显卡/驱动不支持设置功耗上限，请将功耗保持 100%")
        if (core_off != cur_core or mem_off != cur_mem) and not clock_supported:
            raise ValueError("当前显卡/驱动不支持设置核心/显存频率偏移，请保持 0 MHz")
        if tlim != cur_temp and not temp_supported:
            raise ValueError("当前显卡/驱动不支持设置核心温度上限")
        try:
            # 仅写入与当前状态不同的项目：未改动/驱动不支持的项保持原样，降低写入风险
            if power_supported and (cur_w is None or abs(float(cur_w) - want_w) > 0.05):
                self.backend.set_power_limit_mw(int(round(want_w * 1000)))
            if tlim != cur_temp:
                self.backend.set_temp_limit_c(tlim)
            if core_off != cur_core or mem_off != cur_mem:
                self.backend.set_clock_offsets(core_off, mem_off)
            if has_fan:
                self._fan_touched = True
                if fan_mode == "auto" or fan_target is None:
                    self.backend.set_fan_auto()
                else:
                    self.backend.set_fan_manual(int(fan_target))
            new_state = self.backend.read_state()
            self._verify(new_state, core_off, mem_off, want_w, tlim)
            return new_state
        except Exception as exc:  # noqa: BLE001
            try:
                self._revert_hardware()
            except Exception:  # noqa: BLE001
                pass
            raise self._translate(exc) from exc

    def _verify(self, state: Dict[str, Any], core_off: int, mem_off: int,
                want_w: float, tlim: int) -> None:
        if int(state.get("core_offset", 0)) != core_off or int(state.get("mem_offset", 0)) != mem_off:
            raise RuntimeError(
                f"回读校验失败：核心偏移 {state.get('core_offset')} / 显存偏移 {state.get('mem_offset')} "
                f"与目标 {core_off:+d} / {mem_off:+d} MHz 不一致")
        got_w = state.get("power_limit_w")
        if state.get("power_supported") and got_w is not None and abs(float(got_w) - want_w) > 1.0:
            raise RuntimeError(f"回读校验失败：功耗上限 {got_w}W 与目标 {want_w}W 不一致")
        if state.get("temp_supported") and int(state.get("temp_limit", 0)) != tlim:
            raise RuntimeError(f"回读校验失败：温度上限 {state.get('temp_limit')}°C 与目标 {tlim}°C 不一致")

    def _revert_hardware(self) -> Dict[str, Any]:
        """恢复连接时的基线设置；只回写与基线不同的项（未改动/不支持项跳过，避免无谓写入）。"""
        state = self.state()
        errors = []
        steps = []
        b_core, b_mem = self._baseline["core_offset"], self._baseline["mem_offset"]
        if (int(state.get("core_offset") or 0) != b_core or int(state.get("mem_offset") or 0) != b_mem) \
                and state.get("clock_supported"):
            steps.append(("时钟偏移", lambda: self.backend.set_clock_offsets(b_core, b_mem)))
        cur_w = state.get("power_limit_w")
        if state.get("power_supported") and cur_w is not None \
                and abs(float(cur_w) - self._baseline["power_w"]) > 0.05:
            steps.append(("功耗上限", lambda: self.backend.set_power_limit_mw(
                int(round(self._baseline["power_w"] * 1000)))))
        if state.get("temp_supported") and int(state.get("temp_limit") or 0) != self._baseline["temp_limit"]:
            steps.append(("温度上限", lambda: self.backend.set_temp_limit_c(self._baseline["temp_limit"])))
        if state.get("fan_supported") and self._fan_touched:
            steps.append(("风扇策略", self.backend.set_fan_auto))
        for label, fn in steps:
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{label}: {exc}")
        if errors:
            raise RuntimeError("恢复默认设置失败：" + "；".join(errors))
        self._fan_touched = False
        return self.backend.read_state()

    def revert(self) -> Dict[str, Any]:
        try:
            return self._revert_hardware()
        except Exception as exc:  # noqa: BLE001
            raise self._translate(exc) from exc

    def set_fan_speed(self, speed: int) -> Dict[str, Any]:
        try:
            self._fan_touched = True
            self.backend.set_fan_manual(max(0, min(100, int(speed))))
            return self.backend.read_state()
        except Exception as exc:  # noqa: BLE001
            raise self._translate(exc) from exc

    def set_fan_auto(self) -> Dict[str, Any]:
        """仅恢复风扇为驱动自动策略（供风扇控制器退出时释放接管）。"""
        try:
            self._fan_touched = False
            self.backend.set_fan_auto()
            return self.backend.read_state()
        except Exception as exc:  # noqa: BLE001
            raise self._translate(exc) from exc

    def close(self) -> None:
        try:
            self.backend.close()
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------ 提权助手
def read_helper_state() -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(GPU_HELPER_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("port") and data.get("token"):
            return data
    except (OSError, ValueError):
        pass
    return None


def helper_ping(info: Dict[str, Any], timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall((json.dumps({"op": "ping", "token": info["token"]}) + "\n").encode("utf-8"))
            data = b""
            while b"\n" not in data and len(data) < 4096:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                data += chunk
            return bool(data) and bool(json.loads(data.split(b"\n", 1)[0].decode("utf-8")).get("ok"))
    except Exception:  # noqa: BLE001
        return False


def helper_alive(timeout: float = 0.5) -> Optional[Dict[str, Any]]:
    """返回存活且通过 token 鉴权的提权助手信息；否则 None。"""
    info = read_helper_state()
    if not info:
        return None
    pid = info.get("pid")
    if not (pid and _pid_alive(int(pid))):
        return None
    return info if helper_ping(info, timeout) else None


class GpuHelperClient:
    """提权助手的本地回环 RPC 客户端（短连接、逐条 JSON 行）。"""

    def __init__(self, info: Dict[str, Any]):
        self.port = int(info["port"])
        self.token = str(info["token"])

    def rpc(self, op: str, timeout: float = 12.0, **fields: Any) -> Dict[str, Any]:
        message = {"op": op, "token": self.token, **fields}
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=3.0) as sock:
                sock.settimeout(timeout)
                sock.sendall((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
                data = b""
                while b"\n" not in data and len(data) < 65536:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
        except OSError as exc:
            raise RuntimeError(f"GPU 超频助手通信失败: {exc}") from exc
        if not data:
            raise RuntimeError("GPU 超频助手已断开")
        try:
            resp = json.loads(data.split(b"\n", 1)[0].decode("utf-8"))
        except ValueError as exc:
            raise RuntimeError("GPU 超频助手返回格式错误") from exc
        if not resp.get("ok"):
            text = str(resp.get("error") or "GPU 超频助手执行失败")
            kind = resp.get("kind")
            if kind == "permission":
                raise PermissionError(text)
            if kind == "value":
                raise ValueError(text)
            raise RuntimeError(text)
        return resp


def _new_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def run_elevated_gpu_helper(port: int, token: str) -> None:
    """通过 UAC 启动提权 GPU 超频助手（仅监听 127.0.0.1，token 鉴权）。"""
    if not IS_WIN:
        raise RuntimeError("仅 Windows 支持 GPU 超频助手")
    script = _entry_script()
    exe = _elevated_python()
    params = f'"{script}" gpu-oc-helper --port {int(port)} --token {token}'
    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = exe
    sei.lpParameters = params
    sei.lpDirectory = str(PROJECT_ROOT)
    sei.nShow = 0
    _shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    _shell32.ShellExecuteExW.restype = ctypes.c_int
    ok = _shell32.ShellExecuteExW(ctypes.byref(sei))
    if not ok:
        err = ctypes.get_last_error()
        if err == 1223:  # ERROR_CANCELLED
            raise PermissionError("已取消管理员授权，GPU 超频写入需要管理员权限")
        if err == 5:  # ERROR_ACCESS_DENIED
            raise PermissionError(
                "无法请求管理员权限（WinError 5）：请从资源管理器正常启动面板，"
                "或右键以管理员身份运行 MXDexDeviceController.pyw")
        raise RuntimeError(f"请求管理员权限失败（WinError {err}）")
    if sei.hProcess:
        try:
            _k32.CloseHandle(sei.hProcess)
        except Exception:  # noqa: BLE001
            pass


_HELPER_LOCK = threading.Lock()


def ensure_gpu_helper(allow_launch: bool = True, timeout: float = 20.0) -> Dict[str, Any]:
    """取回可用的提权助手地址；必要时弹出 UAC 启动助手进程。"""
    with _HELPER_LOCK:
        info = helper_alive(0.6)
        if info:
            return info
        if not allow_launch:
            raise PermissionError(
                "GPU 超频写入需要管理员权限：请点击「管理员授权（GPU 超频）」并同意 UAC 授权")
        port = _new_local_port()
        token = secrets.token_hex(16)
        _helper_log(f"launching elevated helper on 127.0.0.1:{port}")
        run_elevated_gpu_helper(port, token)
        deadline = time.time() + max(3.0, float(timeout))
        probe = {"port": port, "token": token}
        while time.time() < deadline:
            if helper_ping(probe, 0.5):
                return probe
            time.sleep(0.15)
        raise RuntimeError("GPU 超频助手启动超时（请确认 UAC 已同意，或检查安全软件拦截）")


def run_gpu_helper(port: int, token: str,
                   backend_factory: Optional[Callable[[], Any]] = None) -> int:
    """提权助手进程入口：监听回环端口，代非提权面板执行 NVML 写入与回滚。"""
    if not IS_WIN:
        return 1
    GPU_HELPER_FILE.parent.mkdir(parents=True, exist_ok=True)
    state = {"pid": os.getpid(), "port": int(port), "token": token, "created": time.time()}
    try:
        GPU_HELPER_FILE.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass
    _helper_log(f"helper starting pid={os.getpid()} elevated={is_elevated()} port={port}")
    controller: Optional[GpuOcController] = None
    init_error = ""
    try:
        controller = GpuOcController((backend_factory or NvmlBackend)())
    except Exception as exc:  # noqa: BLE001
        init_error = str(exc)
        _helper_log(f"backend init failed: {exc}")
    stop_event = threading.Event()

    def handle(conn: socket.socket) -> None:
        try:
            conn.settimeout(15.0)
            rf = conn.makefile("rb")
            line = rf.readline(65536)
            if not line:
                return
            try:
                req = json.loads(line.decode("utf-8"))
            except ValueError:
                conn.sendall(b'{"ok":false,"error":"bad json","kind":"value"}\n')
                return
            if not isinstance(req, dict) or not secrets.compare_digest(
                    str(req.get("token", "")), token):
                conn.sendall(b'{"ok":false,"error":"unauthorized","kind":"permission"}\n')
                return
            op = req.get("op")
            try:
                if op == "ping":
                    resp: Dict[str, Any] = {"ok": True}
                elif op == "shutdown":
                    resp = {"ok": True}
                    stop_event.set()
                elif controller is None:
                    raise RuntimeError(f"NVML 后端不可用: {init_error}")
                elif op == "probe":
                    resp = {"ok": True, "state": controller.state()}
                elif op == "apply":
                    resp = {"ok": True, "state": controller.apply(req.get("target") or {})}
                elif op == "revert":
                    resp = {"ok": True, "state": controller.revert()}
                elif op == "fan_speed":
                    resp = {"ok": True, "state": controller.set_fan_speed(int(req.get("speed", 0)))}
                elif op == "fan_auto":
                    resp = {"ok": True, "state": controller.set_fan_auto()}
                else:
                    raise ValueError(f"unknown op {op}")
            except Exception as exc:  # noqa: BLE001
                kind = ("permission" if isinstance(exc, PermissionError)
                        else ("value" if isinstance(exc, ValueError) else "runtime"))
                resp = {"ok": False, "error": str(exc), "kind": kind}
                _helper_log(f"op {op} failed: {exc}")
            try:
                conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            except OSError:
                pass
        except Exception as exc:  # noqa: BLE001
            _helper_log(f"client error: {exc}")
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", int(port)))
        srv.listen(8)
        srv.settimeout(1.0)
        while not stop_event.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=handle, args=(conn,),
                             name="gpu-oc-helper-client", daemon=True).start()
    finally:
        try:
            srv.close()
        except Exception:  # noqa: BLE001
            pass
        if controller is not None:
            controller.close()
        try:
            cur = read_helper_state()
            if cur and int(cur.get("pid", 0)) == os.getpid():
                GPU_HELPER_FILE.unlink()
        except (OSError, ValueError, TypeError):
            pass
        _helper_log("helper stopped")
    return 0


def gpu_helper_status() -> Dict[str, Any]:
    """供面板展示的权限/助手状态。"""
    info = helper_alive(0.4)
    return {
        "elevated": is_elevated(),
        "helper_available": bool(info),
        "needs_admin": not (is_elevated() or info),
        "helper_file": str(GPU_HELPER_FILE),
        "helper_port": int(info["port"]) if info else None,
    }
