"""Windows HID 底层访问封装（SetupAPI 枚举 + hid.dll/kernel32 读写）。

供 Logitech HID++、Sinowealth 键盘、ASRock Polychrome USB 等真实硬件适配器共用。
所有函数在非 Windows 上安全返回空结果/抛出 OSError，便于单元测试在任意平台运行。
"""
from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes as W
from typing import Any, Dict, Iterable, List, Optional

IS_WINDOWS = os.name == "nt"
INVALID_HANDLE = W.HANDLE(-1).value
ERROR_IO_PENDING = 997

if IS_WINDOWS:  # pragma: no branch - Windows 专用封装
    _setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    _hid = ctypes.WinDLL("hid", use_last_error=True)
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", W.DWORD), ("Data2", W.WORD), ("Data3", W.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
        _fields_ = [
            ("cbSize", W.DWORD), ("InterfaceClassGuid", _GUID),
            ("Flags", W.DWORD), ("Reserved", ctypes.c_void_p),
        ]

    class _HIDD_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("Size", W.ULONG), ("VendorID", W.USHORT),
            ("ProductID", W.USHORT), ("VersionNumber", W.USHORT),
        ]

    class _HIDP_CAPS(ctypes.Structure):
        _fields_ = [
            ("Usage", W.USHORT), ("UsagePage", W.USHORT),
            ("InputReportByteLength", W.USHORT),
            ("OutputReportByteLength", W.USHORT),
            ("FeatureReportByteLength", W.USHORT),
            ("Reserved", W.USHORT * 17),
            ("NumberLinkCollectionNodes", W.USHORT),
            ("NumberInputButtonCaps", W.USHORT), ("NumberInputValueCaps", W.USHORT),
            ("NumberInputDataIndices", W.USHORT),
            ("NumberOutputButtonCaps", W.USHORT), ("NumberOutputValueCaps", W.USHORT),
            ("NumberOutputDataIndices", W.USHORT),
            ("NumberFeatureButtonCaps", W.USHORT), ("NumberFeatureValueCaps", W.USHORT),
            ("NumberFeatureDataIndices", W.USHORT),
        ]

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
            ("Offset", W.DWORD), ("OffsetHigh", W.DWORD), ("hEvent", W.HANDLE),
        ]

    _setupapi.SetupDiGetClassDevsW.argtypes = [
        ctypes.POINTER(_GUID), W.LPCWSTR, W.HWND, W.DWORD]
    _setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    _setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_GUID), W.DWORD,
        ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA)]
    _setupapi.SetupDiEnumDeviceInterfaces.restype = W.BOOL
    _setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA),
        ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD), ctypes.c_void_p]
    _setupapi.SetupDiGetDeviceInterfaceDetailW.restype = W.BOOL
    _setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]

    _k32.CreateFileW.argtypes = [
        W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, ctypes.c_void_p]
    _k32.CreateFileW.restype = W.HANDLE
    _k32.CloseHandle.argtypes = [W.HANDLE]
    _k32.CreateEventW.argtypes = [ctypes.c_void_p, W.BOOL, W.BOOL, W.LPCWSTR]
    _k32.CreateEventW.restype = W.HANDLE
    _k32.ReadFile.argtypes = [
        W.HANDLE, ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD),
        ctypes.POINTER(_OVERLAPPED)]
    _k32.ReadFile.restype = W.BOOL
    _k32.WriteFile.argtypes = [
        W.HANDLE, ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD),
        ctypes.POINTER(_OVERLAPPED)]
    _k32.WriteFile.restype = W.BOOL
    _k32.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
    _k32.WaitForSingleObject.restype = W.DWORD
    _k32.GetOverlappedResult.argtypes = [
        W.HANDLE, ctypes.POINTER(_OVERLAPPED), ctypes.POINTER(W.DWORD), W.BOOL]
    _k32.GetOverlappedResult.restype = W.BOOL
    _k32.CancelIoEx.argtypes = [W.HANDLE, ctypes.POINTER(_OVERLAPPED)]
    _k32.CancelIoEx.restype = W.BOOL

    _hid.HidD_GetAttributes.argtypes = [W.HANDLE, ctypes.POINTER(_HIDD_ATTRIBUTES)]
    _hid.HidD_GetAttributes.restype = W.BOOL
    _hid.HidD_GetPreparsedData.argtypes = [W.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    _hid.HidD_GetPreparsedData.restype = W.BOOL
    _hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
    _hid.HidD_FreePreparsedData.restype = W.BOOL
    _hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(_HIDP_CAPS)]
    _hid.HidP_GetCaps.restype = W.LONG
    _hid.HidD_GetProductString.argtypes = [W.HANDLE, ctypes.c_void_p, W.ULONG]
    _hid.HidD_GetProductString.restype = W.BOOL
    _hid.HidD_SetFeature.argtypes = [W.HANDLE, ctypes.c_void_p, W.ULONG]
    _hid.HidD_SetFeature.restype = W.BOOL
    _hid.HidD_GetFeature.argtypes = [W.HANDLE, ctypes.c_void_p, W.ULONG]
    _hid.HidD_GetFeature.restype = W.BOOL

    _HID_GUID = _GUID(
        0x4D1E55B2, 0xF16F, 0x11CF,
        (ctypes.c_ubyte * 8)(0x88, 0xCB, 0x00, 0x11, 0x11, 0x00, 0x00, 0x30),
    )
else:  # pragma: no cover - 非 Windows 占位
    _HID_GUID = None


def enumerate_hid_devices() -> List[Dict[str, Any]]:
    """枚举本机所有 HID 顶层集合，返回 vid/pid/usage/报告长度/路径 等字典。"""
    if not IS_WINDOWS:
        return []
    result: List[Dict[str, Any]] = []
    info_set = _setupapi.SetupDiGetClassDevsW(
        ctypes.byref(_HID_GUID), None, None, 0x12)  # PRESENT | DEVICEINTERFACE
    if not info_set or info_set == INVALID_HANDLE:
        return result
    detail_cb = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
    idx = 0
    try:
        while True:
            iface = _SP_DEVICE_INTERFACE_DATA()
            iface.cbSize = ctypes.sizeof(iface)
            if not _setupapi.SetupDiEnumDeviceInterfaces(
                    info_set, None, ctypes.byref(_HID_GUID), idx, ctypes.byref(iface)):
                break
            idx += 1
            path_buf = ctypes.create_string_buffer(1024)
            ctypes.cast(path_buf, ctypes.POINTER(W.DWORD))[0] = detail_cb
            if not _setupapi.SetupDiGetDeviceInterfaceDetailW(
                    info_set, ctypes.byref(iface), path_buf, 1024, None, None):
                continue
            path = ctypes.wstring_at(ctypes.addressof(path_buf) + 4)
            handle = _k32.CreateFileW(path, 0, 3, None, 3, 0, None)
            if not handle or handle == INVALID_HANDLE:
                continue
            try:
                attrs = _HIDD_ATTRIBUTES()
                attrs.Size = ctypes.sizeof(attrs)
                pp = ctypes.c_void_p()
                caps = _HIDP_CAPS()
                if not _hid.HidD_GetAttributes(handle, ctypes.byref(attrs)):
                    continue
                if not _hid.HidD_GetPreparsedData(handle, ctypes.byref(pp)):
                    continue
                try:
                    _hid.HidP_GetCaps(pp, ctypes.byref(caps))
                finally:
                    _hid.HidD_FreePreparsedData(pp)
                product = ctypes.create_unicode_buffer(256)
                _hid.HidD_GetProductString(handle, product, ctypes.sizeof(product))
                result.append({
                    "vid": int(attrs.VendorID),
                    "pid": int(attrs.ProductID),
                    "version": int(attrs.VersionNumber),
                    "usage_page": int(caps.UsagePage),
                    "usage": int(caps.Usage),
                    "feature_len": int(caps.FeatureReportByteLength),
                    "input_len": int(caps.InputReportByteLength),
                    "output_len": int(caps.OutputReportByteLength),
                    "product": product.value,
                    "path": path,
                })
            finally:
                _k32.CloseHandle(handle)
    finally:
        _setupapi.SetupDiDestroyDeviceInfoList(info_set)
    return result


def find_hid(
    vid: Optional[int] = None,
    pid: Optional[int] = None,
    usage_page: Optional[int] = None,
    usage: Optional[int] = None,
    feature_len: Optional[int] = None,
    input_len: Optional[int] = None,
    output_len: Optional[int] = None,
    path_contains: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """按条件返回第一个匹配的 HID 集合信息。"""
    for info in enumerate_hid_devices():
        if vid is not None and info["vid"] != vid:
            continue
        if pid is not None and info["pid"] != pid:
            continue
        if usage_page is not None and info["usage_page"] != usage_page:
            continue
        if usage is not None and info["usage"] != usage:
            continue
        if feature_len is not None and info["feature_len"] != feature_len:
            continue
        if input_len is not None and info["input_len"] != input_len:
            continue
        if output_len is not None and info["output_len"] != output_len:
            continue
        if path_contains and path_contains.lower() not in info["path"].lower():
            continue
        return info
    return None


def find_hids(**criteria: Any) -> List[Dict[str, Any]]:
    """返回所有满足条件的 HID 集合信息。"""
    out: List[Dict[str, Any]] = []
    for info in enumerate_hid_devices():
        ok = True
        for key, value in criteria.items():
            if value is not None and info.get(key) != value:
                ok = False
                break
        if ok:
            out.append(info)
    return out


def open_hid(path: str, overlapped: bool = False) -> int:
    """打开 HID 集合句柄（读写共享）。overlapped=True 用于带超时的输入/输出报告读取。"""
    if not IS_WINDOWS:
        raise OSError("当前平台不支持 HID 访问")
    flags = 0x40000000 if overlapped else 0  # FILE_FLAG_OVERLAPPED
    handle = _k32.CreateFileW(path, 0xC0000000, 3, None, 3, flags, None)
    if not handle or handle == INVALID_HANDLE:
        raise OSError(f"无法打开 HID 设备 {path}: winerror={ctypes.get_last_error()}")
    return int(handle)


def close_hid(handle: Optional[int]) -> None:
    if IS_WINDOWS and handle and handle != INVALID_HANDLE:
        _k32.CloseHandle(handle)


def hid_set_feature(handle: int, data: bytes, timeout_ms: int = 500) -> None:
    """发送 Feature 报告（data 首字节为 report ID）。"""
    if not IS_WINDOWS:
        raise OSError("当前平台不支持 HID 访问")
    buf = ctypes.create_string_buffer(bytes(data), len(data))
    if not _hid.HidD_SetFeature(handle, buf, len(data)):
        raise OSError(f"HidD_SetFeature 失败: winerror={ctypes.get_last_error()}")


def hid_get_feature(handle: int, size: int, report_id: int = 0) -> Optional[bytes]:
    """读取 Feature 报告，返回长度 size 的原始字节（含 report ID 位于 [0]）。

    注意：调用方需保证缓冲区大于报告长度（这里多分配 64 字节），并把
    首字节设为 report ID，否则部分键盘固件会返回 ERROR_INVALID_PARAMETER(87)。
    """
    if not IS_WINDOWS:
        raise OSError("当前平台不支持 HID 访问")
    buf = ctypes.create_string_buffer(size + 64)
    buf[0] = bytes([report_id & 0xFF])
    if not _hid.HidD_GetFeature(handle, buf, size):
        return None
    return bytes(buf.raw[:size])


def _overlapped_transfer(
    transfer_fn, handle: int, buf: ctypes.Array, size: int, timeout_ms: int
) -> Optional[bytes]:
    ov = _OVERLAPPED()
    event = _k32.CreateEventW(None, False, False, None)
    ov.hEvent = event
    try:
        n = W.DWORD(0)
        ok = transfer_fn(handle, buf, size, ctypes.byref(n), ctypes.byref(ov))
        if not ok:
            err = ctypes.get_last_error()
            if err != ERROR_IO_PENDING:
                return None
            if _k32.WaitForSingleObject(event, max(1, int(timeout_ms))) != 0:
                _k32.CancelIoEx(handle, ctypes.byref(ov))
                return None
            if not _k32.GetOverlappedResult(
                    handle, ctypes.byref(ov), ctypes.byref(n), True):
                return None
        return bytes(buf.raw[:n.value])
    finally:
        _k32.CloseHandle(event)


def hid_write(handle: int, data: bytes, timeout_ms: int = 500,
              overlapped: bool = False) -> bool:
    """写入输出报告（data 首字节为 report ID）。"""
    if not IS_WINDOWS:
        raise OSError("当前平台不支持 HID 访问")
    buf = ctypes.create_string_buffer(bytes(data), len(data))
    if overlapped:
        return _overlapped_transfer(
            _k32.WriteFile, handle, buf, len(data), timeout_ms) is not None
    n = W.DWORD(0)
    return bool(_k32.WriteFile(handle, buf, len(data), ctypes.byref(n), None))


def hid_read(handle: int, size: int, timeout_ms: int = 500,
             overlapped: bool = False) -> Optional[bytes]:
    """读取输入报告；超时或失败返回 None。overlapped=True 时带超时等待。"""
    if not IS_WINDOWS:
        raise OSError("当前平台不支持 HID 访问")
    buf = ctypes.create_string_buffer(size)
    if overlapped:
        return _overlapped_transfer(
            _k32.ReadFile, handle, buf, size, timeout_ms)
    n = W.DWORD(0)
    if not _k32.ReadFile(handle, buf, size, ctypes.byref(n), None):
        return None
    return bytes(buf.raw[:n.value])


def drain_hid_input(handle: int, size: int, max_frames: int = 8,
                    overlapped: bool = True) -> int:
    """清空输入缓冲区的残留报告，返回清掉的帧数（每次最多等待 2ms）。"""
    count = 0
    while count < max_frames:
        frame = hid_read(handle, size, timeout_ms=2, overlapped=overlapped)
        if frame is None:
            break
        count += 1
    return count


def scale_rgb(rgb: Iterable[int], brightness: int) -> tuple:
    """按亮度百分比缩放 RGB。"""
    factor = max(0, min(100, int(brightness))) / 100.0
    return tuple(max(0, min(255, int(round(c * factor)))) for c in rgb)
