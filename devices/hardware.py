"""Windows 即插即用设备在线检测（SetupAPI，纯标准库）。

用于刷新时判断水冷显示屏等 USB 设备是否仍物理连接，避免桥接设备一直显示在线。
"""
from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys
import threading
import time
from ctypes import wintypes as W
from pathlib import Path
from typing import Optional

IS_WIN = sys.platform == "win32"
_GPU_TEMP_CACHE = {"at": 0.0, "value": None, "stats": {}}
_GPU_LOCK = threading.Lock()
_LIVE_LOCK = threading.Lock()
_LIVE_CACHE = {"at": 0.0, "value": {}}
_CPU_TIMES = {"idle": 0, "kernel": 0, "user": 0, "usage": 0.0, "at": 0.0}
_CPU_CLOCK_LOCK = threading.Lock()
_CPU_CLOCK_CACHE = {"at": 0.0, "mhz": None}
_CPU_BASE_MHZ = {"value": 0}
_PDH = {"dll": None, "query": None, "counter": None, "failed": False, "collected_at": 0.0}
_MEM_TEMP_LOCK = threading.Lock()
_MEM_TEMP_CACHE = {"at": 0.0, "value": None, "modules": []}
_NET_LOCK = threading.Lock()
_NET_CACHE = {"at": 0.0, "sampled_at": 0.0, "state": {}, "down": 0.0, "up": 0.0}
_PDH_DISK = {"dll": None, "query": None, "counters": {}, "failed": False, "collected_at": 0.0}
_DISK_PERF_LOCK = threading.Lock()
_DISK_PERF_CACHE = {"at": 0.0, "data": {}}
_DISK_TEMP_LOCK = threading.Lock()
_DISK_TEMP_CACHE = {"at": 0.0, "value": None, "temps": []}


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", W.DWORD), ("dwHighDateTime", W.DWORD)]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", W.DWORD), ("dwMemoryLoad", W.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _filetime_to_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def read_cpu_usage(max_age: float = 0.8) -> float:
    """读取系统 CPU 占用率（GetSystemTimes 两次采样差值）。"""
    now = time.time()
    if now - _CPU_TIMES["at"] < max_age:
        return float(_CPU_TIMES["usage"])
    usage = float(_CPU_TIMES["usage"])
    if IS_WIN:
        try:
            idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
            kernel32 = ctypes.windll.kernel32
            if kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel),
                                       ctypes.byref(user)):
                i, k, u = _filetime_to_int(idle), _filetime_to_int(kernel), _filetime_to_int(user)
                prev = _CPU_TIMES
                if prev["at"] > 0:
                    di, dk, du = i - prev["idle"], k - prev["kernel"], u - prev["user"]
                    total = dk + du
                    if total > 0:
                        usage = max(0.0, min(100.0, (1.0 - di / total) * 100.0))
                _CPU_TIMES.update({"idle": i, "kernel": k, "user": u,
                                   "usage": usage, "at": now})
        except Exception:  # noqa: BLE001
            pass
    return round(usage, 1)


def read_memory() -> dict:
    """读取物理内存占用（GlobalMemoryStatusEx）。"""
    if not IS_WIN:
        return {}
    try:
        status = _MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            gb = 1024.0 ** 3
            return {
                "mem_percent": round(float(status.dwMemoryLoad), 1),
                "mem_used_gb": round((status.ullTotalPhys - status.ullAvailPhys) / gb, 1),
                "mem_total_gb": round(status.ullTotalPhys / gb, 1),
            }
    except Exception:  # noqa: BLE001
        pass
    return {}


class _PDH_FMT_COUNTERVALUE(ctypes.Structure):
    _fields_ = [("CStatus", W.DWORD), ("doubleValue", ctypes.c_double)]


class _PROCESSOR_POWER_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("Number", W.ULONG), ("MaxMhz", W.ULONG), ("CurrentMhz", W.ULONG),
        ("MhzLimit", W.ULONG), ("MaxIdleState", W.ULONG), ("CurrentIdleState", W.ULONG),
    ]


def _read_power_info() -> tuple[int, int]:
    """返回 (当前最大核心频率 MHz, 标称最大频率 MHz)，失败返回 (0, 0)。"""
    if not IS_WIN:
        return 0, 0
    try:
        powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
        fn = powrprof.CallNtPowerInformation
        fn.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong,
                       ctypes.c_void_p, ctypes.c_ulong]
        fn.restype = ctypes.c_ulong
        count = max(1, int(os.cpu_count() or 1))
        arr = (_PROCESSOR_POWER_INFORMATION * count)()
        status = fn(11, None, 0, arr, ctypes.sizeof(arr))  # ProcessorInformation
        if status != 0:
            return 0, 0
        max_mhz = max(int(p.MaxMhz) for p in arr)
        cur_mhz = max(int(p.CurrentMhz) for p in arr)
        return cur_mhz, max_mhz
    except Exception:  # noqa: BLE001
        return 0, 0


def _init_pdh() -> bool:
    """初始化 PDH 的 % Processor Performance 计数器（仅 Windows）。"""
    if not IS_WIN:
        return False
    if _PDH["query"] is not None:
        return True
    if _PDH["failed"]:
        return False
    try:
        pdh = ctypes.WinDLL("pdh", use_last_error=True)
        pdh.PdhOpenQueryW.argtypes = [W.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        pdh.PdhOpenQueryW.restype = ctypes.c_uint32
        pdh.PdhAddEnglishCounterW.argtypes = [
            ctypes.c_void_p, W.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ]
        pdh.PdhAddEnglishCounterW.restype = ctypes.c_uint32
        pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        pdh.PdhCollectQueryData.restype = ctypes.c_uint32
        pdh.PdhGetFormattedCounterValue.argtypes = [
            ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD),
            ctypes.POINTER(_PDH_FMT_COUNTERVALUE),
        ]
        pdh.PdhGetFormattedCounterValue.restype = ctypes.c_uint32
        pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        pdh.PdhCloseQuery.restype = ctypes.c_uint32
        query = ctypes.c_void_p()
        if pdh.PdhOpenQueryW(None, None, ctypes.byref(query)) != 0 or not query.value:
            raise OSError("PdhOpenQueryW failed")
        counter = ctypes.c_void_p()
        path = r"\Processor Information(_Total)\% Processor Performance"
        status = pdh.PdhAddEnglishCounterW(query, path, None, ctypes.byref(counter))
        if status != 0 or not counter.value:
            pdh.PdhCloseQuery(query)
            raise OSError(f"PdhAddEnglishCounterW failed: {status}")
        pdh.PdhCollectQueryData(query)
        _PDH.update({"dll": pdh, "query": query, "counter": counter,
                     "collected_at": time.monotonic()})
        return True
    except Exception:  # noqa: BLE001
        _PDH["failed"] = True
        return False


def read_cpu_clock(max_age: float = 0.5) -> "int | None":
    """读取 CPU 当前频率（MHz）：PDH 性能百分比 × 标称频率，退化到电源信息当前频率。"""
    if not IS_WIN:
        return None
    now = time.monotonic()
    with _CPU_CLOCK_LOCK:
        cached = _CPU_CLOCK_CACHE
        if cached["mhz"] is not None and now - cached["at"] < max_age:
            return int(cached["mhz"])
        cur_mhz, max_mhz = _read_power_info()
        mhz = None
        if _init_pdh():
            try:
                pdh = _PDH["dll"]
                query, counter = _PDH["query"], _PDH["counter"]
                if (now - float(_PDH.get("collected_at") or 0.0) >= 0.25
                        and pdh.PdhCollectQueryData(query) == 0):
                    _PDH["collected_at"] = now
                    value = _PDH_FMT_COUNTERVALUE()
                    status = pdh.PdhGetFormattedCounterValue(
                        counter, 0x00000200, None, ctypes.byref(value))  # PDH_FMT_DOUBLE
                    if status == 0 and value.CStatus == 0 and 0.0 < value.doubleValue <= 500.0:
                        base = max_mhz or cur_mhz or _CPU_BASE_MHZ["value"]
                        if base <= 0:
                            try:
                                import winreg
                                with winreg.OpenKey(
                                    winreg.HKEY_LOCAL_MACHINE,
                                    r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
                                ) as key:
                                    base = int(winreg.QueryValueEx(key, "~MHz")[0])
                            except Exception:  # noqa: BLE001
                                base = 0
                            _CPU_BASE_MHZ["value"] = base
                        if base > 0:
                            mhz = int(round(base * value.doubleValue / 100.0))
            except Exception:  # noqa: BLE001
                mhz = None
        if mhz is None and cur_mhz > 0:
            mhz = int(cur_mhz)
        if mhz is not None and not (100 <= mhz <= 12000):
            mhz = None
        if mhz is not None:
            cached.update({"at": now, "mhz": mhz})
            return mhz
        cached["at"] = now
        return None


def read_memory_temperature(max_age: float = 5.0, retry_age: float = 15.0) -> "float | None":
    """读取 DDR5 内存 SPD5118 温度（SMBus 只读，多根取平均，带缓存）。"""
    if not IS_WIN:
        return None
    now = time.monotonic()
    with _MEM_TEMP_LOCK:
        cached = _MEM_TEMP_CACHE
        limit = max_age if cached["value"] is not None else retry_age
        if now - cached["at"] < limit:
            return cached["value"]
        modules = []
        try:
            from .adapters import ene_dram
            modules = ene_dram.read_spd5118_temperatures()
        except Exception:  # noqa: BLE001 - 无 SMBus/inpoutx64 时静默跳过
            modules = []
        temps = [float(item["temp"]) for item in modules if item.get("temp") is not None]
        value = round(sum(temps) / len(temps), 1) if temps else None
        cached.update({"at": now, "value": value, "modules": modules})
        return value


def _init_pdh_disk() -> bool:
    """初始化 PDH 硬盘读写速度与占用率计数器（仅 Windows）。"""
    if not IS_WIN:
        return False
    if _PDH_DISK["query"] is not None:
        return True
    if _PDH_DISK["failed"]:
        return False
    try:
        pdh = ctypes.WinDLL("pdh", use_last_error=True)
        pdh.PdhOpenQueryW.argtypes = [W.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        pdh.PdhOpenQueryW.restype = ctypes.c_uint32
        pdh.PdhAddEnglishCounterW.argtypes = [
            ctypes.c_void_p, W.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ]
        pdh.PdhAddEnglishCounterW.restype = ctypes.c_uint32
        pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        pdh.PdhCollectQueryData.restype = ctypes.c_uint32
        pdh.PdhGetFormattedCounterValue.argtypes = [
            ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD),
            ctypes.POINTER(_PDH_FMT_COUNTERVALUE),
        ]
        pdh.PdhGetFormattedCounterValue.restype = ctypes.c_uint32
        pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        pdh.PdhCloseQuery.restype = ctypes.c_uint32
        query = ctypes.c_void_p()
        if pdh.PdhOpenQueryW(None, None, ctypes.byref(query)) != 0 or not query.value:
            raise OSError("PdhOpenQueryW failed")
        paths = {
            "disk_read_bps": r"\PhysicalDisk(_Total)\Disk Read Bytes/sec",
            "disk_write_bps": r"\PhysicalDisk(_Total)\Disk Write Bytes/sec",
            "disk_idle": r"\PhysicalDisk(_Total)\% Idle Time",
        }
        counters: dict = {}
        for key, path in paths.items():
            counter = ctypes.c_void_p()
            status = pdh.PdhAddEnglishCounterW(query, path, None, ctypes.byref(counter))
            if status != 0 or not counter.value:
                pdh.PdhCloseQuery(query)
                raise OSError(f"PdhAddEnglishCounterW failed: {path} ({status})")
            counters[key] = counter
        pdh.PdhCollectQueryData(query)
        _PDH_DISK.update({"dll": pdh, "query": query, "counters": counters,
                          "collected_at": time.monotonic()})
        return True
    except Exception:  # noqa: BLE001
        _PDH_DISK["failed"] = True
        return False


def read_disk_perf(max_age: float = 0.8) -> dict:
    """读取硬盘实时读取/写入速度（Bytes/s）与占用率（%）；失败返回 0。"""
    zeros = {"disk_read_bps": 0.0, "disk_write_bps": 0.0, "disk_usage": 0.0}
    if not IS_WIN:
        return zeros
    now = time.monotonic()
    with _DISK_PERF_LOCK:
        cached = _DISK_PERF_CACHE
        if cached["data"] and now - cached["at"] < max_age:
            return dict(cached["data"])
        if _init_pdh_disk() and now - float(_PDH_DISK.get("collected_at") or 0.0) < 0.25:
            return dict(cached["data"] or zeros)  # 采样间隔过短，等待下一次收集，避免瞬时假值
        data = dict(zeros)
        if _init_pdh_disk():
            try:
                pdh = _PDH_DISK["dll"]
                query = _PDH_DISK["query"]
                if pdh.PdhCollectQueryData(query) == 0:
                    _PDH_DISK["collected_at"] = now
                    raw: dict = {}
                    for key, counter in _PDH_DISK["counters"].items():
                        value = _PDH_FMT_COUNTERVALUE()
                        status = pdh.PdhGetFormattedCounterValue(
                            counter, 0x00000200, None, ctypes.byref(value))
                        if status == 0 and value.CStatus == 0:
                            raw[key] = float(value.doubleValue)
                    if "disk_read_bps" in raw:
                        data["disk_read_bps"] = max(0.0, raw["disk_read_bps"])
                    if "disk_write_bps" in raw:
                        data["disk_write_bps"] = max(0.0, raw["disk_write_bps"])
                    if "disk_idle" in raw:
                        data["disk_usage"] = round(max(0.0, min(100.0, 100.0 - raw["disk_idle"])), 1)
            except Exception:  # noqa: BLE001
                data = dict(zeros)
        cached.update({"at": now, "data": dict(data)})
        return data


if IS_WIN:
    class _MIB_IFROW(ctypes.Structure):
        _fields_ = [
            ("wszName", W.WCHAR * 256), ("dwIndex", W.DWORD), ("dwType", W.DWORD),
            ("dwMtu", W.DWORD), ("dwSpeed", W.DWORD), ("dwPhysAddrLen", W.DWORD),
            ("bPhysAddr", ctypes.c_ubyte * 8), ("dwAdminStatus", W.DWORD),
            ("dwOperStatus", W.DWORD), ("dwLastChange", W.DWORD),
            ("dwInOctets", W.DWORD), ("dwInUcastPkts", W.DWORD),
            ("dwInNUcastPkts", W.DWORD), ("dwInDiscards", W.DWORD),
            ("dwInErrors", W.DWORD), ("dwInUnknownProtos", W.DWORD),
            ("dwOutOctets", W.DWORD), ("dwOutUcastPkts", W.DWORD),
            ("dwOutNUcastPkts", W.DWORD), ("dwOutDiscards", W.DWORD),
            ("dwOutErrors", W.DWORD), ("dwOutQLen", W.DWORD),
            ("dwDescrLen", W.DWORD), ("bDescr", ctypes.c_ubyte * 256),
        ]

    _iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    _iphlpapi.GetIfTable.argtypes = [ctypes.c_void_p, ctypes.POINTER(W.DWORD), W.BOOL]
    _iphlpapi.GetIfTable.restype = W.DWORD

_NET_SKIP_KEYWORDS = (
    "filter", "qos", "wfp", "lightweight", "native wifi", "virtual wifi",
    "huorong", "leigod", "ndis", "tap-", "wintun", "vpn", "virtual",
    "loopback", "bluetooth", "wan miniport", "teredo", "ip-https", "pseudo",
)


def _network_interfaces() -> dict:
    """返回活动物理网卡的 32 位收发字节计数 {dwIndex: (in, out)}。"""
    if not IS_WIN:
        return {}
    try:
        size = W.DWORD(0)
        if _iphlpapi.GetIfTable(None, ctypes.byref(size), True) != 122 or size.value <= 4:
            return {}
        buf = ctypes.create_string_buffer(size.value + 4096)
        size = W.DWORD(len(buf))
        if _iphlpapi.GetIfTable(buf, ctypes.byref(size), True) != 0:
            return {}
        num = W.DWORD.from_buffer(buf, 0).value
        row_size = ctypes.sizeof(_MIB_IFROW)
        result: dict = {}
        for i in range(min(int(num), 512)):
            offset = 4 + i * row_size
            if offset + row_size > len(buf):
                break
            row = _MIB_IFROW.from_buffer(buf, offset)
            if row.dwType not in (6, 71):  # Ethernet / IEEE 802.11
                continue
            if not row.dwSpeed or not row.dwOperStatus:
                continue
            raw_name = bytes(row.bDescr[:max(0, min(int(row.dwDescrLen), 256))]).split(b"\x00", 1)[0]
            descr = raw_name.decode("mbcs", "replace") if raw_name else " ".join(row.wszName)
            lower = descr.lower()
            if any(keyword in lower for keyword in _NET_SKIP_KEYWORDS):
                continue
            result[int(row.dwIndex)] = (int(row.dwInOctets), int(row.dwOutOctets))
        return result
    except Exception:  # noqa: BLE001
        return {}


def read_network_speed(max_age: float = 0.8) -> dict:
    """读取所有活动物理网卡的实时上传/下载速度（Bytes/s，带缓存）。"""
    zeros = {"net_down_bps": 0.0, "net_up_bps": 0.0}
    if not IS_WIN:
        return zeros
    now = time.monotonic()
    with _NET_LOCK:
        cached = _NET_CACHE
        if cached["at"] and now - cached["at"] < max_age:
            return {"net_down_bps": round(cached["down"], 1),
                    "net_up_bps": round(cached["up"], 1)}
        current = _network_interfaces()
        previous = cached["state"]
        dt = now - cached["sampled_at"] if cached["sampled_at"] else 0.0
        down = cached["down"]
        up = cached["up"]
        if dt > 0.05 and previous:
            total_in = 0
            total_out = 0
            for index, (in_octets, out_octets) in current.items():
                if index not in previous:
                    continue
                prev_in, prev_out = previous[index]
                total_in += (in_octets - prev_in) & 0xFFFFFFFF
                total_out += (out_octets - prev_out) & 0xFFFFFFFF
            down = total_in / dt
            up = total_out / dt
        elif not previous:
            down = up = 0.0
        cached.update({"at": now, "sampled_at": now, "state": current,
                       "down": down, "up": up})
        return {"net_down_bps": round(down, 1), "net_up_bps": round(up, 1)}


def read_disk_temperature(max_age: float = 5.0, retry_age: float = 15.0) -> "float | None":
    """读取 NVMe/SATA 硬盘温度（IOCTL_STORAGE_QUERY_PROPERTY 温度属性，多盘取最高）。"""
    if not IS_WIN:
        return None
    now = time.monotonic()
    with _DISK_TEMP_LOCK:
        cached = _DISK_TEMP_CACHE
        limit = max_age if cached["value"] is not None else retry_age
        if now - cached["at"] < limit:
            return cached["value"]
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateFileW.argtypes = [
                W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, ctypes.c_void_p,
            ]
            k32.CreateFileW.restype = W.HANDLE
            k32.DeviceIoControl.argtypes = [
                W.HANDLE, W.DWORD, ctypes.c_void_p, W.DWORD, ctypes.c_void_p,
                W.DWORD, ctypes.POINTER(W.DWORD), ctypes.c_void_p,
            ]
            k32.DeviceIoControl.restype = W.BOOL
            k32.CloseHandle.argtypes = [W.HANDLE]
            k32.CloseHandle.restype = W.BOOL
        except Exception:  # noqa: BLE001
            cached.update({"at": now, "value": None, "temps": []})
            return None
        invalid = ctypes.c_void_p(-1).value
        query = struct.pack("<II", 52, 0) + b"\x00" * 4  # StorageDeviceTemperatureProperty
        temps: list = []
        misses = 0
        for drive in range(0, 16):
            handle = k32.CreateFileW(
                fr"\\.\PhysicalDrive{drive}", 0, 3, None, 3, 0, None)
            if not handle or handle == invalid:
                misses += 1
                if temps and misses >= 2:
                    break
                continue
            misses = 0
            try:
                out = ctypes.create_string_buffer(512)
                returned = W.DWORD(0)
                ok = k32.DeviceIoControl(
                    handle, 0x2D1400, query, len(query), out, len(out),
                    ctypes.byref(returned), None)
                raw = out.raw[:int(returned.value)]
                if ok and len(raw) >= 24:
                    _ver, _size, _crit, _warn, count, _r0, _r1, _r2 = struct.unpack_from("<IIhhHHII", raw, 0)
                    drive_temp = None
                    for i in range(min(int(count), 16)):
                        offset = 24 + i * 16
                        if offset + 8 > len(raw):
                            break
                        _idx, temp, _over, _under = struct.unpack_from("<Hhhh", raw, offset)
                        if -40 <= temp <= 150:
                            if drive_temp is None or i == 0:
                                drive_temp = temp
                            if i == 0:
                                break
                    if drive_temp is not None:
                        temps.append(float(drive_temp))
            finally:
                k32.CloseHandle(handle)
        value = max(temps) if temps else None
        cached.update({"at": now, "value": value, "temps": temps})
        return value


def read_memory_modules(max_age: float = 5.0, retry_age: float = 15.0) -> list:
    """返回每根 DDR5 内存的 SPD5118 温度列表 [{id,index,address,temp}, ...]。"""
    read_memory_temperature(max_age=max_age, retry_age=retry_age)
    with _MEM_TEMP_LOCK:
        raw = list(_MEM_TEMP_CACHE.get("modules") or [])
    out = []
    for i, item in enumerate(raw):
        try:
            temp = float(item.get("temp")) if item.get("temp") is not None else None
        except (TypeError, ValueError):
            temp = None
        addr = item.get("address")
        out.append({
            "id": f"mem:{i}",
            "index": i + 1,
            "address": (f"0x{int(addr):02X}" if addr is not None else ""),
            "temp": temp,
        })
    return out


def _nvidia_smi_exe() -> str:
    try:
        from . import preferences
        configured = preferences.dependency_path("nvidia_smi")
    except Exception:  # noqa: BLE001
        configured = ""
    if configured and Path(configured).is_file():
        return configured
    return "nvidia-smi"


def read_gpu_stats(max_age: float = 1.0) -> dict:
    """通过 nvidia-smi 一次读取 GPU 温度/占用率/显存/风扇/频率（带短缓存）。"""
    now = time.time()
    with _GPU_LOCK:
        if now - _GPU_TEMP_CACHE["at"] < max_age and _GPU_TEMP_CACHE["stats"] is not None:
            return dict(_GPU_TEMP_CACHE["stats"])
    stats: dict = {}
    queries = (
        "name,temperature.gpu,utilization.gpu,memory.used,memory.total,fan.speed,"
        "clocks.current.graphics,clocks.current.memory",
        "name,temperature.gpu,utilization.gpu,memory.used,memory.total,fan.speed",
    )
    smi = _nvidia_smi_exe()
    out = None
    for fields in queries:
        try:
            out = subprocess.run(
                [smi, f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if out.returncode == 0:
                break
        except (OSError, ValueError, subprocess.SubprocessError):
            out = None
    if out is not None and out.returncode == 0:
        lines = [line.strip() for line in out.stdout.splitlines() if line.strip()]
        gpu_devices = []
        for gpu_idx, line in enumerate(lines):
            parts = [p.strip() for p in line.split(",")]

            def _num(offset: int):
                if offset >= len(parts) or parts[offset].upper() in ("N/A", "[N/A]", ""):
                    return None
                try:
                    return float(parts[offset])
                except ValueError:
                    return None

            name = parts[0] if parts and parts[0].upper() not in ("N/A", "[N/A]") else ""
            temp, util, used, total, fan = (_num(1), _num(2), _num(3), _num(4), _num(5))
            clock, mem_clock = _num(6), _num(7)
            dev: dict = {"id": f"gpu:{gpu_idx}", "index": gpu_idx,
                         "name": name or f"GPU {gpu_idx + 1}"}
            if temp is not None:
                dev["temp"] = temp
            if util is not None:
                dev["usage"] = util
                dev["percent"] = util
            if used is not None:
                dev["mem_used"] = used
            if total is not None:
                dev["mem_total"] = total
            if used is not None and total:
                dev["mem_percent"] = round(used * 100.0 / max(1.0, total), 1)
            if fan is not None:
                dev["fan"] = fan
            if clock is not None:
                dev["clock"] = int(round(clock))
            if mem_clock is not None:
                dev["mem_clock"] = int(round(mem_clock))
            gpu_devices.append(dev)
        if gpu_devices:
            stats["gpu_devices"] = gpu_devices
            first = gpu_devices[0]
            if "temp" in first:
                stats["gpu_temp"] = first["temp"]
            if "usage" in first:
                stats["gpu_usage"] = first["usage"]
                stats["gpu_percent"] = first["usage"]
            if "mem_used" in first:
                stats["gpu_mem_used"] = first["mem_used"]
            if "mem_total" in first:
                stats["gpu_mem_total"] = first["mem_total"]
            if "fan" in first:
                stats["gpu_fan"] = first["fan"]
            if "clock" in first:
                stats["gpu_clock"] = first["clock"]
            if "mem_clock" in first:
                stats["gpu_mem_clock"] = first["mem_clock"]
    with _GPU_LOCK:
        _GPU_TEMP_CACHE["at"] = now
        _GPU_TEMP_CACHE["stats"] = dict(stats)
        _GPU_TEMP_CACHE["value"] = stats.get("gpu_temp")
    return stats


def read_gpu_temp(max_age: float = 2.0) -> "float | None":
    """通过 nvidia-smi 读取独显温度（带短缓存）；不可用时返回 None，不抛异常。"""
    stats = read_gpu_stats(max_age=max(0.5, min(max_age, 1.0)))
    return stats.get("gpu_temp")


def live_stats(max_age: float = 1.0) -> dict:
    """汇总实时系统遥测：CPU 占用/频率、内存/温度、GPU 温度/占用率/显存/频率（短缓存）。"""
    with _LIVE_LOCK:
        now = time.time()
        if now - _LIVE_CACHE["at"] < max_age and _LIVE_CACHE["value"]:
            return dict(_LIVE_CACHE["value"])
        data: dict = {}
        cpu = read_cpu_usage()
        data["cpu_usage"] = cpu
        data["cpu_percent"] = cpu
        cpu_mhz = read_cpu_clock()
        if cpu_mhz:
            data["cpu_clock_mhz"] = int(cpu_mhz)
            data["cpu_clock_ghz"] = round(cpu_mhz / 1000.0, 2)
        data.update(read_memory())
        mem_temp = read_memory_temperature()
        if mem_temp is not None:
            data["mem_temp"] = round(float(mem_temp), 1)
        mem_modules = read_memory_modules()
        if mem_modules:
            data["mem_modules"] = mem_modules
        data.update(read_gpu_stats())
        data.update(read_network_speed())
        data.update(read_disk_perf())
        disk_temp = read_disk_temperature()
        if disk_temp is not None:
            data["disk_temp"] = round(float(disk_temp), 1)
        _LIVE_CACHE["at"] = time.time()
        _LIVE_CACHE["value"] = dict(data)
        return data


def taskbar_stats(telemetry: Optional[dict] = None, max_age: float = 1.0) -> dict:
    """任务栏监控用遥测：实时硬件统计 + 管理器遥测（如 CPU 温度）兜底。"""
    data = dict(live_stats(max_age=max_age))
    if telemetry:
        for key in ("cpu_temp", "gpu_temp", "cpu_usage", "gpu_usage"):
            if data.get(key) is None and telemetry.get(key) is not None:
                data[key] = telemetry[key]
    return data

if IS_WIN:

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", W.DWORD), ("Data2", W.WORD),
                    ("Data3", W.WORD), ("Data4", ctypes.c_ubyte * 8)]

    class SP_DEVINFO_DATA(ctypes.Structure):
        _fields_ = [("cbSize", W.DWORD), ("ClassGuid", GUID),
                    ("DevInst", W.DWORD), ("Reserved", ctypes.c_void_p)]

    _setup = ctypes.WinDLL("setupapi", use_last_error=True)
    _setup.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), W.LPCWSTR, W.HWND, W.DWORD]
    _setup.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    _setup.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, W.DWORD,
                                             ctypes.POINTER(SP_DEVINFO_DATA)]
    _setup.SetupDiEnumDeviceInfo.restype = W.BOOL
    _setup.SetupDiGetDeviceInstanceIdW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), W.LPWSTR, W.DWORD,
        ctypes.POINTER(W.DWORD),
    ]
    _setup.SetupDiGetDeviceInstanceIdW.restype = W.BOOL
    _setup.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    _setup.SetupDiDestroyDeviceInfoList.restype = W.BOOL

    # GUID_DEVINTERFACE_USB_DEVICE
    USB_DEVICE_GUID = GUID(0xA5DCBF10, 0x6530, 0x11D2,
                           (ctypes.c_ubyte * 8)(0x90, 0x1F, 0x00, 0xC0, 0x4F, 0xB9, 0x51, 0xED))


def present_usb_devices() -> list[str]:
    """返回当前物理在线的 USB 设备实例 ID 列表。"""
    if not IS_WIN:
        return []
    DIGCF_PRESENT, DIGCF_DEVICEINTERFACE = 0x00000002, 0x00000010
    handle = _setup.SetupDiGetClassDevsW(
        ctypes.byref(USB_DEVICE_GUID), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if not handle or handle == -1:
        return []
    result: list[str] = []
    try:
        for index in range(512):
            info = SP_DEVINFO_DATA()
            info.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
            if not _setup.SetupDiEnumDeviceInfo(handle, index, ctypes.byref(info)):
                break
            buf = ctypes.create_unicode_buffer(512)
            if _setup.SetupDiGetDeviceInstanceIdW(handle, ctypes.byref(info), buf, 512, None):
                result.append(buf.value)
    finally:
        _setup.SetupDiDestroyDeviceInfoList(handle)
    return result


def present_lcd_devices() -> list[str]:
    """返回当前在线、可能是水冷 LCD 屏的 USB 设备（按实例 ID）。"""
    keywords = ("USBDISPLAY", "VID_87AD&PID_70DB", "USBLCD")
    return [d for d in present_device_ids()
            if any(k in d.upper() for k in keywords)]


def present_device_ids() -> list[str]:
    """返回当前物理在线的所有 PnP 设备实例 ID（覆盖 USB、USBSTOR、HID 等类别）。"""
    if not IS_WIN:
        return []
    DIGCF_PRESENT, DIGCF_ALLCLASSES = 0x00000002, 0x00000004
    handle = _setup.SetupDiGetClassDevsW(
        None, None, None, DIGCF_PRESENT | DIGCF_ALLCLASSES
    )
    if not handle or handle == -1:
        return []
    result: list[str] = []
    try:
        for index in range(2048):
            info = SP_DEVINFO_DATA()
            info.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
            if not _setup.SetupDiEnumDeviceInfo(handle, index, ctypes.byref(info)):
                break
            buf = ctypes.create_unicode_buffer(512)
            if _setup.SetupDiGetDeviceInstanceIdW(handle, ctypes.byref(info), buf, 512, None):
                result.append(buf.value)
    finally:
        _setup.SetupDiDestroyDeviceInfoList(handle)
    return result
