r"""ENE DRAM RGB 内存灯控适配器（光威 DDR5 / ENE 0x6802 AUDA0-E6K5-0101）。

协议来源：OpenPyAURA / OpenRGB ENE 协议、GccLite 逆向资料与 Mushkin Lumina
文档，并结合本机两根光威 DDR5 实测：
- 每根内存一个 ENE 控制器，位于 SMBus 7 位地址 0x70..0x77（本机 0x71 / 0x73）；
- 通过 AMD FCH SMBus 主机控制器（PCI 00:14.0, 1022:790B, I/O 基址 0x0B00）
  经已安装的 inpoutx64.dll 做端口 I/O，或回退 CTIIO 设备（\\.\CTIIO）；
- ENE 内部 16 位寄存器：SMBus Write Word（cmd 0x00，高字节先发）设置指针，
  cmd 0x81 读字节、cmd 0x01 写字节（连续写时地址自增）；
- 灯效寄存器：0x8020=0 切换效果模式，0x8020..0x8023 = [0x00, mode, b2, b3]，
  0x8029=亮度档（1..9），0x80F2=效果参数，0x802F=1 与 0x80A0=1 提交；
- 颜色缓冲区位于 0x8160（效果）/ 0x8100（Direct），每颗 LED 3 字节，顺序为 R、B、G；
- 使用全局互斥量 ``Global\\Access_SMBUS.HTP.Method`` 与其他灯控程序串行访问 SMBus；
- 不调用 CTIIO 的 Write_SMB_Block / SetSmbType（公开逆向指出存在内核风险）。
"""
from __future__ import annotations

import atexit
import colorsys
import ctypes
import math
import struct
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .. import constants as C, rgb_animation
from ..models import parse_color
from .base import DeviceAdapter

IS_WIN = sys.platform == "win32"
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _begin_high_resolution_timer() -> bool:
    """提高 Windows 定时器精度，避免 Event.wait 被 15.6ms 粒度拖慢帧率。"""
    if not IS_WIN:
        return False
    try:
        return ctypes.windll.winmm.timeBeginPeriod(1) == 0
    except Exception:  # noqa: BLE001
        return False


def _end_high_resolution_timer(raised: bool) -> None:
    if not raised or not IS_WIN:
        return
    try:
        ctypes.windll.winmm.timeEndPeriod(1)
    except Exception:  # noqa: BLE001
        pass

SMBUS_MUTEX_NAME = "Global\\Access_SMBUS.HTP.Method"
SMBUS_MUTEX_TIMEOUT_MS = 3000

# AMD FCH SMBus 主机控制器（PCI 00:14.0, 1022:790B）
AMD_SMBUS_BASE = 0x0B00
SMBHSTSTS = 0x00
SMBHSTCNT = 0x02
SMBHSTCMD = 0x03
SMBHSTADD = 0x04
SMBHSTDAT0 = 0x05
SMBHSTDAT1 = 0x06
SMBBLKDAT = 0x07
PIIX4_BYTE_DATA = 0x08
PIIX4_WORD_DATA = 0x0C
PIIX4_BLOCK_DATA = 0x14
SMBUS_TIMEOUT_S = 0.08
SMBUS_BLOCK_MAX = 32
ENE_CMD_BLOCK_WRITE = 0x03

# CTIIO（\\.\CTIIO）安全 IOCTL 白名单（不使用 Write_SMB_Block / SetSmbType）
CTIIO_DEVICE = r"\\.\CTIIO"
IOCTL_CTIIO_READ_SMB_TYPE = 0x80502140
IOCTL_CTIIO_READ_SMB_BYTE = 0x80502148
IOCTL_CTIIO_WRITE_SMB_BYTE = 0x8050214C
IOCTL_CTIIO_WRITE_SMB_WORD = 0x80502154
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = 0xFFFFFFFFFFFFFFFF

# ENE 寄存器
ENE_REG_DEVICE_NAME = 0x1000
ENE_REG_CHIP_ID = 0xF01C
ENE_REG_CONFIG_LED_COUNT = 0x1C02
ENE_REG_FW_VER = 0x87FB
ENE_REG_LED_CFG = 0x80A1
ENE_REG_DIRECT = 0x8020
ENE_REG_MODE_BLOCK = 0x8020
ENE_REG_MODE = 0x8021
ENE_REG_BRIGHTNESS = 0x8029
ENE_REG_APPLY_D5 = 0x802F
ENE_REG_EFFECT_PARAM = 0x80F2
ENE_REG_APPLY = 0x80A0
ENE_REG_COLORS_DIRECT_V2 = 0x8100
ENE_REG_COLORS_EFFECT_V2 = 0x8160

ENE_CMD_SET_POINTER = 0x00
ENE_CMD_WRITE_BYTE = 0x01
ENE_CMD_READ_BYTE = 0x81

ENE_MODE_STATIC = 1
ENE_CHIP_ID_6802 = 0x6802
ENE_CHIP_ID_3570 = 0x3570

PROBE_ADDRESSES = tuple(range(0x70, 0x78))

# 经典 ENE 内存/主板控制器型号表：name -> (direct_base, effect_base, max_leds)
KNOWN_DEVICE_PROFILES: Dict[str, Tuple[int, int, int]] = {
    "DIMM_LED-0102": (0x8000, 0x8010, 5),
    "DIMM_LED-0103": (0x8000, 0x8010, 5),
    "LED-0116": (0x8000, 0x8010, 5),
    "AUDA0-E6K5-0101": (0x8100, 0x8160, 10),
    "AUMA0-E6K5-0104": (0x8100, 0x8160, 5),
    "AUMA0-E6K5-0105": (0x8100, 0x8160, 5),
    "AUMA0-E6K5-0106": (0x8100, 0x8160, 5),
}

# 统一 RGB 模式 -> ENE 灯效参数（来自 GccLite 对 GCC 的抓包表）
_EFFECT_SPECS: Dict[C.RGBMode, Dict[str, Any]] = {
    C.RGBMode.OFF: {"animated": False, "mode": ENE_MODE_STATIC, "b2": 0, "b3": 0, "params": []},
    C.RGBMode.STATIC: {"animated": False, "mode": ENE_MODE_STATIC, "b2": 0, "b3": 0, "params": []},
    C.RGBMode.FOLLOW: {"animated": False, "mode": ENE_MODE_STATIC, "b2": 0, "b3": 0, "params": []},
    C.RGBMode.BREATHING: {"animated": True, "mode": 2, "b2": 0, "b3": 0, "params": [0x8C, 0x8E]},
    C.RGBMode.RAINBOW: {"animated": True, "mode": 5, "b2": 0, "b3": 1, "params": [0xDB, 0xDF, 0x7E, 0x1C]},
    C.RGBMode.WAVE: {"animated": True, "mode": 11, "b2": 0, "b3": 0, "params": []},
    C.RGBMode.MUSIC: {"animated": True, "mode": 4, "b2": 0, "b3": 0, "params": [0x11]},
    C.RGBMode.CUSTOM: {"animated": True, "mode": 5, "b2": 0, "b3": 1, "params": [0xDB, 0xDF, 0x7E, 0x1C]},
}


class SmbusError(RuntimeError):
    """SMBus 事务错误（无应答/超时/总线错误）。"""


def swap16(value: int) -> int:
    """交换 16 位值的高低字节。"""
    return ((value & 0xFF) << 8) | ((value >> 8) & 0xFF)


def scale_rgb(rgb: Iterable[int], brightness: float) -> Tuple[int, int, int]:
    """按亮度百分比缩放 RGB。"""
    factor = max(0.0, min(100.0, float(brightness))) / 100.0
    return tuple(max(0, min(255, int(round(c * factor)))) for c in rgb)


def build_color_buffer(rgb: Tuple[int, int, int], led_count: int) -> bytes:
    """构造 ENE 颜色缓冲区（每颗 LED 为 R、B、G 三字节）。"""
    r, g, b = (int(c) & 0xFF for c in rgb)
    return bytes((r, b, g)) * max(1, int(led_count))


def effect_spec(mode: C.RGBMode) -> Dict[str, Any]:
    """返回统一模式对应的 ENE 灯效参数。"""
    return dict(_EFFECT_SPECS.get(mode, _EFFECT_SPECS[C.RGBMode.STATIC]))


def _wire_rbg(colors: Iterable[Tuple[int, int, int]]) -> bytes:
    out = bytearray()
    for r, g, b in colors:
        out.extend((int(r) & 0xFF, int(b) & 0xFF, int(g) & 0xFF))
    return bytes(out)


def render_animation_frame(mode: C.RGBMode, rgb: Tuple[int, int, int], brightness: int,
                           led_count: int, elapsed: float, speed: int = 5,
                           direction: str = "forward",
                           wave_colors=None, led_colors=None) -> bytes:
    """按共享主机时钟渲染一帧动态灯效（返回 R,B,G 线序颜色缓冲）。

    与整机其他 RGB 设备共用同一周期/相位公式与时间纪元，因此动态灯效同步。
    """
    colors = rgb_animation.render_colors(
        mode, rgb, brightness, led_count, elapsed, speed, direction,
        wave_colors=wave_colors, led_colors=led_colors)
    return _wire_rbg(colors)


def parse_chip_id(raw: bytes) -> int:
    """解析 0xF01C 处的两字节芯片 ID（本机为 0x68,0x02 -> 0x6802）。"""
    if len(raw) < 2:
        return 0
    candidates = [(raw[0] << 8) | raw[1], (raw[1] << 8) | raw[0]]
    for value in candidates:
        if value in (ENE_CHIP_ID_6802, ENE_CHIP_ID_3570):
            return value
    return candidates[0]


@dataclass
class EneModule:
    """一个 ENE DRAM RGB 控制器的识别结果。"""

    address: int
    name: str
    chip_id: int
    led_count: int
    direct_base: int
    effect_base: int
    has_d5_brightness: bool = False
    firmware: bytes = b""

    def summary(self) -> Dict[str, Any]:
        return {
            "address": f"0x{self.address:02X}",
            "name": self.name or "ENE DRAM",
            "chip_id": f"0x{self.chip_id:04X}" if self.chip_id else "",
            "led_count": int(self.led_count),
            "direct_base": f"0x{self.direct_base:04X}",
            "effect_base": f"0x{self.effect_base:04X}",
            "has_d5_brightness": bool(self.has_d5_brightness),
            "firmware": self.firmware.hex(),
        }


# ---------------------------------------------------------------------------
# 全局 SMBus 互斥量
# ---------------------------------------------------------------------------
class _SmbusMutex:
    """Global\\Access_SMBUS.HTP.Method 互斥锁（与 iGC/ASRock 等灯控程序串行）。"""

    def __init__(self, name: str = SMBUS_MUTEX_NAME, timeout_ms: int = SMBUS_MUTEX_TIMEOUT_MS):
        self.name = name
        self.timeout_ms = int(timeout_ms)
        self._k32 = None
        self._handle: Optional[int] = None
        self._acquired = False
        if IS_WIN:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
            k32.CreateMutexW.restype = ctypes.c_void_p
            k32.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
            k32.OpenMutexW.restype = ctypes.c_void_p
            k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            k32.WaitForSingleObject.restype = ctypes.c_uint32
            k32.ReleaseMutex.argtypes = [ctypes.c_void_p]
            k32.ReleaseMutex.restype = ctypes.c_bool
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.restype = ctypes.c_bool
            self._k32 = k32

    def __enter__(self) -> "_SmbusMutex":
        if not IS_WIN:
            return self
        handle = self._k32.CreateMutexW(None, False, self.name)
        if not handle:
            handle = self._k32.OpenMutexW(0x00100000, False, self.name)  # SYNCHRONIZE
        if not handle:
            raise SmbusError(f"无法打开 SMBus 互斥量（err={ctypes.get_last_error()}）")
        self._handle = int(handle)
        res = self._k32.WaitForSingleObject(handle, self.timeout_ms)
        if res not in (0, 0x80):  # WAIT_OBJECT_0 / WAIT_ABANDONED
            self._k32.CloseHandle(handle)
            self._handle = None
            raise SmbusError("SMBus 正被其他灯控程序占用，请稍后重试")
        self._acquired = True
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._handle is None:
            return
        try:
            if self._acquired:
                self._k32.ReleaseMutex(self._handle)
        finally:
            self._k32.CloseHandle(self._handle)
            self._handle = None
            self._acquired = False


def smbus_mutex(timeout_ms: int = SMBUS_MUTEX_TIMEOUT_MS) -> _SmbusMutex:
    """创建 SMBus 互斥量上下文（便于单元测试替换）。"""
    return _SmbusMutex(timeout_ms=timeout_ms)


# ---------------------------------------------------------------------------
# 端口 I/O 后端：inpoutx64.dll + AMD FCH SMBus
# ---------------------------------------------------------------------------
class _InpoutPortIo:
    """通过本机已安装的 inpoutx64.dll 做字节端口 I/O。"""

    _CANDIDATE_DLLS = (
        PROJECT_ROOT / "inpoutx64.dll",
        Path(r"C:\Program Files\iGameCenter\inpoutx64.dll"),
        Path(r"C:\Program Files (x86)\iGameCenter\inpoutx64.dll"),
        Path(r"C:\Windows\System32\inpoutx64.dll"),
        Path(r"C:\Windows\inpoutx64.dll"),
    )

    def __init__(self):
        if not IS_WIN:
            raise OSError("当前平台不支持 inpoutx64")
        last_error = ""
        candidates = list(self._CANDIDATE_DLLS)
        try:
            from .. import preferences
            configured = preferences.dependency_path("inpoutx64")
            if configured:
                candidates.insert(0, Path(configured))
        except Exception:  # noqa: BLE001
            pass
        for path in candidates:
            try:
                if not path.is_file():
                    continue
                dll = ctypes.WinDLL(str(path))
                read_byte = dll.DlPortReadPortUchar
                write_byte = dll.DlPortWritePortUchar
                read_byte.argtypes = [ctypes.c_ushort]
                read_byte.restype = ctypes.c_ubyte
                write_byte.argtypes = [ctypes.c_ushort, ctypes.c_ubyte]
                write_byte.restype = None
                if hasattr(dll, "IsInpOutDriverOpen"):
                    dll.IsInpOutDriverOpen.restype = ctypes.c_bool
                    if not dll.IsInpOutDriverOpen():
                        last_error = "inpoutx64 驱动未运行"
                        continue
                self._dll = dll
                self.path = str(path)
                return
            except (OSError, AttributeError) as exc:
                last_error = f"{path}: {exc}"
        raise OSError(f"未找到可用的 inpoutx64.dll（{last_error or '未安装'}）")

    def read_byte(self, port: int) -> int:
        return int(self._dll.DlPortReadPortUchar(int(port) & 0xFFFF))

    def write_byte(self, port: int, value: int) -> None:
        self._dll.DlPortWritePortUchar(int(port) & 0xFFFF, int(value) & 0xFF)


class _AmdFchSmbus:
    """AMD FCH SMBus 主机控制器（PIIX4 兼容）读写封装。"""

    def __init__(self, port_io: _InpoutPortIo, base: int = AMD_SMBUS_BASE):
        self._io = port_io
        self.base = int(base) & 0xFFFF

    def _rd(self, offset: int) -> int:
        return self._io.read_byte(self.base + offset)

    def _wr(self, offset: int, value: int) -> None:
        self._io.write_byte(self.base + offset, int(value) & 0xFF)

    def _busy_check(self) -> None:
        status = self._rd(SMBHSTSTS)
        if status:
            self._wr(SMBHSTSTS, status)
            status = self._rd(SMBHSTSTS)
            if status:
                raise SmbusError(f"SMBus 控制器忙（status=0x{status:02X}）")

    def _wait_done(self) -> None:
        deadline = time.time() + SMBUS_TIMEOUT_S
        while True:
            status = self._rd(SMBHSTSTS)
            if status & 0x08:  # BUS_ERR
                self._wr(SMBHSTSTS, status)
                raise SmbusError("SMBus 总线冲突")
            if not (status & 0x01):  # HOST_BUSY 清除，事务结束
                if status & 0x10:  # FAILED
                    self._wr(SMBHSTSTS, status)
                    raise SmbusError("SMBus 事务失败")
                if status & 0x04:  # DEV_ERR / NACK
                    self._wr(SMBHSTSTS, status)
                    raise SmbusError("SMBus 设备无应答")
                if status & 0x02:  # INTR
                    self._wr(SMBHSTSTS, status)
                    return
            if time.time() >= deadline:
                self._wr(SMBHSTCNT, 0x02)  # KILL
                time.sleep(0.001)
                self._wr(SMBHSTCNT, 0x00)
                stale = self._rd(SMBHSTSTS)
                if stale:
                    self._wr(SMBHSTSTS, stale)
                raise SmbusError("SMBus 事务超时")
            time.sleep(0.0002)

    def _xfer(self, addr7: int, read: bool, command: int, protocol: int,
              data0: int = 0, data1: int = 0) -> None:
        self._busy_check()
        self._wr(SMBHSTADD, ((addr7 << 1) | (1 if read else 0)) & 0xFF)
        self._wr(SMBHSTCMD, command & 0xFF)
        if not read:
            self._wr(SMBHSTDAT0, data0 & 0xFF)
            self._wr(SMBHSTDAT1, data1 & 0xFF)
        self._wr(SMBHSTCNT, protocol & 0x1C)
        self._wr(SMBHSTCNT, (self._rd(SMBHSTCNT) | 0x40) & 0xFF)
        self._wait_done()

    def _block_write(self, addr7: int, command: int, data: bytes) -> None:
        """SMBus Block Write（PIIX4 块模式，最多 32 字节），用于快速刷新颜色。"""
        payload = bytes(data)
        if not 1 <= len(payload) <= SMBUS_BLOCK_MAX:
            raise SmbusError(f"块写长度超出范围: {len(payload)}")
        self._busy_check()
        self._wr(SMBHSTADD, (addr7 << 1) & 0xFF)
        self._wr(SMBHSTCMD, command & 0xFF)
        self._wr(SMBHSTDAT0, len(payload))
        self._rd(SMBHSTCNT)  # 复位 SMBBLKDAT 指针
        for byte in payload:
            self._wr(SMBBLKDAT, byte & 0xFF)
        self._wr(SMBHSTCNT, PIIX4_BLOCK_DATA & 0x1C)
        self._wr(SMBHSTCNT, (self._rd(SMBHSTCNT) | 0x40) & 0xFF)
        self._wait_done()

    def set_pointer(self, addr7: int, register: int) -> None:
        # PIIX4 SMBus Word 先发 DAT0 再发 DAT1；ENE 指针要求寄存器高字节先发
        word = swap16(register & 0xFFFF)
        self._xfer(addr7, False, ENE_CMD_SET_POINTER, PIIX4_WORD_DATA,
                   word & 0xFF, (word >> 8) & 0xFF)

    def read_byte_register(self, addr7: int, register: int) -> int:
        self.set_pointer(addr7, register)
        self._xfer(addr7, True, ENE_CMD_READ_BYTE, PIIX4_BYTE_DATA)
        return self._rd(SMBHSTDAT0)

    def write_byte_register(self, addr7: int, register: int, value: int) -> None:
        self.set_pointer(addr7, register)
        self._xfer(addr7, False, ENE_CMD_WRITE_BYTE, PIIX4_BYTE_DATA, value & 0xFF, 0)

    def write_bytes(self, addr7: int, register: int, data: bytes) -> None:
        self.set_pointer(addr7, register)
        for byte in data:
            self._xfer(addr7, False, ENE_CMD_WRITE_BYTE, PIIX4_BYTE_DATA, byte & 0xFF, 0)

    def write_color_buffer(self, addr7: int, register: int, data: bytes) -> None:
        self.set_pointer(addr7, register)
        self._block_write(addr7, ENE_CMD_BLOCK_WRITE, data)

    def read_bytes(self, addr7: int, register: int, count: int) -> bytes:
        return bytes(self.read_byte_register(addr7, register + i) for i in range(count))

    def close(self) -> None:
        return None


# ---------------------------------------------------------------------------
# CTIIO 后端（\\.\CTIIO，只使用安全 IOCTL；无 inpout 时或提权运行时可用）
# ---------------------------------------------------------------------------
class _CtiIoSmbus:
    """通过 ENE CTIIO 驱动的 12 字节内联 SMBus 请求访问（不使用块写）。"""

    def __init__(self):
        if not IS_WIN:
            raise OSError("当前平台不支持 CTIIO")
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k32.CreateFileW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ]
        self._k32.CreateFileW.restype = ctypes.c_void_p
        self._k32.DeviceIoControl.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
        ]
        self._k32.DeviceIoControl.restype = ctypes.c_bool
        self._k32.CloseHandle.argtypes = [ctypes.c_void_p]
        self._k32.CloseHandle.restype = ctypes.c_bool
        handle = self._k32.CreateFileW(
            CTIIO_DEVICE, GENERIC_READ | GENERIC_WRITE, 3, None, OPEN_EXISTING, 0, None)
        if not handle or int(handle) == INVALID_HANDLE_VALUE:
            raise OSError(f"无法打开 CTIIO 设备（err={ctypes.get_last_error()}）")
        self._handle = int(handle)
        out = self._ioctl(IOCTL_CTIIO_READ_SMB_TYPE, bytes(12), 8)
        if not out or not out[0]:
            self.close()
            raise OSError("CTIIO 未报告有效的 SMBus 控制器类型")

    def _ioctl(self, code: int, payload: bytes, out_len: int = 8) -> Optional[bytes]:
        in_buf = ctypes.create_string_buffer(payload, len(payload))
        out_buf = ctypes.create_string_buffer(max(1, out_len))
        returned = ctypes.c_uint32(0)
        ok = self._k32.DeviceIoControl(
            self._handle, code, in_buf, len(payload), out_buf, out_len,
            ctypes.byref(returned), None)
        if not ok:
            return None
        return out_buf.raw[:returned.value]

    @staticmethod
    def _packet(addr7: int, command: int, value: int = 0) -> bytes:
        pkt = bytearray(12)
        pkt[0] = 0x00
        pkt[1] = int(addr7) & 0x7F
        pkt[2] = int(command) & 0xFF
        pkt[3:11] = struct.pack("<Q", int(value) & 0xFFFFFFFFFFFFFFFF)
        pkt[11] = 0x00
        return bytes(pkt)

    def _require(self, code: int, addr7: int, command: int, value: int = 0) -> bytes:
        out = self._ioctl(code, self._packet(addr7, command, value))
        if out is None:
            raise SmbusError(f"CTIIO 请求失败（cmd=0x{command:02X}, err={ctypes.get_last_error()}）")
        return out

    def set_pointer(self, addr7: int, register: int) -> None:
        # CtiIo64 的 ich5_smb_word 会把 16 位值按大端发到总线；ENE 要求寄存器高字节先发
        self._require(IOCTL_CTIIO_WRITE_SMB_WORD, addr7, ENE_CMD_SET_POINTER, register & 0xFFFF)

    def read_byte_register(self, addr7: int, register: int) -> int:
        self.set_pointer(addr7, register)
        out = self._require(IOCTL_CTIIO_READ_SMB_BYTE, addr7, ENE_CMD_READ_BYTE)
        if len(out) < 1:
            raise SmbusError("CTIIO 读字节响应为空")
        return int(out[0])

    def write_byte_register(self, addr7: int, register: int, value: int) -> None:
        self.set_pointer(addr7, register)
        self._require(IOCTL_CTIIO_WRITE_SMB_BYTE, addr7, ENE_CMD_WRITE_BYTE, value & 0xFF)

    def _write_raw_byte(self, addr7: int, value: int) -> None:
        self._require(IOCTL_CTIIO_WRITE_SMB_BYTE, addr7, ENE_CMD_WRITE_BYTE, value & 0xFF)

    def write_bytes(self, addr7: int, register: int, data: bytes) -> None:
        self.set_pointer(addr7, register)
        for byte in data:
            self._write_raw_byte(addr7, byte)

    def write_color_buffer(self, addr7: int, register: int, data: bytes) -> None:
        # CTIIO 的 Write_SMB_Block IOCTL 存在内核崩溃风险，这里保持逐字节写
        self.write_bytes(addr7, register, data)

    def read_bytes(self, addr7: int, register: int, count: int) -> bytes:
        return bytes(self.read_byte_register(addr7, register + i) for i in range(count))

    def close(self) -> None:
        if getattr(self, "_handle", None):
            self._k32.CloseHandle(self._handle)
            self._handle = None


def create_backend():
    """创建可用的 SMBus 后端：优先 inpoutx64（无需提权），其次 CTIIO。"""
    if not IS_WIN:
        raise OSError("当前平台不支持 SMBus 访问")
    errors = []
    try:
        return _AmdFchSmbus(_InpoutPortIo())
    except Exception as exc:  # noqa: BLE001
        errors.append(f"inpoutx64: {exc}")
    try:
        return _CtiIoSmbus()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"CTIIO: {exc}")
    raise OSError("；".join(errors))


def read_spd5118_temperatures(addresses: Optional[Iterable[int]] = None) -> List[Dict[str, Any]]:
    """只读扫描 DDR5 SPD5118 温度传感器（MR0=0x51，MR5 bit1 温度支持，MR31 温度字）。

    返回 [{"address": 0x51, "temp": 29.0}, ...]；无 SMBus 后端或设备不支持时返回空列表。
    与 ENE 灯控共用 AMD FCH SMBus 及全局互斥量，读取周期由调用方缓存控制。
    """
    if not IS_WIN:
        return []
    addr_list = list(addresses) if addresses is not None else list(range(0x50, 0x58))
    try:
        backend = create_backend()
    except Exception:  # noqa: BLE001
        return []
    if not (hasattr(backend, "_xfer") and hasattr(backend, "_rd")):
        try:
            backend.close()
        except Exception:  # noqa: BLE001
            pass
        return []
    result: List[Dict[str, Any]] = []
    try:
        with smbus_mutex(timeout_ms=1200):
            for addr in addr_list:
                try:
                    backend._xfer(addr, True, 0x00, PIIX4_BYTE_DATA)
                    mr0 = backend._rd(SMBHSTDAT0)
                    if mr0 != 0x51:  # SPD5118 device type
                        continue
                    backend._xfer(addr, True, 0x05, PIIX4_BYTE_DATA)
                    cap = backend._rd(SMBHSTDAT0)
                    if not (cap & 0x02):  # temperature sensor support
                        continue
                    backend._xfer(addr, True, 0x31, PIIX4_WORD_DATA)
                    lo = backend._rd(SMBHSTDAT0)
                    hi = backend._rd(SMBHSTDAT1)
                    raw = (lo | (hi << 8)) >> 2
                    signed = raw & 0x3FF
                    if signed & 0x200:
                        signed -= 0x400
                    temp = round(signed * 0.25, 2)
                    if -40.0 <= temp <= 150.0:
                        result.append({"address": int(addr), "temp": temp})
                except (SmbusError, OSError, ValueError):
                    continue
    except (SmbusError, OSError):
        pass
    finally:
        try:
            backend.close()
        except Exception:  # noqa: BLE001
            pass
    return result


# ---------------------------------------------------------------------------
# 适配器
# ---------------------------------------------------------------------------
class EneDramAdapter(DeviceAdapter):
    """光威/通用 ENE DRAM RGB 内存灯控适配器。"""

    name = "ene_dram"
    capabilities = ("rgb",)

    def __init__(self, descriptor, options=None):
        super().__init__(descriptor, options)
        self._backend = None
        self._modules: List[EneModule] = []
        self._lock = threading.RLock()
        self._online = False
        self._probe_data: Dict[str, Any] = {}
        self._addresses = self._parse_addresses(self.options.get("addresses"))
        self._fallback_led_count = int(self.options.get("led_count", 16) or 16)
        self._anim_thread: Optional[threading.Thread] = None
        self._anim_stop: Optional[threading.Event] = None
        self._anim_state: Optional[Dict[str, Any]] = None
        self._anim_active = False
        self._atexit_registered = False

    @staticmethod
    def _parse_addresses(value: Any) -> Optional[List[int]]:
        if value is None:
            return None
        if isinstance(value, str):
            items = [part.strip() for part in value.split(",") if part.strip()]
            try:
                return [int(part, 0) for part in items]
            except ValueError:
                return None
        if isinstance(value, (list, tuple)):
            result = []
            for item in value:
                try:
                    result.append(int(item))
                except (TypeError, ValueError):
                    continue
            return result or None
        return None

    def _close_backend(self) -> None:
        backend, self._backend = self._backend, None
        if backend is not None:
            try:
                backend.close()
            except Exception:  # noqa: BLE001
                pass

    def _set_bridge(self, note: str) -> None:
        self._close_backend()
        self._modules = []
        self._mode = "bridge"
        self.connected = True
        self._online = True
        self._probe_data = {
            "protocol": "ENE DRAM RGB (bridge)",
            "consumer": "iGameCenter / ASRRGBLED / 原厂灯控",
            "note": note,
            "led_count": self._fallback_led_count,
        }

    def _discover(self, backend) -> List[EneModule]:
        addresses = self._addresses or list(PROBE_ADDRESSES)
        modules: List[EneModule] = []
        with smbus_mutex():
            for address in addresses:
                module = self._probe_module(backend, address)
                if module is not None:
                    modules.append(module)
        return modules

    @staticmethod
    def _probe_module(backend, address: int) -> Optional[EneModule]:
        try:
            raw_name = backend.read_bytes(address, ENE_REG_DEVICE_NAME, 16)
        except SmbusError:
            return None
        name = raw_name.split(b"\x00", 1)[0].decode("ascii", "ignore").strip()

        chip_id = 0
        try:
            chip_id = parse_chip_id(backend.read_bytes(address, ENE_REG_CHIP_ID, 2))
        except SmbusError:
            chip_id = 0

        firmware = b""
        try:
            firmware = backend.read_bytes(address, ENE_REG_FW_VER, 5)
        except SmbusError:
            firmware = b""

        led_cfg = b""
        try:
            led_cfg = backend.read_bytes(address, ENE_REG_LED_CFG, 5)
        except SmbusError:
            led_cfg = b""

        cfg_led_count = 0
        try:
            cfg_led_count = backend.read_byte_register(address, ENE_REG_CONFIG_LED_COUNT)
        except SmbusError:
            cfg_led_count = 0

        # 确定型号配置
        if chip_id == ENE_CHIP_ID_6802:
            direct_base, effect_base, max_leds = 0x8100, 0x8160, 8
        elif chip_id == ENE_CHIP_ID_3570:
            direct_base, effect_base, max_leds = 0x8000, 0x8010, 5
        elif name in KNOWN_DEVICE_PROFILES:
            direct_base, effect_base, max_leds = KNOWN_DEVICE_PROFILES[name]
        elif name.startswith(("AUDA", "AUMA")):
            direct_base, effect_base, max_leds = 0x8100, 0x8160, 10
        elif name.startswith("DIMM_LED"):
            direct_base, effect_base, max_leds = 0x8000, 0x8010, 5
        else:
            return None

        # LED 数量：DDR5 新协议 0x80A1[1] 优先，其次经典配置表 0x1C02
        reported = led_cfg[1] if len(led_cfg) >= 2 else 0
        led_count = 0
        for candidate in (reported, cfg_led_count):
            if 1 <= candidate <= max_leds:
                led_count = candidate
                break
        if not led_count:
            led_count = min(max_leds, 8)

        has_d5_brightness = len(firmware) >= 2 and firmware[1] == 0xD5
        return EneModule(
            address=int(address),
            name=name,
            chip_id=chip_id,
            led_count=int(led_count),
            direct_base=direct_base,
            effect_base=effect_base,
            has_d5_brightness=has_d5_brightness,
            firmware=bytes(firmware),
        )

    def connect(self) -> bool:
        self.connected = True
        if not IS_WIN:
            self._set_bridge("当前平台不支持 Windows SMBus 访问")
            return True
        try:
            backend = create_backend()
        except Exception as exc:  # noqa: BLE001
            self._set_bridge(f"SMBus 后端不可用: {exc}")
            return True
        try:
            modules = self._discover(backend)
        except Exception as exc:  # noqa: BLE001
            try:
                backend.close()
            except Exception:  # noqa: BLE001
                pass
            self._set_bridge(f"SMBus 访问失败: {exc}")
            return True
        if not modules:
            try:
                backend.close()
            except Exception:  # noqa: BLE001
                pass
            self._set_bridge("未检测到 ENE DRAM RGB 内存控制器")
            return True
        self._close_backend()
        self._backend = backend
        self._modules = modules
        self._mode = "real"
        self._online = True
        self._probe_data = self._build_probe_data()
        return True

    def _build_probe_data(self) -> Dict[str, Any]:
        return {
            "protocol": "ENE DRAM RGB (AMD FCH SMBus)",
            "module_count": len(self._modules),
            "led_count": sum(module.led_count for module in self._modules),
            "modules": [module.summary() for module in self._modules],
        }

    def _ensure_atexit(self) -> None:
        if not self._atexit_registered:
            atexit.register(self._on_process_exit)
            self._atexit_registered = True

    def _on_process_exit(self) -> None:
        try:
            if self._anim_active and self.mode == "real" and self._backend is not None:
                self._stop_animation(persist_hardware=True)
        except Exception:  # noqa: BLE001
            pass

    def _stop_animation(self, persist_hardware: bool = False) -> None:
        thread, stop = self._anim_thread, self._anim_stop
        state = self._anim_state
        self._anim_thread = None
        self._anim_stop = None
        self._anim_state = None
        if stop is not None:
            stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        was_active = self._anim_active
        self._anim_active = False
        if (persist_hardware and was_active and state is not None
                and self._backend is not None and self.modules_ready()):
            try:
                with smbus_mutex(timeout_ms=500):
                    self._apply_modules_hardware(
                        state["mode"], state["scaled"], state["brightness"])
            except Exception:  # noqa: BLE001
                pass

    def modules_ready(self) -> bool:
        return bool(self._modules) and self._backend is not None

    def _start_animation(self, mode: C.RGBMode, rgb: Tuple[int, int, int],
                         scaled: Tuple[int, int, int], brightness: int,
                         speed: int, direction: str,
                         wave_colors=None, led_colors=None) -> None:
        stop = threading.Event()
        state = {
            "mode": mode,
            "rgb": rgb,
            "scaled": scaled,
            "brightness": brightness,
            "speed": speed,
            "direction": direction,
            "wave_colors": list(wave_colors or []),
            "led_colors": list(led_colors or []),
            "t0": rgb_animation.ANIMATION_EPOCH,
            "stop": stop,
            "backend": self._backend,
            "modules": list(self._modules),
        }
        self._anim_state = state
        self._anim_stop = stop
        self._anim_active = True
        thread = threading.Thread(
            target=self._animation_worker, args=(state,),
            name="ene-dram-animation", daemon=True)
        self._anim_thread = thread
        thread.start()
        self._ensure_atexit()

    def _animation_worker(self, state: Dict[str, Any]) -> None:
        stop: threading.Event = state["stop"]
        backend = state["backend"]
        modules: List[EneModule] = state["modules"]
        try:
            fps = max(5, min(30, int(self.options.get("animation_fps", 25) or 25)))
        except (TypeError, ValueError):
            fps = 25
        interval = 1.0 / fps
        timer_raised = _begin_high_resolution_timer()
        try:
            while not stop.is_set():
                frame_start = time.monotonic()
                elapsed = frame_start - state["t0"]
                try:
                    with smbus_mutex(timeout_ms=150):
                        led_offset = 0
                        led_colors = state.get("led_colors") or []
                        for module in modules:
                            module_colors = led_colors
                            if led_colors:
                                module_colors = led_colors[led_offset:] + led_colors[:led_offset]
                            buf = render_animation_frame(
                                state["mode"], state["rgb"], state["brightness"],
                                module.led_count, elapsed, state["speed"], state["direction"],
                                wave_colors=state.get("wave_colors"),
                                led_colors=module_colors)
                            backend.write_color_buffer(
                                module.address, module.effect_base, buf)
                            led_offset += module.led_count
                        for module in modules:
                            backend.write_byte_register(
                                module.address, ENE_REG_APPLY, 0x01)
                except SmbusError:
                    pass
                except Exception:  # noqa: BLE001 - 后端关闭/异常时停止动画
                    break
                wait = interval - (time.monotonic() - frame_start)
                stop.wait(wait if wait > 0 else 0.005)
        finally:
            _end_high_resolution_timer(timer_raised)

    def disconnect(self) -> None:
        self._stop_animation(persist_hardware=self._anim_active)
        self._close_backend()
        super().disconnect()

    def probe(self) -> Dict[str, Any]:
        if self.mode == "real":
            return {
                "online": self._online,
                "adapter": self.name,
                "mode": self.mode,
                "hardware_id": self.descriptor.hardware_id,
                **self._probe_data,
            }
        return {
            "online": self._online,
            "adapter": self.name,
            "mode": self.mode,
            "hardware_id": self.descriptor.hardware_id,
            "protocol": "ENE DRAM RGB (bridge)",
            "led_count": self._fallback_led_count,
            **self._probe_data,
        }

    def _write_bridge(self, target: Dict[str, Any]) -> Dict[str, Any]:
        payload = {
            "device": self.descriptor.id,
            "hardware_id": self.descriptor.hardware_id,
            "protocol": "ENE DRAM RGB",
            **target,
        }
        self.write_bridge_json("ene_dram_rgb.json", payload)
        self.write_bridge_text("sync_color.txt", target.get("color", "#FFFFFF"))
        return dict(target)

    def _apply_pass(self, modules: List[EneModule], mode: int, b2: int, b3: int,
                    param: Optional[int], hw_brightness: int,
                    color_by_addr: Dict[int, bytes]) -> None:
        """把一次灯效提交同步下发给所有内存控制器（先写全部配置，再集中触发）。"""
        backend = self._backend
        if backend is None:
            raise RuntimeError("ENE SMBus 后端未连接")
        for module in modules:
            backend.write_bytes(module.address, module.effect_base,
                                color_by_addr[module.address])
        control = bytes([0x00, mode & 0xFF, b2 & 0xFF, b3 & 0xFF])
        for module in modules:
            backend.write_bytes(module.address, ENE_REG_MODE_BLOCK, control)
            backend.write_byte_register(
                module.address, ENE_REG_BRIGHTNESS, hw_brightness & 0xFF)
        for module in modules:
            backend.write_byte_register(module.address, ENE_REG_APPLY_D5, 0x01)
        if param is not None:
            for module in modules:
                backend.write_byte_register(
                    module.address, ENE_REG_EFFECT_PARAM, param & 0xFF)
        for module in modules:
            backend.write_byte_register(module.address, ENE_REG_APPLY, 0x01)

    def _apply_modules_hardware(self, mode: C.RGBMode, scaled_rgb: Tuple[int, int, int],
                                brightness: int) -> None:
        """使用控制器内置灯效（用于静态/关闭、程序退出时保持动态灯效）。"""
        backend = self._backend
        if backend is None:
            raise RuntimeError("ENE SMBus 后端未连接")
        spec = effect_spec(mode)
        color = (0, 0, 0) if mode == C.RGBMode.OFF else scaled_rgb
        color_by_addr = {
            module.address: build_color_buffer(color, module.led_count)
            for module in self._modules
        }
        if not spec["animated"]:
            self._apply_pass(
                self._modules, ENE_MODE_STATIC, 0, 0, None, 9, color_by_addr)
            return

        # 动画灯效：先写一遍静态打底，再按抓包参数逐遍提交（与 GccLite 一致）
        hw_brightness = 9
        if mode in (C.RGBMode.RAINBOW, C.RGBMode.MUSIC):
            hw_brightness = max(1, min(9, int(round(brightness * 9 / 100.0))))
        self._apply_pass(
            self._modules, ENE_MODE_STATIC, 0, 0, None, hw_brightness, color_by_addr)
        params = list(spec["params"]) or [None]
        for param in params:
            self._apply_pass(
                self._modules, int(spec["mode"]), int(spec["b2"]), int(spec["b3"]),
                param, hw_brightness, color_by_addr)

    def apply_rgb(self, target: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode != "real" or self._backend is None or not self._modules:
            self.connect()
            if self.mode != "real":
                return self._write_bridge(target)

        mode = C.RGBMode(target.get("mode", "static"))
        rgb = parse_color(target.get("color", "#FFFFFF"))
        brightness = max(0, min(100, int(target.get("brightness", 100))))
        speed = max(1, min(10, int(target.get("speed", 5) or 5)))
        direction = str(target.get("direction", "forward") or "forward")
        wave_colors = target.get("wave_colors")
        if not isinstance(wave_colors, (list, tuple)):
            wave_colors = []
        led_colors = target.get("led_colors")
        if not isinstance(led_colors, (list, tuple)):
            led_colors = []
        scaled = scale_rgb(rgb, brightness)
        spec = effect_spec(mode)

        with self._lock:
            self._stop_animation(persist_hardware=False)
            try:
                with smbus_mutex():
                    if spec["animated"]:
                        # 动态灯效由主机统一渲染：先置静态底色，再由动画线程逐帧刷新
                        color_by_addr = {
                            module.address: build_color_buffer(scaled, module.led_count)
                            for module in self._modules
                        }
                        self._apply_pass(
                            self._modules, ENE_MODE_STATIC, 0, 0, None, 9, color_by_addr)
                    else:
                        self._apply_modules_hardware(mode, scaled, brightness)
            except Exception as exc:  # noqa: BLE001
                self._online = False
                self._close_backend()
                raise RuntimeError(f"内存灯控写入失败: {exc}") from exc
            if spec["animated"] and mode != C.RGBMode.OFF:
                self._start_animation(mode, rgb, scaled, brightness, speed, direction,
                                      wave_colors=list(wave_colors),
                                      led_colors=list(led_colors))
            self._online = True
            result = {
                **target,
                "protocol": "ENE DRAM RGB (SMBus)",
                "module_count": len(self._modules),
                "led_count": sum(module.led_count for module in self._modules),
                "modules": [module.summary() for module in self._modules],
            }
            if spec["animated"] and mode != C.RGBMode.OFF:
                result["animation"] = "software-synced"
            return result

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode != "real" or self._backend is None or not self._modules:
            saved = self.read_bridge_json("ene_dram_rgb.json", {})
            return {**target, "bridge_ack": saved.get("device") == self.descriptor.id}
        states: Dict[str, Dict[str, Any]] = {}
        ok = True
        try:
            with smbus_mutex():
                for module in self._modules:
                    addr = module.address
                    try:
                        direct = self._backend.read_byte_register(addr, ENE_REG_DIRECT)
                        mode_reg = self._backend.read_byte_register(addr, ENE_REG_MODE)
                        brightness = self._backend.read_byte_register(addr, ENE_REG_BRIGHTNESS)
                        base = module.direct_base if direct else module.effect_base
                        color_head = list(self._backend.read_bytes(
                            addr, base, min(6, module.led_count * 3)))
                        states[f"0x{addr:02X}"] = {
                            "direct": int(direct),
                            "mode": int(mode_reg),
                            "brightness": int(brightness),
                            "color_head": color_head,
                        }
                    except Exception:  # noqa: BLE001
                        ok = False
        except Exception:  # noqa: BLE001
            ok = False
        return {**target, "handshake_ok": ok, "modules": states}

    def takeover_state(self, target: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if self.mode != "real" or self._backend is None or not self._modules:
            return None
        mode = C.RGBMode(target.get("mode", "static"))
        spec = effect_spec(mode)
        brightness = max(0, min(100, int(target.get("brightness", 100))))
        scaled = scale_rgb(parse_color(target.get("color", "#FFFFFF")), brightness)
        animating = bool(getattr(self, "_anim_active", False))
        if animating:
            expected_mode = ENE_MODE_STATIC
            expected_brightness = 9
        else:
            expected_mode = int(spec["mode"])
            expected_brightness = 9
            if mode in (C.RGBMode.RAINBOW, C.RGBMode.MUSIC):
                expected_brightness = max(1, min(9, int(round(brightness * 9 / 100.0))))
        compare_color = (not animating) and mode in (
            C.RGBMode.OFF, C.RGBMode.STATIC, C.RGBMode.FOLLOW)
        color = (0, 0, 0) if mode == C.RGBMode.OFF else scaled
        reasons: List[str] = []
        try:
            with smbus_mutex(timeout_ms=500):
                for module in self._modules:
                    addr = module.address
                    prefix = f"0x{addr:02X}"
                    direct = self._backend.read_byte_register(addr, ENE_REG_DIRECT)
                    mode_reg = self._backend.read_byte_register(addr, ENE_REG_MODE)
                    brightness_reg = self._backend.read_byte_register(addr, ENE_REG_BRIGHTNESS)
                    if direct:
                        reasons.append(f"{prefix} 被切换到 Direct 模式")
                    if int(mode_reg) != expected_mode:
                        reasons.append(f"{prefix} 灯效模式 {int(mode_reg)}（预期 {expected_mode}）")
                    if int(brightness_reg) != expected_brightness:
                        reasons.append(f"{prefix} 亮度档 {int(brightness_reg)}（预期 {expected_brightness}）")
                    if compare_color and not direct:
                        expected_buf = build_color_buffer(color, module.led_count)
                        count = min(6, module.led_count * 3)
                        actual = bytes(self._backend.read_bytes(
                            addr, module.effect_base, count))
                        if actual != expected_buf[:count]:
                            reasons.append(f"{prefix} 颜色被修改")
        except SmbusError as exc:
            return {"supported": True, "taken_over": True,
                    "reason": f"SMBus 被其他灯控程序占用：{exc}"}
        except Exception:  # noqa: BLE001
            return {"supported": True, "taken_over": False, "reason": ""}
        return {"supported": True, "taken_over": bool(reasons), "reason": "；".join(reasons[:4])}


ADAPTER_CLASS = EneDramAdapter
