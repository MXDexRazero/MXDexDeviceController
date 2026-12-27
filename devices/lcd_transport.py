"""水冷显示屏真实硬件传输层（纯 Python 标准库 + Windows API）。

支持两类利民水冷屏：
- Bulk WinUSB 设备（VID_87AD&PID_70DB，如利民 Dynamic Vision 360 ARGB 5.5 寸 960×540 屏）：
  64 字节握手 + 1024 字节响应（PM/SUB），64 字节帧头 + RGB565/JPEG 载荷，16 KiB 分块写入。
- SCSI 透传设备（VID_0402&PID_3922，利民寒冰堡垒 Frozen Warframe 2.4 寸 320×240 屏，USBLCD）：
  通过 ``\\\\.\\PhysicalDriveN`` + IOCTL_SCSI_PASS_THROUGH_DIRECT 发送
  0xF5 轮询 / 0x1F5 初始化 / 0x101F5 帧分块（卷句柄 ``\\\\.\\X:`` 会被存储栈丢弃分块）。
  该路径需要管理员权限：非提权面板自动经由本机回环的提权助手进程（token 鉴权）转发。

同时提供 TRCC 进程检测与接管（结束 TRCC.exe / USBLCD.exe / USBLCDNEW.exe）。
"""
from __future__ import annotations

import ctypes
import json
import os
import secrets
import socket
import struct
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

IS_WIN = sys.platform == "win32"

# ---------------------------------------------------------------------------
# 设备标识与协议常量
# ---------------------------------------------------------------------------
BULK_VID_PID = (0x87AD, 0x70DB)
SCSI_VID_PID = (0x0402, 0x3922)

# 87AD:70DB 的 WinUSB 设备接口 GUID（MS OS 描述符声明）
BULK_INTERFACE_GUID = "1D4B2365-4749-48EA-B38A-7C6FDDDD7E26"
# 通用 USB 设备接口 GUID（兜底枚举）
USB_DEVICE_INTERFACE_GUID = "A5DCBF10-6530-11D2-901F-00C04FB951ED"

BULK_MAGIC = b"\x12\x34\x56\x78"
BULK_CMD_JPEG = 2
BULK_CMD_RGB565 = 3
BULK_HEADER_LEN = 64
BULK_WRITE_CHUNK = 16 * 1024
BULK_HANDSHAKE_READ = 1024

SCSI_POLL_CMD = 0xF5
SCSI_INIT_CMD = 0x1F5
SCSI_POLL_SIZE = 0xE100
SCSI_FRAME_CMD_BASE = 0x101F5
SCSI_CHUNK_LARGE = 0x10000
SCSI_CHUNK_SMALL = 0xE100
SCSI_SMALL_PIXELS = 76800
SCSI_HELPER_FILE = Path(__file__).resolve().parents[1] / "runtime" / "scsi_helper.json"
SCSI_HELPER_LOG = Path(__file__).resolve().parents[1] / "runtime" / "scsi_helper.log"

# SCSI 直连（PhysicalDrive）需要管理员权限；非提权面板通过本机回环的提权助手进程转发
# 初始化与帧数据，避免把整个 WebView2 面板以管理员身份运行。
_ELEVATE_ALLOWED = {"value": False}


@contextmanager
def elevation_allowed(allowed: bool) -> Iterator[None]:
    prev = _ELEVATE_ALLOWED["value"]
    _ELEVATE_ALLOWED["value"] = bool(allowed)
    try:
        yield
    finally:
        _ELEVATE_ALLOWED["value"] = prev


def elevation_allowed_now() -> bool:
    return bool(_ELEVATE_ALLOWED["value"])

TRCC_PROCESS_NAMES = ("trcc.exe", "usblcd.exe", "usblcdnew.exe")

_PM_TO_FBL = {
    5: 50, 7: 64, 9: 224, 10: 224, 11: 224, 12: 224, 13: 224, 14: 64,
    15: 224, 16: 224, 17: 224, 18: 224, 20: 224, 32: 100, 50: 50,
    63: 114, 64: 114, 65: 192, 66: 192, 68: 192, 69: 192,
}

_FBL_RESOLUTION = {
    36: (240, 240), 37: (240, 240),
    49: (320, 240), 50: (320, 240), 51: (320, 240), 52: (320, 240),
    53: (320, 240), 58: (320, 240), 54: (360, 360), 59: (640, 172),
    60: (320, 176), 64: (640, 480), 72: (480, 480), 100: (320, 320),
    101: (320, 320), 102: (320, 320), 114: (1600, 720), 128: (1280, 480),
    129: (480, 480), 192: (1920, 462), 224: (854, 480),
}

_PM_RESOLUTION_OVERRIDE = {
    10: (960, 540), 12: (800, 480), 13: (960, 320), 15: (640, 172),
    16: (960, 540), 17: (960, 320), 18: (960, 320), 68: (1280, 480),
    69: (1920, 440),
}

# 分辨率 → 硬件线序旋转（base, invert）。与 TRCC / trcc-linux 协议表一致。
_ROTATE_TABLE: Dict[Tuple[int, int], Tuple[bool, int, bool]] = {
    (320, 240): (True, 90, True),     # RGB565 默认 90°；JPEG PM=5 在下面特判
    (320, 176): (True, 90, True),
    (640, 480): (True, 0, True),
    (640, 172): (True, 0, True),
    (854, 480): (True, 0, False),
    (800, 480): (True, 0, False),
    (960, 320): (True, 180, True),
    (960, 540): (True, 0, True),
    (1280, 480): (True, 0, True),
    (1600, 720): (True, 180, True),
    (1920, 462): (True, 180, True),
    (1920, 440): (True, 180, True),
}


@dataclass(frozen=True)
class LcdProfile:
    width: int
    height: int
    jpeg: bool = False
    big_endian: bool = False
    rotate: bool = False
    rotate_base: int = 0
    rotate_invert: bool = True
    fbl: int = 0
    pm: int = 0
    sub: int = 0

    @property
    def resolution(self) -> Tuple[int, int]:
        return self.width, self.height

    @property
    def wire_rotation_base(self) -> int:
        if not self.rotate:
            return 0
        return self.rotate_base

    def wire_angle(self, user_rotation: int = 0) -> int:
        """把用户设置的旋转角度折算成发往硬件的帧旋转角度（顺时针）。"""
        user_rotation = int(user_rotation or 0) % 360
        if self.rotate:
            signed = -user_rotation if self.rotate_invert else user_rotation
            return (self.rotate_base + signed) % 360
        return (360 - user_rotation) % 360 if user_rotation else 0


def _resolve_resolution(fbl: int, pm: int) -> Tuple[int, int]:
    if pm in _PM_RESOLUTION_OVERRIDE:
        return _PM_RESOLUTION_OVERRIDE[pm]
    return _FBL_RESOLUTION.get(fbl, (320, 320))


def bulk_profile(pm: int, sub: int = 0) -> LcdProfile:
    """根据 87AD 握手响应的 PM/SUB 推导分辨率、编码与旋转。"""
    fbl = _PM_TO_FBL.get(pm, 72)
    width, height = _resolve_resolution(fbl, pm)
    jpeg = pm not in (32, 50)
    big_endian = fbl in (49, 100, 101, 102) or pm == 50
    rotate, base, invert = _ROTATE_TABLE.get(
        (width, height), (width != height and height < width, 90, True))
    # SUB 字节决定的分辨率专属编码基准（同 TRCC ENCODE_ROTATIONS 的 alt_subs 分支）
    if (width, height) == (320, 240):
        base = 0 if jpeg else 90
    elif (width, height) == (960, 540):
        base = 180 if sub in (5, 7) else 0
        invert = True
    elif (width, height) == (960, 320):
        base = 0 if sub < 5 else 180
        invert = True
    elif (width, height) == (1600, 720):
        base = 0 if sub == 3 else 180
        invert = True
    elif (width, height) == (1280, 480):
        base = 90 if sub == 2 else 0
        invert = True
    elif (width, height) in ((1920, 462), (1920, 440)):
        base = 0 if sub in (2, 3, 4) else 180
        invert = True
    return LcdProfile(width, height, jpeg=jpeg, big_endian=big_endian,
                      rotate=rotate, rotate_base=base, rotate_invert=invert,
                      fbl=fbl, pm=pm, sub=sub)


def scsi_profile(fbl: int) -> LcdProfile:
    """根据 SCSI 轮询首字节（FBL）推导分辨率、字节序与旋转。"""
    width, height = _resolve_resolution(fbl, fbl)
    big_endian = fbl in (51, 100, 101, 102)
    rotate, base, invert = _ROTATE_TABLE.get(
        (width, height), (width != height and height < width, 90, True))
    return LcdProfile(width, height, jpeg=False, big_endian=big_endian,
                      rotate=rotate, rotate_base=base, rotate_invert=invert,
                      fbl=fbl, pm=fbl, sub=0)


# ---------------------------------------------------------------------------
# Windows 基础类型 / 工具
# ---------------------------------------------------------------------------
if IS_WIN:
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    class _GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                    ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    class _SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint32), ("InterfaceClassGuid", _GUID),
                    ("Flags", ctypes.c_uint32), ("Reserved", ctypes.c_size_t)]

    class _SP_DEVINFO_DATA(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint32), ("ClassGuid", _GUID),
                    ("DevInst", ctypes.c_uint32), ("Reserved", ctypes.c_size_t)]

    class _STORAGE_DEVICE_NUMBER(ctypes.Structure):
        _fields_ = [("DeviceType", ctypes.c_uint32), ("DeviceNumber", ctypes.c_uint32),
                    ("PartitionNumber", ctypes.c_uint32)]

    _setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    _setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    _setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                               ctypes.c_void_p, ctypes.c_uint32]
    _setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    _setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.c_void_p, ctypes.c_void_p]
    _setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    _cfgmgr32 = ctypes.WinDLL("cfgmgr32", use_last_error=True)
    try:
        _winusb = ctypes.WinDLL("winusb", use_last_error=True)
    except OSError:  # pragma: no cover - 缺少 WinUSB 时退化为 bridge
        _winusb = None

    _INVALID_HANDLE = ctypes.c_void_p(-1).value
    _FILE_SHARE_READ_WRITE = 0x3
    _OPEN_EXISTING = 3
    _FILE_FLAG_OVERLAPPED = 0x40000000
    _GENERIC_READ = 0x80000000
    _GENERIC_WRITE = 0x40000000
    _GENERIC_RW = _GENERIC_READ | _GENERIC_WRITE
    _IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x2D1080
    _IOCTL_STORAGE_MCN_CONTROL = 0x2D0944
    _IOCTL_SCSI_PASS_THROUGH_DIRECT = 0x4D014
    _GUID_DEVINTERFACE_DISK = "53F56307-B6BF-11D0-94F2-00A0C91EFB8B"
    _ERROR_IO_PENDING = 997
    _WAIT_OBJECT_0 = 0

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                    ("Offset", ctypes.c_uint32), ("OffsetHigh", ctypes.c_uint32),
                    ("hEvent", ctypes.c_void_p)]

    _k32.CreateFileW.restype = ctypes.c_void_p
    _k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                 ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                 ctypes.c_void_p]
    _k32.CloseHandle.argtypes = [ctypes.c_void_p]
    _k32.DeviceIoControl.restype = ctypes.c_int
    _k32.DeviceIoControl.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
    _k32.GetLogicalDriveStringsW.argtypes = [ctypes.c_uint32, ctypes.c_wchar_p]
    _k32.CreateEventW.restype = ctypes.c_void_p
    _k32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
    _k32.ResetEvent.argtypes = [ctypes.c_void_p]
    _k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    _k32.WaitForSingleObject.restype = ctypes.c_uint32
    _k32.GetOverlappedResult.argtypes = [ctypes.c_void_p, ctypes.POINTER(_OVERLAPPED),
                                         ctypes.POINTER(ctypes.c_uint32), ctypes.c_int]
    _k32.GetOverlappedResult.restype = ctypes.c_int
    try:
        _k32.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.POINTER(_OVERLAPPED)]
        _k32.CancelIoEx.restype = ctypes.c_int
    except AttributeError:
        pass

    class _SCSI_PASS_THROUGH_DIRECT(ctypes.Structure):
        _fields_ = [
            ("Length", ctypes.c_uint16), ("ScsiStatus", ctypes.c_uint8),
            ("PathId", ctypes.c_uint8), ("TargetId", ctypes.c_uint8),
            ("Lun", ctypes.c_uint8), ("CdbLength", ctypes.c_uint8),
            ("SenseInfoLength", ctypes.c_uint8), ("DataIn", ctypes.c_uint8),
            ("DataTransferLength", ctypes.c_uint32),
            ("TimeOutValue", ctypes.c_uint32),
            ("DataBuffer", ctypes.c_void_p), ("SenseInfoOffset", ctypes.c_uint32),
            ("Cdb", ctypes.c_uint8 * 16),
        ]

    class _SPTD_WITH_BUFFER(ctypes.Structure):
        _fields_ = [("sptd", _SCSI_PASS_THROUGH_DIRECT),
                    ("sense", ctypes.c_uint8 * 32)]

    class _USB_INTERFACE_DESCRIPTOR(ctypes.Structure):
        _fields_ = [
            ("bLength", ctypes.c_uint8), ("bDescriptorType", ctypes.c_uint8),
            ("bInterfaceNumber", ctypes.c_uint8), ("bAlternateSetting", ctypes.c_uint8),
            ("bNumEndpoints", ctypes.c_uint8), ("bInterfaceClass", ctypes.c_uint8),
            ("bInterfaceSubClass", ctypes.c_uint8),
            ("bInterfaceProtocol", ctypes.c_uint8), ("iInterface", ctypes.c_uint8),
        ]

    class _WINUSB_PIPE_INFORMATION(ctypes.Structure):
        _fields_ = [("PipeType", ctypes.c_uint32), ("PipeId", ctypes.c_uint8),
                    ("MaximumPacketSize", ctypes.c_uint16), ("Interval", ctypes.c_uint8)]

    if _winusb is not None:
        _winusb.WinUsb_Initialize.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        _winusb.WinUsb_Initialize.restype = ctypes.c_int
        _winusb.WinUsb_Free.argtypes = [ctypes.c_void_p]
        _winusb.WinUsb_QueryInterfaceSettings.argtypes = [
            ctypes.c_void_p, ctypes.c_uint8, ctypes.POINTER(_USB_INTERFACE_DESCRIPTOR)]
        _winusb.WinUsb_QueryInterfaceSettings.restype = ctypes.c_int
        _winusb.WinUsb_QueryPipe.argtypes = [
            ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint8,
            ctypes.POINTER(_WINUSB_PIPE_INFORMATION)]
        _winusb.WinUsb_QueryPipe.restype = ctypes.c_int
        _winusb.WinUsb_WritePipe.argtypes = [
            ctypes.c_void_p, ctypes.c_uint8, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        _winusb.WinUsb_WritePipe.restype = ctypes.c_int
        _winusb.WinUsb_ReadPipe.argtypes = [
            ctypes.c_void_p, ctypes.c_uint8, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        _winusb.WinUsb_ReadPipe.restype = ctypes.c_int
        _winusb.WinUsb_SetPipePolicy.argtypes = [
            ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_void_p]
        _winusb.WinUsb_SetPipePolicy.restype = ctypes.c_int


def is_elevated() -> bool:
    if not IS_WIN:
        return False
    try:
        return bool(_shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _guid(text: str) -> "_GUID":
    h = text.replace("-", "")
    return _GUID(int(h[:8], 16), int(h[8:12], 16), int(h[12:16], 16),
                 (ctypes.c_ubyte * 8)(*bytes.fromhex(h[16:])))


def enumerate_device_interfaces(guid_text: str) -> List[str]:
    """枚举指定设备接口 GUID 的所有在线接口路径。"""
    if not IS_WIN:
        return []
    g = _guid(guid_text)
    info = _setupapi.SetupDiGetClassDevsW(
        ctypes.byref(g), None, None, 0x02 | 0x10)  # PRESENT | DEVICEINTERFACE
    if not info or info == _INVALID_HANDLE:
        return []
    result: List[str] = []
    try:
        index = 0
        while index < 512:
            iface = _SP_DEVICE_INTERFACE_DATA(cbSize=ctypes.sizeof(_SP_DEVICE_INTERFACE_DATA))
            if not _setupapi.SetupDiEnumDeviceInterfaces(
                    info, None, ctypes.byref(g), index, ctypes.byref(iface)):
                break
            index += 1
            required = ctypes.c_uint32(0)
            _setupapi.SetupDiGetDeviceInterfaceDetailW(
                info, ctypes.byref(iface), None, 0, ctypes.byref(required), None)
            if required.value <= 0:
                continue
            detail = ctypes.create_string_buffer(max(required.value, 16))
            ctypes.c_uint32.from_buffer(detail).value = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            if _setupapi.SetupDiGetDeviceInterfaceDetailW(
                    info, ctypes.byref(iface), detail, len(detail), None, None):
                result.append(ctypes.wstring_at(ctypes.addressof(detail) + 4))
    finally:
        _setupapi.SetupDiDestroyDeviceInfoList(info)
    return result


# ---------------------------------------------------------------------------
# TRCC 进程占用检测与接管
# ---------------------------------------------------------------------------
class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32), ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_uint32), ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32), ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_uint32), ("szExeFile", ctypes.c_wchar * 260),
    ]


def list_trcc_processes() -> List[Dict[str, Any]]:
    """返回正在运行的 TRCC / USBLCD 子进程列表。"""
    if not IS_WIN:
        return []
    _k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    _k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    _k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == _INVALID_HANDLE:
        return []
    result: List[Dict[str, Any]] = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            name = entry.szExeFile or ""
            if name.lower() in TRCC_PROCESS_NAMES:
                result.append({"pid": int(entry.th32ProcessID), "name": name})
            ok = _k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _k32.CloseHandle(snap)
    return result


def trcc_running() -> bool:
    return bool(list_trcc_processes())


def _terminate_pid(pid: int) -> bool:
    if not IS_WIN:
        return False
    _k32.OpenProcess.restype = ctypes.c_void_p
    _k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    handle = _k32.OpenProcess(0x0001 | 0x1000, False, int(pid))
    if not handle or handle == _INVALID_HANDLE:
        return False
    try:
        _k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        return bool(_k32.TerminateProcess(handle, 0))
    finally:
        _k32.CloseHandle(handle)


def kill_trcc_processes(wait_seconds: float = 3.0) -> Tuple[bool, List[Dict[str, Any]]]:
    """结束 TRCC 进程树；返回 (是否全部结束, 剩余进程)。"""
    procs = list_trcc_processes()
    if not procs:
        return True, []
    for wanted in ("trcc.exe", "usblcd.exe", "usblcdnew.exe"):
        for proc in procs:
            if proc["name"].lower() == wanted:
                _terminate_pid(proc["pid"])
    deadline = time.time() + max(0.2, wait_seconds)
    while time.time() < deadline:
        remain = list_trcc_processes()
        if not remain:
            return True, []
        time.sleep(0.1)
    return not trcc_running(), list_trcc_processes()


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


def _entry_script() -> str:
    return str(Path(__file__).resolve().parents[1] / "MXDexDeviceController.py")


def _elevated_python() -> str:
    py = sys.executable or "python.exe"
    if os.name == "nt":
        candidate = os.path.join(os.path.dirname(py), "pythonw.exe")
        if os.path.exists(candidate):
            return candidate
    return py


def run_elevated_stop_trcc(timeout_ms: int = 45000) -> bool:
    """通过 UAC 提权运行 ``MXDexDeviceController.py stop-trcc`` 结束 TRCC。"""
    if not IS_WIN:
        raise RuntimeError("仅 Windows 支持接管 TRCC")
    script = _entry_script()
    exe = _elevated_python()
    params = f'"{script}" stop-trcc'
    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = exe
    sei.lpParameters = params
    sei.lpDirectory = str(Path(script).parent)
    sei.nShow = 0  # SW_HIDE
    _shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    _shell32.ShellExecuteExW.restype = ctypes.c_int
    ok = _shell32.ShellExecuteExW(ctypes.byref(sei))
    if not ok:
        err = ctypes.get_last_error()
        if err == 1223:  # ERROR_CANCELLED
            raise RuntimeError("已取消管理员授权，无法结束 TRCC 进程")
        raise RuntimeError(f"请求管理员权限失败（WinError {err}）")
    proc = sei.hProcess
    if proc:
        try:
            _k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            _k32.WaitForSingleObject.restype = ctypes.c_uint32
            _k32.WaitForSingleObject(proc, timeout_ms)
            _k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            code = ctypes.c_uint32(1)
            _k32.GetExitCodeProcess(proc, ctypes.byref(code))
            return code.value == 0
        finally:
            _k32.CloseHandle(proc)
    return True


def takeover_trcc() -> Dict[str, Any]:
    """结束正在占用屏幕的 TRCC 进程树（需要时弹出 UAC）。"""
    if not trcc_running():
        return {"stopped": False, "elevated": is_elevated(), "message": "TRCC 未运行"}
    if is_elevated():
        ok, remain = kill_trcc_processes()
        if not ok:
            names = ", ".join(f"{p['name']}({p['pid']})" for p in remain)
            raise RuntimeError(f"无法结束 TRCC 进程: {names}")
        return {"stopped": True, "elevated": True, "message": "已结束 TRCC 进程"}
    run_elevated_stop_trcc()
    time.sleep(0.4)
    if trcc_running():
        # 权限不足或 TRCC 被自动拉起
        remain = list_trcc_processes()
        names = ", ".join(f"{p['name']}({p['pid']})" for p in remain)
        raise RuntimeError(f"TRCC 仍在运行（{names}），请手动退出 TRCC 后重试")
    return {"stopped": True, "elevated": True, "via_uac": True,
            "message": "已通过管理员授权结束 TRCC 进程"}


# ---------------------------------------------------------------------------
# 87AD:70DB —— WinUSB Bulk 传输
# ---------------------------------------------------------------------------
def find_bulk_device_path() -> Optional[str]:
    for path in enumerate_device_interfaces(BULK_INTERFACE_GUID):
        low = path.lower()
        if "vid_87ad" in low and "pid_70db" in low:
            return path
    for path in enumerate_device_interfaces(USB_DEVICE_INTERFACE_GUID):
        low = path.lower()
        if "vid_87ad" in low and "pid_70db" in low:
            return path
    return None


class WinUsbBulkLcd:
    """利民 Bulk USB 屏（87AD:70DB），通过 WinUSB 直接下发帧。"""

    def __init__(self) -> None:
        self.path: Optional[str] = None
        self._handle: Optional[int] = None
        self._winusb: Optional[int] = None
        self._event: Optional[int] = None
        self._pipe_out: Optional[int] = None
        self._pipe_in: Optional[int] = None
        self._lock = threading.RLock()
        self.profile: Optional[LcdProfile] = None
        self.last_error: str = ""

    def _open_raw(self, path: str) -> Tuple[Optional[int], int]:
        # WinUSB 要求句柄以 FILE_FLAG_OVERLAPPED 打开，否则 WinUsb_Initialize 返回 ERROR_INVALID_HANDLE
        handle = _k32.CreateFileW(path, _GENERIC_RW, _FILE_SHARE_READ_WRITE,
                                  None, _OPEN_EXISTING, _FILE_FLAG_OVERLAPPED, None)
        if not handle or handle == _INVALID_HANDLE:
            return None, ctypes.get_last_error()
        return handle, 0

    def open(self, retries: int = 3, delay: float = 0.35) -> None:
        if self._winusb:
            return
        if not IS_WIN or _winusb is None:
            raise RuntimeError("WinUSB 不可用（仅支持 Windows）")
        last_err = 0
        for attempt in range(max(1, retries)):
            path = find_bulk_device_path()
            if not path:
                last_err = 2
                time.sleep(delay)
                continue
            handle, err = self._open_raw(path)
            if handle is None:
                last_err = err
                time.sleep(delay)
                continue
            hw = ctypes.c_void_p()
            if not _winusb.WinUsb_Initialize(handle, ctypes.byref(hw)):
                last_err = ctypes.get_last_error() or 1
                _k32.CloseHandle(handle)
                time.sleep(delay)
                continue
            event = _k32.CreateEventW(None, 1, 0, None)
            try:
                self._setup_pipes(hw)
            except Exception:
                _winusb.WinUsb_Free(hw)
                if event:
                    _k32.CloseHandle(event)
                _k32.CloseHandle(handle)
                raise
            self.path, self._handle, self._winusb = path, handle, hw.value
            self._event = event
            self.last_error = ""
            return
        if last_err == 5:
            self.last_error = "WinError 5: 设备被占用或无权限（请退出 TRCC 后重试）"
            raise PermissionError(self.last_error)
        if last_err in (2, 3):
            self.last_error = "未发现 87AD:70DB 水冷屏"
            raise FileNotFoundError(self.last_error)
        self.last_error = f"无法打开 87AD:70DB 屏幕（WinError {last_err}）"
        raise OSError(self.last_error)

    def _setup_pipes(self, hw: ctypes.c_void_p) -> None:
        desc = _USB_INTERFACE_DESCRIPTOR()
        if not _winusb.WinUsb_QueryInterfaceSettings(hw, 0, ctypes.byref(desc)):
            raise OSError(f"WinUsb_QueryInterfaceSettings 失败（WinError {ctypes.get_last_error()}）")
        out_pipe = in_pipe = None
        for index in range(desc.bNumEndpoints):
            pi = _WINUSB_PIPE_INFORMATION()
            if not _winusb.WinUsb_QueryPipe(hw, 0, index, ctypes.byref(pi)):
                continue
            if pi.PipeType != 2:  # BULK
                continue
            if pi.PipeId & 0x80:
                in_pipe = pi.PipeId
            else:
                out_pipe = pi.PipeId
        if out_pipe is None:
            out_pipe, in_pipe = 0x01, 0x81
        self._pipe_out, self._pipe_in = out_pipe, in_pipe
        timeout = ctypes.c_uint32(2000)  # PIPE_TRANSFER_TIMEOUT = 3
        for pipe in (out_pipe, in_pipe):
            _winusb.WinUsb_SetPipePolicy(hw, pipe, 0x03, 4, ctypes.byref(timeout))

    def close(self) -> None:
        with self._lock:
            if self._winusb:
                try:
                    _winusb.WinUsb_Free(self._winusb)
                except Exception:  # noqa: BLE001
                    pass
                self._winusb = None
            if self._event:
                try:
                    _k32.CloseHandle(self._event)
                except Exception:  # noqa: BLE001
                    pass
                self._event = None
            if self._handle:
                try:
                    _k32.CloseHandle(self._handle)
                except Exception:  # noqa: BLE001
                    pass
                self._handle = None
            self._pipe_out = self._pipe_in = None

    @property
    def is_open(self) -> bool:
        return bool(self._winusb)

    def _wait_io(self, ov: Any, timeout_ms: int) -> Tuple[bool, int, int]:
        rc = _k32.WaitForSingleObject(self._event, int(timeout_ms))
        if rc != _WAIT_OBJECT_0:
            try:
                _k32.CancelIoEx(self._handle, ctypes.byref(ov))
            except Exception:  # noqa: BLE001
                pass
            return False, 0, 1460  # ERROR_TIMEOUT
        moved = ctypes.c_uint32(0)
        ok = _k32.GetOverlappedResult(self._handle, ctypes.byref(ov),
                                      ctypes.byref(moved), 0)
        if not ok:
            return False, 0, ctypes.get_last_error()
        return True, int(moved.value), 0

    def _write_raw(self, data: bytes, timeout_ms: int = 3000) -> int:
        if not self._winusb or self._pipe_out is None:
            raise RuntimeError("WinUSB 未打开")
        ov = _OVERLAPPED()
        ov.hEvent = self._event
        _k32.ResetEvent(self._event)
        moved = ctypes.c_uint32(0)
        if not data:
            dummy = (ctypes.c_uint8 * 1)()
            ok = _winusb.WinUsb_WritePipe(self._winusb, self._pipe_out, dummy, 0,
                                          ctypes.byref(moved), ctypes.byref(ov))
        else:
            buf = ctypes.create_string_buffer(data, len(data))
            ok = _winusb.WinUsb_WritePipe(self._winusb, self._pipe_out,
                                          ctypes.cast(buf, ctypes.c_void_p), len(data),
                                          ctypes.byref(moved), ctypes.byref(ov))
        if not ok:
            err = ctypes.get_last_error()
            if err != _ERROR_IO_PENDING:
                raise OSError(f"WinUSB 写入失败（WinError {err}）")
            ok, moved, err = self._wait_io(ov, timeout_ms)
            if not ok:
                raise OSError(f"WinUSB 写入超时/失败（WinError {err}）")
            return int(moved)
        # 同步完成：若事件已触发，以 GetOverlappedResult 的传输字节为准
        if _k32.WaitForSingleObject(self._event, 0) == _WAIT_OBJECT_0:
            moved2 = ctypes.c_uint32(0)
            if _k32.GetOverlappedResult(self._handle, ctypes.byref(ov),
                                        ctypes.byref(moved2), 0):
                return int(moved2.value)
        return int(moved.value)

    def _read_raw(self, length: int, timeout_ms: int = 1500) -> bytes:
        if not self._winusb or self._pipe_in is None:
            raise RuntimeError("WinUSB 未打开")
        buf = (ctypes.c_uint8 * max(1, length))()
        ov = _OVERLAPPED()
        ov.hEvent = self._event
        _k32.ResetEvent(self._event)
        moved = ctypes.c_uint32(0)
        ok = _winusb.WinUsb_ReadPipe(self._winusb, self._pipe_in, buf, length,
                                     ctypes.byref(moved), ctypes.byref(ov))
        if not ok:
            err = ctypes.get_last_error()
            if err != _ERROR_IO_PENDING:
                return b""
            ok, moved, err = self._wait_io(ov, timeout_ms)
            if not ok:
                return b""
            return bytes(buf[:moved])
        if _k32.WaitForSingleObject(self._event, 0) == _WAIT_OBJECT_0:
            moved2 = ctypes.c_uint32(0)
            if _k32.GetOverlappedResult(self._handle, ctypes.byref(ov),
                                        ctypes.byref(moved2), 0):
                return bytes(buf[:moved2.value])
        return bytes(buf[:moved.value])

    def handshake(self) -> Dict[str, Any]:
        with self._lock:
            packet = bytearray(BULK_HEADER_LEN)
            packet[0:4] = BULK_MAGIC
            packet[56] = 1
            self._write_raw(bytes(packet))
            response = b""
            deadline = time.time() + 2.0
            while len(response) < 41 and time.time() < deadline:
                chunk = self._read_raw(BULK_HANDSHAKE_READ)
                if not chunk:
                    time.sleep(0.02)
                    continue
                response += chunk
            if len(response) < 41 or response[24] == 0:
                raise RuntimeError(
                    f"87AD 屏握手失败（收到 {len(response)} 字节，PM="
                    f"{response[24] if len(response) > 24 else 'N/A'}）")
            pm, sub = int(response[24]), int(response[36])
            self.profile = bulk_profile(pm, sub)
            self.last_error = ""
            return {"pm": pm, "sub": sub, "fbl": self.profile.fbl,
                    "width": self.profile.width, "height": self.profile.height,
                    "jpeg": self.profile.jpeg, "big_endian": self.profile.big_endian}

    def send_frame(self, payload: bytes) -> None:
        if self.profile is None:
            raise RuntimeError("87AD 屏尚未握手")
        width, height = self.profile.resolution
        header = bytearray(BULK_HEADER_LEN)
        header[0:4] = BULK_MAGIC
        struct.pack_into("<I", header, 4,
                         BULK_CMD_JPEG if self.profile.jpeg else BULK_CMD_RGB565)
        struct.pack_into("<I", header, 8, width)
        struct.pack_into("<I", header, 12, height)
        struct.pack_into("<I", header, 56, 2)
        struct.pack_into("<I", header, 60, len(payload))
        frame = bytes(header) + payload
        with self._lock:
            for offset in range(0, len(frame), BULK_WRITE_CHUNK):
                chunk = frame[offset:offset + BULK_WRITE_CHUNK]
                moved = self._write_raw(chunk)
                if moved < len(chunk):
                    raise OSError(f"WinUSB 短写 {moved}/{len(chunk)} 字节")
            if len(frame) % 512 == 0:
                self._write_raw(b"")


# ---------------------------------------------------------------------------
# 0402:3922 —— SCSI 透传（PhysicalDrive，需管理员 / 提权助手）
# ---------------------------------------------------------------------------
def _instance_id(devinst: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    if _cfgmgr32.CM_Get_Device_IDW(devinst, buf, len(buf), 0) != 0:
        return ""
    return buf.value


def _parent_devinst(devinst: int) -> Optional[int]:
    parent = ctypes.c_uint32(0)
    if _cfgmgr32.CM_Get_Parent(ctypes.byref(parent), devinst, 0) != 0:
        return None
    return int(parent.value)


def _disk_number_from_path(device_path: str) -> Optional[int]:
    handle = _k32.CreateFileW(device_path, 0, _FILE_SHARE_READ_WRITE, None,
                              _OPEN_EXISTING, 0, None)
    if not handle or handle == _INVALID_HANDLE:
        return None
    try:
        number = _STORAGE_DEVICE_NUMBER()
        returned = ctypes.c_uint32(0)
        ok = _k32.DeviceIoControl(handle, _IOCTL_STORAGE_GET_DEVICE_NUMBER, None, 0,
                                  ctypes.byref(number), ctypes.sizeof(number),
                                  ctypes.byref(returned), None)
        return int(number.DeviceNumber) if ok else None
    finally:
        _k32.CloseHandle(handle)


def find_usb_disk_number(vid: int, pid: int) -> Optional[int]:
    """通过 SetupAPI 设备树定位 VID:PID 对应的物理磁盘号。"""
    if not IS_WIN:
        return None
    g = _guid(_GUID_DEVINTERFACE_DISK)
    info = _setupapi.SetupDiGetClassDevsW(ctypes.byref(g), None, None, 0x12)
    if not info or info == _INVALID_HANDLE:
        return None
    want = f"usb\\vid_{vid:04x}&pid_{pid:04x}"
    try:
        index = 0
        while index < 128:
            iface = _SP_DEVICE_INTERFACE_DATA(cbSize=ctypes.sizeof(_SP_DEVICE_INTERFACE_DATA))
            if not _setupapi.SetupDiEnumDeviceInterfaces(
                    info, None, ctypes.byref(g), index, ctypes.byref(iface)):
                break
            index += 1
            required = ctypes.c_uint32(0)
            _setupapi.SetupDiGetDeviceInterfaceDetailW(
                info, ctypes.byref(iface), None, 0, ctypes.byref(required), None)
            if required.value <= 0:
                continue
            detail = ctypes.create_string_buffer(max(required.value, 16))
            ctypes.c_uint32.from_buffer(detail).value = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            devinfo = _SP_DEVINFO_DATA(cbSize=ctypes.sizeof(_SP_DEVINFO_DATA))
            if not _setupapi.SetupDiGetDeviceInterfaceDetailW(
                    info, ctypes.byref(iface), detail, len(detail), None, ctypes.byref(devinfo)):
                continue
            devinst = int(devinfo.DevInst)
            matched = False
            for _ in range(10):
                if not devinst:
                    break
                if _instance_id(devinst).lower().startswith(want):
                    matched = True
                    break
                parent = _parent_devinst(devinst)
                if parent is None:
                    break
                devinst = parent
            if not matched:
                continue
            path = ctypes.wstring_at(ctypes.addressof(detail) + 4)
            number = _disk_number_from_path(path)
            if number is not None:
                return number
    finally:
        _setupapi.SetupDiDestroyDeviceInfoList(info)
    return None


def _logical_drive_paths() -> List[str]:
    length = _k32.GetLogicalDriveStringsW(0, None)
    if not length:
        return []
    buf = ctypes.create_unicode_buffer(length + 1)
    _k32.GetLogicalDriveStringsW(length + 1, buf)
    drives = [p for p in buf[:].split("\x00") if p]
    return [f"\\\\.\\{d[:2]}" for d in drives]


def find_scsi_volume_path(vid: int = 0x0402, pid: int = 0x3922) -> Optional[str]:
    """返回 USBLCD 卷对应的 ``\\\\.\\X:`` 路径（不需要管理员权限）。"""
    if not IS_WIN:
        return None
    disk_number = find_usb_disk_number(vid, pid)
    if disk_number is None:
        return None
    for path in _logical_drive_paths():
        handle = _k32.CreateFileW(path, _GENERIC_RW, _FILE_SHARE_READ_WRITE, None,
                                  _OPEN_EXISTING, 0, None)
        if not handle or handle == _INVALID_HANDLE:
            continue
        try:
            number = _STORAGE_DEVICE_NUMBER()
            returned = ctypes.c_uint32(0)
            ok = _k32.DeviceIoControl(handle, _IOCTL_STORAGE_GET_DEVICE_NUMBER, None, 0,
                                      ctypes.byref(number), ctypes.sizeof(number),
                                      ctypes.byref(returned), None)
            if ok and int(number.DeviceNumber) == disk_number:
                return path
        finally:
            _k32.CloseHandle(handle)
    return None


def find_scsi_physical_drive_path(vid: int = 0x0402, pid: int = 0x3922) -> Optional[str]:
    """返回 USBLCD 对应的 ``\\\\.\\PhysicalDriveN`` 路径（读写需管理员权限）。"""
    if not IS_WIN:
        return None
    disk_number = find_usb_disk_number(vid, pid)
    if disk_number is None:
        return None
    path = f"\\\\.\\PhysicalDrive{int(disk_number)}"
    handle = _k32.CreateFileW(path, 0, _FILE_SHARE_READ_WRITE, None, _OPEN_EXISTING, 0, None)
    if handle and handle != _INVALID_HANDLE:
        _k32.CloseHandle(handle)
        return path
    # 无访问权限的探测若被策略拒绝，磁盘仍在则按编号返回（后续以管理员打开）
    return path if str(disk_number).isdigit() else None


def _pid_alive(pid: int) -> bool:
    if not IS_WIN or not pid:
        return False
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


def _helper_log(message: str) -> None:
    try:
        SCSI_HELPER_LOG.parent.mkdir(parents=True, exist_ok=True)
        with SCSI_HELPER_LOG.open("a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + message + "\n")
    except OSError:
        pass


def _read_helper_state() -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(SCSI_HELPER_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("port") and data.get("token"):
            return data
    except (OSError, ValueError):
        pass
    return None


def _helper_ping(info: Dict[str, Any], timeout: float = 0.5) -> bool:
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


def scsi_helper_available() -> bool:
    """是否已有可用的 SCSI 直连能力（当前已提权或提权助手存活）。"""
    if not IS_WIN:
        return False
    if is_elevated():
        return True
    info = _read_helper_state()
    if not info:
        return False
    pid = info.get("pid")
    return bool(pid and _pid_alive(int(pid)))


def scsi_needs_admin() -> bool:
    return IS_WIN and not scsi_helper_available()


def _new_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def run_elevated_scsi_helper(port: int, token: str) -> None:
    """通过 UAC 启动提权 SCSI 直连助手（仅监听 127.0.0.1，需 token 鉴权）。"""
    if not IS_WIN:
        raise RuntimeError("仅 Windows 支持 SCSI 直连助手")
    script = _entry_script()
    exe = _elevated_python()
    params = f'"{script}" lcd-scsi-helper --port {int(port)} --token {token}'
    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = exe
    sei.lpParameters = params
    sei.lpDirectory = str(Path(script).parent)
    sei.nShow = 0
    _shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    _shell32.ShellExecuteExW.restype = ctypes.c_int
    ok = _shell32.ShellExecuteExW(ctypes.byref(sei))
    if not ok:
        err = ctypes.get_last_error()
        if err == 1223:  # ERROR_CANCELLED
            raise PermissionError("已取消管理员授权，无法启动 SCSI 屏直连助手")
        if err == 5:  # ERROR_ACCESS_DENIED（可能被安全软件或沙盒拦截）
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


def ensure_scsi_helper(allow_launch: bool = True, timeout: float = 15.0) -> Dict[str, Any]:
    """取回可用的提权助手地址；必要时弹出 UAC 启动助手进程。"""
    with _HELPER_LOCK:
        info = _read_helper_state()
        if info and _helper_ping(info, 0.6):
            return info
        if not allow_launch:
            raise PermissionError(
                "寒冰堡垒 2.4 寸屏直连需要管理员权限：请点击『应用屏幕设置』或『管理员授权』并同意 UAC 授权")
        port = _new_local_port()
        token = secrets.token_hex(16)
        _helper_log(f"launching elevated helper on 127.0.0.1:{port}")
        run_elevated_scsi_helper(port, token)
        deadline = time.time() + max(3.0, timeout)
        probe = {"port": port, "token": token}
        while time.time() < deadline:
            if _helper_ping(probe, 0.5):
                return probe
            time.sleep(0.15)
        raise RuntimeError("SCSI 直连助手启动超时（请确认 UAC 已同意，或检查安全软件拦截）")


def run_scsi_helper(port: int, token: str) -> int:
    """提权助手进程入口：监听回环端口，代非提权面板执行 SCSI 初始化/轮询/帧写入。"""
    if not IS_WIN:
        return 1
    SCSI_HELPER_FILE.parent.mkdir(parents=True, exist_ok=True)
    state = {"pid": os.getpid(), "port": int(port), "token": token, "created": time.time()}
    try:
        SCSI_HELPER_FILE.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass
    _helper_log(f"helper starting pid={os.getpid()} elevated={is_elevated()} port={port}")
    devices: Dict[int, "ScsiLcd"] = {}
    dev_lock = threading.Lock()
    stop_event = threading.Event()

    def close_dev(owner: Optional[int] = None) -> None:
        with dev_lock:
            keys = [owner] if owner is not None else list(devices)
            for key in keys:
                dev = devices.pop(key, None)
                if dev is not None:
                    try:
                        dev.close()
                    except Exception:  # noqa: BLE001
                        pass

    def handle_client(conn: socket.socket) -> None:
        owner = threading.get_ident()
        try:
            conn.settimeout(None)
            rf = conn.makefile("rb")
            while True:
                line = rf.readline()
                if not line:
                    break
                try:
                    req = json.loads(line.decode("utf-8"))
                except ValueError:
                    conn.sendall(b'{"ok":false,"error":"bad json"}\n')
                    continue
                if not isinstance(req, dict) or not secrets.compare_digest(
                        str(req.get("token", "")), token):
                    conn.sendall(b'{"ok":false,"error":"unauthorized"}\n')
                    break
                op = req.get("op")
                resp: Dict[str, Any]
                if op == "ping":
                    resp = {"ok": True}
                elif op == "connect":
                    close_dev()
                    d: Optional[ScsiLcd] = None
                    try:
                        path = find_scsi_physical_drive_path()
                        if not path:
                            raise FileNotFoundError("未找到 USBLCD 物理盘（VID_0402&PID_3922）")
                        d = ScsiLcd(device_path=path, allow_elevate=False)
                        info = d.connect()
                        with dev_lock:
                            devices[owner] = d
                        resp = {"ok": True, "fbl": int(info.get("fbl") or 50),
                                "width": info.get("width"), "height": info.get("height"),
                                "big_endian": bool(info.get("big_endian"))}
                        _helper_log(f"connect ok path={path} fbl={info.get('fbl')}")
                    except Exception as exc:  # noqa: BLE001
                        if d is not None:
                            try:
                                d.close()
                            except Exception:  # noqa: BLE001
                                pass
                        resp = {"ok": False, "error": str(exc)}
                        _helper_log(f"connect failed: {exc}")
                elif op == "frame":
                    try:
                        size = int(req.get("size") or 0)
                        payload = rf.read(size) if size > 0 else b""
                        if payload is None or len(payload) != size:
                            raise ConnectionError("帧数据接收不完整")
                        with dev_lock:
                            dev = devices.get(owner)
                            if dev is None or dev.profile is None:
                                raise RuntimeError("SCSI 屏尚未连接")
                            expected = dev.profile.width * dev.profile.height * 2
                            if size != expected:
                                raise ValueError(f"帧长度 {size} 与 {expected} 不符")
                            dev.send_frame(payload)
                        resp = {"ok": True}
                    except Exception as exc:  # noqa: BLE001
                        resp = {"ok": False, "error": str(exc)}
                        _helper_log(f"frame failed: {exc}")
                elif op == "disconnect":
                    close_dev(owner)
                    resp = {"ok": True}
                elif op == "shutdown":
                    resp = {"ok": True}
                    stop_event.set()
                else:
                    resp = {"ok": False, "error": f"unknown op {op}"}
                try:
                    conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                except OSError:
                    break
        except Exception as exc:  # noqa: BLE001
            _helper_log(f"client error: {exc}")
        finally:
            close_dev(owner)
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            _helper_log("client disconnected")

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
            _helper_log("client connected")
            threading.Thread(target=handle_client, args=(conn,),
                             name="scsi-helper-client", daemon=True).start()
    finally:
        close_dev()
        try:
            srv.close()
        except Exception:  # noqa: BLE001
            pass
        _helper_log("helper stopped")
    return 0


class ScsiLcd:
    """利民 SCSI 水冷屏（0402:3922）。

    必须通过 ``\\\\.\\PhysicalDriveN`` 读写（卷句柄 ``\\\\.\\X:`` 的 data-out 分块
    会被存储栈拒绝/丢弃，面板只会停在未连接的 USB 图标）。PhysicalDrive 读写需要
    管理员权限：非提权进程自动通过本机回环的提权助手进程转发初始化与帧数据。
    """

    def __init__(self, device_path: Optional[str] = None,
                 allow_elevate: Optional[bool] = None) -> None:
        self.path: Optional[str] = device_path
        self._handle: Optional[int] = None
        self._mcn_handle: Optional[int] = None
        self._bufs: Dict[int, Tuple[Any, Any]] = {}
        self._lock = threading.RLock()
        self.profile: Optional[LcdProfile] = None
        self._initialized = False
        self.last_error: str = ""
        self.poll_byte: Optional[int] = None
        self.allow_elevate: bool = elevation_allowed_now() if allow_elevate is None else bool(allow_elevate)
        self._sock: Optional[socket.socket] = None
        self._rfile: Any = None
        self._token: str = ""
        self._remote = False
        self._direct = bool(device_path) or is_elevated()

    @property
    def is_open(self) -> bool:
        return bool(self._handle or self._sock)

    def open(self) -> None:
        if self._handle or self._sock:
            return
        if not IS_WIN:
            raise RuntimeError("SCSI 透传仅支持 Windows")
        if self._direct:
            path = self.path or find_scsi_physical_drive_path()
            if not path:
                self.last_error = "未找到 USBLCD 物理盘（VID_0402&PID_3922）"
                raise FileNotFoundError(self.last_error)
            handle = _k32.CreateFileW(path, _GENERIC_RW, _FILE_SHARE_READ_WRITE, None,
                                      _OPEN_EXISTING, 0, None)
            if not handle or handle == _INVALID_HANDLE:
                err = ctypes.get_last_error()
                self.last_error = f"无法打开 {path}（WinError {err}）"
                if err in (2, 3):
                    raise FileNotFoundError(self.last_error)
                if err == 5:
                    raise PermissionError(self.last_error + "，需要管理员权限")
                raise OSError(self.last_error)
            self.path, self._handle = path, handle
            self._disable_media_polling()
            self._initialized = False
            return
        info = ensure_scsi_helper(allow_launch=self.allow_elevate)
        sock = socket.create_connection(("127.0.0.1", int(info["port"])), timeout=2.0)
        sock.settimeout(8.0)
        self._sock = sock
        self._rfile = sock.makefile("rb")
        self._token = str(info["token"])
        self._remote = True
        self.path = f"helper://127.0.0.1:{info['port']}"
        self._initialized = False

    def _disable_media_polling(self) -> None:
        """关闭 Windows 对可移动盘的每秒媒体检测，避免周期 USB 复位导致闪屏/掉帧。"""
        if not self.path or not self.path.lower().startswith("\\\\.\\physicaldrive"):
            return
        try:
            handle = _k32.CreateFileW(self.path, 0, _FILE_SHARE_READ_WRITE, None,
                                      _OPEN_EXISTING, 0, None)
            if not handle or handle == _INVALID_HANDLE:
                return
            request = ctypes.c_ubyte(1)
            returned = ctypes.c_uint32(0)
            if _k32.DeviceIoControl(handle, _IOCTL_STORAGE_MCN_CONTROL,
                                    ctypes.byref(request), 1, None, 0,
                                    ctypes.byref(returned), None):
                self._mcn_handle = handle
            else:
                err = ctypes.get_last_error()
                _helper_log(f"mcn control failed: WinError {err}")
                _k32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        with self._lock:
            if self._sock is not None:
                try:
                    self._rpc({"op": "disconnect"}, timeout=1.0)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    if self._rfile is not None:
                        self._rfile.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    self._sock.close()
                except Exception:  # noqa: BLE001
                    pass
                self._sock = None
                self._rfile = None
                self._remote = False
                self._token = ""
            if self._mcn_handle:
                try:
                    _k32.CloseHandle(self._mcn_handle)
                except Exception:  # noqa: BLE001
                    pass
                self._mcn_handle = None
            if self._handle:
                try:
                    _k32.CloseHandle(self._handle)
                except Exception:  # noqa: BLE001
                    pass
                self._handle = None
            self._bufs.clear()
            self._initialized = False

    def _rpc(self, payload: Dict[str, Any], timeout: float = 6.0,
             raw: bytes = b"") -> Dict[str, Any]:
        if not self._sock or self._rfile is None:
            raise RuntimeError("SCSI 直连助手未连接")
        message = {**payload, "token": self._token}
        try:
            self._sock.settimeout(timeout)
            self._sock.sendall((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            if raw:
                self._sock.sendall(raw)
            line = self._rfile.readline()
        except OSError as exc:
            self.last_error = f"SCSI 直连助手通信失败: {exc}"
            raise OSError(self.last_error) from exc
        if not line:
            self.last_error = "SCSI 直连助手已断开"
            raise OSError(self.last_error)
        try:
            resp = json.loads(line.decode("utf-8"))
        except ValueError as exc:
            self.last_error = "SCSI 直连助手返回格式错误"
            raise OSError(self.last_error) from exc
        if not resp.get("ok"):
            message = str(resp.get("error") or "SCSI 直连助手执行失败")
            self.last_error = message
            raise OSError(message)
        return resp

    @staticmethod
    def _cdb(cmd: int, size: int) -> bytes:
        return struct.pack("<I", cmd) + b"\x00" * 8 + struct.pack("<I", size)

    def _buffers(self, length: int) -> Tuple[Any, Any]:
        bufs = self._bufs.get(length)
        if bufs is None:
            bufs = (_SPTD_WITH_BUFFER(), (ctypes.c_uint8 * max(1, length))())
            self._bufs[length] = bufs
        return bufs

    def _pass_through(self, cdb: bytes, length: int, data_in: bool,
                      timeout_s: int) -> Tuple[bool, int, Any, Any]:
        if not self._handle:
            raise RuntimeError("SCSI 设备未打开")
        sptdwb, data_buf = self._buffers(length)
        sptd = sptdwb.sptd
        sptd.Length = ctypes.sizeof(_SCSI_PASS_THROUGH_DIRECT)
        sptd.CdbLength = 16
        sptd.SenseInfoLength = 32
        sptd.DataIn = 1 if data_in else 0
        sptd.DataTransferLength = length
        sptd.TimeOutValue = max(1, int(timeout_s))
        sptd.DataBuffer = ctypes.addressof(data_buf)
        sptd.SenseInfoOffset = ctypes.sizeof(_SCSI_PASS_THROUGH_DIRECT)
        ctypes.memmove(sptd.Cdb, bytes(cdb[:16]).ljust(16, b"\x00"), 16)
        returned = ctypes.c_uint32(0)
        ok = _k32.DeviceIoControl(self._handle, _IOCTL_SCSI_PASS_THROUGH_DIRECT,
                                  ctypes.byref(sptdwb), ctypes.sizeof(sptdwb),
                                  ctypes.byref(sptdwb), ctypes.sizeof(sptdwb),
                                  ctypes.byref(returned), None)
        err = 0 if ok else ctypes.get_last_error()
        return bool(ok), err, sptd, data_buf

    def _send_cdb(self, cmd: int, data: bytes, timeout_s: int = 5) -> Tuple[bool, str]:
        sptdwb, data_buf = self._buffers(len(data))
        if data:
            ctypes.memmove(data_buf, data, len(data))
        ok, err, sptd, _ = self._pass_through(self._cdb(cmd, len(data)), len(data),
                                             False, timeout_s)
        if ok and sptd.ScsiStatus == 0:
            return True, ""
        return False, f"cmd=0x{cmd:X} WinError {err} SCSI {sptd.ScsiStatus}"

    def _read_cdb(self, cmd: int, length: int, timeout_s: int = 10) -> Tuple[bytes, str]:
        sptdwb, data_buf = self._buffers(length)
        ctypes.memset(data_buf, 0, length)
        ok, err, sptd, _ = self._pass_through(self._cdb(cmd, length), length, True, timeout_s)
        if ok and sptd.ScsiStatus == 0:
            moved = min(int(sptd.DataTransferLength), length)
            return bytes(data_buf[:moved]), ""
        # Windows 轮询长度不足时会返回 ERROR_SEM_TIMEOUT(121)，但数据已送达
        if err == 121 and sptd.ScsiStatus == 0:
            moved = min(int(sptd.DataTransferLength) or length, length)
            data = bytes(data_buf[:moved])
            if any(data):
                return data, ""
        return b"", f"cmd=0x{cmd:X} WinError {err} SCSI {sptd.ScsiStatus}"

    def poll(self, boot_retries: int = 5) -> int:
        if self._remote:
            raise RuntimeError("提权助手模式下由助手完成轮询（请调用 connect）")
        last_detail = ""
        for attempt in range(boot_retries):
            data, detail = self._read_cdb(SCSI_POLL_CMD, SCSI_POLL_SIZE)
            if data:
                if len(data) >= 8 and data[4:8] == b"\xa1\xa2\xa3\xa4":
                    time.sleep(3.0)
                    continue
                fbl = int(data[0])
                self.poll_byte = fbl
                self.profile = scsi_profile(fbl)
                self.last_error = ""
                return fbl
            last_detail = detail
            time.sleep(0.2)
        self.last_error = f"SCSI 轮询失败: {last_detail}"
        raise RuntimeError(self.last_error)

    def init_display(self) -> None:
        if self._remote:
            raise RuntimeError("提权助手模式下由助手完成初始化（请调用 connect）")
        ok, detail = self._send_cdb(SCSI_INIT_CMD, b"\x00" * SCSI_POLL_SIZE)
        if not ok:
            self.last_error = f"SCSI 初始化失败: {detail}"
            raise RuntimeError(self.last_error)
        self._initialized = True
        time.sleep(0.1)

    def connect(self) -> Dict[str, Any]:
        """打开 PhysicalDrive（或提权助手）→ 轮询 FBL → 复位等待 → 初始化。"""
        self.open()
        if self._remote:
            resp = self._rpc({"op": "connect"}, timeout=18.0)
            fbl = int(resp.get("fbl") or 50)
            self.poll_byte = fbl
            self.profile = scsi_profile(fbl)
            self._initialized = True
            self.last_error = ""
            return {"fbl": fbl, "poll_byte": fbl,
                    "width": self.profile.width, "height": self.profile.height,
                    "big_endian": self.profile.big_endian}
        fbl = self.poll()
        # 轮询后存储驱动会复位 USB 链路，给控制器留出恢复时间再初始化
        time.sleep(1.0)
        self.init_display()
        assert self.profile is not None
        return {"fbl": fbl, "poll_byte": self.poll_byte,
                "width": self.profile.width, "height": self.profile.height,
                "big_endian": self.profile.big_endian}

    @staticmethod
    def frame_chunks(width: int, height: int) -> List[Tuple[int, int]]:
        pixels = int(width) * int(height)
        chunk_size = SCSI_CHUNK_SMALL if pixels <= SCSI_SMALL_PIXELS else SCSI_CHUNK_LARGE
        total = pixels * 2
        chunks: List[Tuple[int, int]] = []
        offset = 0
        index = 0
        while offset < total:
            size = min(chunk_size, total - offset)
            chunks.append((SCSI_FRAME_CMD_BASE | (index << 24), size))
            offset += size
            index += 1
        return chunks

    def send_frame(self, payload: bytes) -> None:
        if self.profile is None:
            raise RuntimeError("SCSI 屏尚未握手")
        width, height = self.profile.resolution
        expected = width * height * 2
        if len(payload) != expected:
            raise ValueError(f"帧长度 {len(payload)} 与 {width}x{height} RGB565 ({expected}) 不符")
        with self._lock:
            if self._remote:
                try:
                    self._rpc({"op": "frame", "size": len(payload)}, timeout=8.0, raw=payload)
                except OSError as exc:
                    self.last_error = f"SCSI 帧写入失败: {exc}"
                    raise OSError(self.last_error) from exc
                return
            offset = 0
            for cmd, size in self.frame_chunks(width, height):
                chunk = payload[offset:offset + size]
                last_detail = ""
                ok = False
                # 偶发 ERROR_GEN_FAILURE(31)/ERROR_NOT_READY(21)/超时：短暂重试后再判定失败
                for _attempt in range(3):
                    ok, detail = self._send_cdb(cmd, chunk)
                    if ok:
                        break
                    last_detail = detail
                    time.sleep(0.04)
                if not ok:
                    self.last_error = f"SCSI 帧分块 {offset} 写入失败: {last_detail}"
                    raise OSError(self.last_error)
                offset += size


# ---------------------------------------------------------------------------
# 统一封装：按设备类型选择传输
# ---------------------------------------------------------------------------
def normalize_resolution_key(width: int, height: int, fallback: str = "warframe_320") -> str:
    from . import constants as C
    for key, dims in C.LCD_RESOLUTIONS.items():
        if tuple(dims) == (int(width), int(height)):
            return key
    return fallback
