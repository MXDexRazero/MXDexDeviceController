"""七彩虹 iGame GPU RGB 适配器（NVAPI I2C，无需内核驱动/管理员权限）。

协议来源：OpenRGB ColorfulGPUController + 本机实测握手
（PCI 10DE:2786 / 7377:1300，I2C 端口 1，地址 0x61）。
- V1（旧款）：off 7 字节 / direct 11 字节 / breathing 20 字节 / spectrum 15 字节。
- V2（RTX 40 系 Vulcan / 水神等）：仅 Direct，122 字节逐灯帧（38 颗 LED）。
握手写入 AA EF 81 02 1C 02 -> 读回 AA EF 81 ... 即确认控制器；
握手无法区分 V1/V2，按子系统 ID 判定（可在 options.protocol 强制 "v1"/"v2"）。
CRC：对 packet[:-2] 做 16 位小端累加和。
"""
from __future__ import annotations

import colorsys
import ctypes
import sys
import threading
import time
from typing import Any, Dict, Optional, Tuple

from .. import constants as C, rgb_animation
from ..models import parse_color
from .base import DeviceAdapter

NVAPI_INITIALIZE = 0x0150E828
NVAPI_ENUM_PHYSICAL_GPUS = 0xE5AC921F
NVAPI_GPU_GET_PCI_IDENTIFIERS = 0x2DDFB66E
NVAPI_I2C_WRITE_EX = 0x283AC65A
NVAPI_I2C_READ_EX = 0x4D7B0709
NVAPI_OK = 0
NV_I2C_INFO_VER3 = (3 << 16) | 64

if sys.platform == "win32":

    class NV_I2C_INFO_V3(ctypes.Structure):
        _fields_ = [
            ("version", ctypes.c_uint32),
            ("displayMask", ctypes.c_uint32),
            ("bIsDDCPort", ctypes.c_uint8),
            ("i2cDevAddress", ctypes.c_uint8),
            ("_pad1", ctypes.c_uint8 * 6),
            ("pbI2cRegAddress", ctypes.c_void_p),
            ("regAddrSize", ctypes.c_uint32),
            ("pbData", ctypes.c_void_p),
            ("cbSize", ctypes.c_uint32),
            ("i2cSpeed", ctypes.c_uint32),
            ("i2cSpeedKhz", ctypes.c_uint32),
            ("portId", ctypes.c_uint8),
            ("_pad2", ctypes.c_uint8 * 3),
            ("bIsPortIdSet", ctypes.c_uint32),
            ("_pad3", ctypes.c_uint32),
        ]

else:
    NV_I2C_INFO_V3 = None


def finalize_crc(packet: bytes) -> bytes:
    """填充 16 位小端累加和 CRC 到包尾两字节。"""
    if len(packet) < 2:
        raise ValueError("数据包长度不足")
    crc = sum(packet[:-2]) & 0xFFFF
    out = bytearray(packet)
    out[-2] = crc & 0xFF
    out[-1] = (crc >> 8) & 0xFF
    return bytes(out)


def map_speed(speed: int) -> int:
    """统一速度 1..10 -> V1 速度档 0..4。"""
    return max(0, min(C.GPU_V1_SPEED_STEPS - 1, (int(speed) - 1) // 2))


def build_off_packet() -> bytes:
    return finalize_crc(bytes([*C.GPU_V1_HEADER, C.GPU_V1_MODE_OFF, 0x00, 0x00]))


def build_direct_packet(color: str, brightness: int = 255) -> bytes:
    r, g, b = parse_color(color)
    return finalize_crc(bytes([
        *C.GPU_V1_HEADER, C.GPU_V1_MODE_DIRECT,
        brightness & 0xFF, r, g, b, 0x00, 0x00,
    ]))


def build_breathing_packet(color: str, speed: int = 5) -> bytes:
    r, g, b = parse_color(color)
    t = C.GPU_V1_BREATHING_TIMING[map_speed(speed)]
    return finalize_crc(bytes([
        *C.GPU_V1_HEADER, C.GPU_V1_MODE_BREATHING,
        r, g, b, 0x00, 0xFF, 0x78, 0x00, 0x78, 0x00,
        *t, 0x00, 0x00,
    ]))


def build_spectrum_packet(speed: int = 5, direction: str = "forward", brightness: int = 255) -> bytes:
    s = map_speed(speed)
    speed_val = 7 - s
    dir_val = 0x01 if direction == "forward" else 0x00
    return finalize_crc(bytes([
        *C.GPU_V1_HEADER, C.GPU_V1_MODE_SPECTRUM,
        0x00, 0x00, 0x68, 0x01,
        brightness & 0xFF, 0x01, speed_val, dir_val, 0x00, 0x00,
    ]))


def build_rgb_packet(target: Dict[str, Any]) -> bytes:
    mode = C.RGBMode(target["mode"])
    brightness = int(round(target.get("brightness", 100) * 255 / 100))
    if mode == C.RGBMode.OFF:
        return build_off_packet()
    if mode == C.RGBMode.STATIC:
        return build_direct_packet(target.get("color", "#FFFFFF"), brightness)
    if mode == C.RGBMode.BREATHING:
        return build_breathing_packet(target.get("color", "#FFFFFF"), target.get("speed", 5))
    if mode == C.RGBMode.CUSTOM:
        lc = target.get("led_colors")
        color = lc[0] if isinstance(lc, (list, tuple)) and lc else target.get("color", "#FFFFFF")
        return build_direct_packet(color, brightness)
    if mode in (C.RGBMode.RAINBOW, C.RGBMode.WAVE, C.RGBMode.MUSIC, C.RGBMode.FOLLOW):
        return build_spectrum_packet(
            target.get("speed", 5), target.get("direction", "forward"), brightness
        )
    raise ValueError(f"GPU V1 不支持灯效模式: {mode.value}")


def _scale_rgb(rgb: Tuple[int, int, int], brightness: int) -> Tuple[int, int, int]:
    factor = max(0, min(100, int(brightness))) / 100.0
    return tuple(max(0, min(255, int(round(c * factor)))) for c in rgb)


def _hsv_color(hue_deg: float) -> Tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb((hue_deg % 360.0) / 360.0, 1.0, 1.0)
    return int(round(r * 255)), int(round(g * 255)), int(round(b * 255))


def build_v2_direct_packet(color: str = "#FFFFFF", brightness: int = 100,
                           mode: str = "static", direction: str = "forward") -> bytes:
    """构造 V2 Direct 帧（6 字节头 + 38 颗 LED RGB + 2 字节 CRC）。

    V2 控制器只支持 Direct（逐灯常亮），其余模式映射为静态帧：
    off -> 全黑；rainbow/wave -> 逐灯彩虹渐变；其他模式 -> 目标颜色。
    亮度通过 RGB 通道缩放实现（V2 协议无独立亮度字节）。
    """
    rgb = _scale_rgb(parse_color(color), brightness)
    m = C.RGBMode(mode)
    if m == C.RGBMode.OFF:
        colors = [(0, 0, 0)] * C.GPU_V2_LED_COUNT
    elif m in (C.RGBMode.RAINBOW, C.RGBMode.WAVE):
        colors = [
            _scale_rgb(_hsv_color((1.0 - idx / C.GPU_V2_LED_COUNT if direction == "reverse"
                                   else idx / C.GPU_V2_LED_COUNT) * 360.0), brightness)
            for idx in range(C.GPU_V2_LED_COUNT)
        ]
    else:
        colors = [rgb] * C.GPU_V2_LED_COUNT
    data = bytearray(C.GPU_V2_PACKET_LEN)
    data[:C.GPU_V2_HEADER_LEN] = C.GPU_V2_HEADER
    for idx, (r, g, b) in enumerate(colors):
        off = C.GPU_V2_HEADER_LEN + idx * 3
        data[off:off + 3] = bytes((r, g, b))
    return finalize_crc(bytes(data))


def build_v2_colors_packet(colors: Any) -> bytes:
    """按逐灯颜色列表构造 V2 122 字节 Direct 帧（不足自动循环填充）。"""
    items = [tuple(int(c) & 0xFF for c in color[:3]) for color in colors] or [(0, 0, 0)]
    data = bytearray(C.GPU_V2_PACKET_LEN)
    data[:C.GPU_V2_HEADER_LEN] = C.GPU_V2_HEADER
    for idx in range(C.GPU_V2_LED_COUNT):
        r, g, b = items[idx % len(items)]
        off = C.GPU_V2_HEADER_LEN + idx * 3
        data[off:off + 3] = bytes((r, g, b))
    return finalize_crc(bytes(data))


def build_rgb_packet_v2(target: Dict[str, Any]) -> bytes:
    return build_v2_direct_packet(
        color=target.get("color", "#FFFFFF"),
        brightness=target.get("brightness", 100),
        mode=target.get("mode", "static"),
        direction=target.get("direction", "forward"),
    )


class _NvapiI2C:
    """NVAPI 底层封装，仅在 Windows 且存在 nvapi64.dll 时可用。"""

    def __init__(self):
        if NV_I2C_INFO_V3 is None or ctypes.sizeof(NV_I2C_INFO_V3) != 64:
            raise RuntimeError("NV_I2C_INFO_V3 结构体不可用")
        self.dll = ctypes.WinDLL(r"C:\Windows\System32\nvapi64.dll")
        self.dll.nvapi_QueryInterface.argtypes = [ctypes.c_uint32]
        self.dll.nvapi_QueryInterface.restype = ctypes.c_void_p

        def fn(fid, args):
            addr = self.dll.nvapi_QueryInterface(fid)
            if not addr:
                raise RuntimeError(f"nvapi_QueryInterface 失败: 0x{fid:08X}")
            return ctypes.WINFUNCTYPE(ctypes.c_int32, *args)(addr)

        self.init = fn(NVAPI_INITIALIZE, [])
        self.enum = fn(NVAPI_ENUM_PHYSICAL_GPUS,
                       [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32)])
        self.pci_ids = fn(NVAPI_GPU_GET_PCI_IDENTIFIERS, [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ])
        self.i2c_write = fn(NVAPI_I2C_WRITE_EX, [
            ctypes.c_void_p, ctypes.POINTER(NV_I2C_INFO_V3), ctypes.POINTER(ctypes.c_uint32),
        ])
        self.i2c_read = fn(NVAPI_I2C_READ_EX, [
            ctypes.c_void_p, ctypes.POINTER(NV_I2C_INFO_V3), ctypes.POINTER(ctypes.c_uint32),
        ])
        ret = self.init()
        if ret != NVAPI_OK:
            raise RuntimeError(f"NvAPI_Initialize 失败: {ret}")
        handles = (ctypes.c_void_p * 64)()
        count = ctypes.c_uint32(0)
        ret = self.enum(handles, ctypes.byref(count))
        if ret != NVAPI_OK or count.value == 0:
            raise RuntimeError(f"未发现 NVIDIA GPU: {ret}")
        self.handle = handles[0]
        dev, subsys, rev, ext = (ctypes.c_uint32() for _ in range(4))
        self.pci_ids(self.handle, ctypes.byref(dev), ctypes.byref(subsys),
                     ctypes.byref(rev), ctypes.byref(ext))
        self.vendor_id = dev.value & 0xFFFF
        self.dev_id = (dev.value >> 16) & 0xFFFF
        self.subsys = subsys.value
        self.unknown = ctypes.c_uint32(0)

    def _info(self, buf, size: int, is_read: bool = False):
        info = NV_I2C_INFO_V3()
        info.version = NV_I2C_INFO_VER3
        info.i2cDevAddress = C.GPU_V1_I2C_ADDR << 1
        info.pbData = ctypes.cast(buf, ctypes.c_void_p)
        info.cbSize = size
        info.i2cSpeed = 0xFFFF
        info.portId = C.GPU_V1_I2C_PORT
        info.bIsPortIdSet = 1
        api = self.i2c_read if is_read else self.i2c_write
        ret = api(self.handle, ctypes.byref(info), ctypes.byref(self.unknown))
        return ret, info.cbSize

    def handshake(self) -> Tuple[bool, bytes]:
        pkt = (ctypes.c_uint8 * len(C.GPU_V1_HANDSHAKE))(*C.GPU_V1_HANDSHAKE)
        wret, _ = self._info(pkt, len(pkt))
        if wret != NVAPI_OK:
            return False, b""
        buf = (ctypes.c_uint8 * 64)()
        rret, size = self._info(buf, 64, is_read=True)
        data = bytes(buf[:size])
        return rret == NVAPI_OK and data[:3] == b"\xAA\xEF\x81", data

    def write_packet(self, packet: bytes) -> bytes:
        out = finalize_crc(packet)
        buf = (ctypes.c_uint8 * len(out))(*out)
        ret, _ = self._info(buf, len(out))
        if ret != NVAPI_OK:
            raise RuntimeError(f"GPU I2C 写入失败: {ret}")
        return out


class ColorfulV1GpuAdapter(DeviceAdapter):
    """七彩虹显卡灯控（自动识别 V1/V2 协议）；原生 NVAPI 不可用时降级为桥接文件模式。"""

    name = "colorful_gpu_v1"
    capabilities = ("rgb",)

    def __init__(self, descriptor, options=None):
        super().__init__(descriptor, options)
        self._nvapi: Optional[_NvapiI2C] = None
        self._last_packet: bytes = b""
        self._protocol = "v1"
        self._lock = threading.RLock()
        self._probe_data: Dict[str, Any] = {}
        self._v2_target: Optional[Dict[str, Any]] = None
        self._v2_thread: Optional[threading.Thread] = None
        self._v2_stop: Optional[threading.Event] = None

    def _select_protocol(self) -> str:
        """options.protocol 可强制 v1/v2/auto；auto 按子系统 ID 判定（握手无法区分）。"""
        forced = str(self.options.get("protocol", "auto")).strip().lower()
        if forced in ("v1", "v2"):
            return forced
        if self._nvapi is not None and self._nvapi.subsys in C.GPU_V2_SUBSYSTEMS:
            return "v2"
        return "v1"

    def connect(self) -> bool:
        try:
            self._nvapi = _NvapiI2C()
            ok, data = (False, b"")
            for attempt in range(3):
                ok, data = self._nvapi.handshake()
                if ok:
                    break
                if attempt < 2:
                    time.sleep(0.15)
            if not ok:
                raise RuntimeError("GPU 握手未通过（可能被 iGameCenter 占用或控制器休眠）")
            self._mode = "real"
            self.connected = True
            self._protocol = self._select_protocol()
            protocol = self._protocol.upper()
            self._probe_data = {
                "pci": f"dev=0x{getattr(self._nvapi, 'dev_id', 0):04X} / "
                       f"subven:subdev={self._nvapi.subsys & 0xFFFF:04X}:{self._nvapi.subsys >> 16:04X}",
                "handshake": data[:8].hex(" ").upper(),
                "protocol": protocol,
                "controller": (f"Colorful GPU {protocol} (0x61, 122B direct)"
                               if self._protocol == "v2" else f"Colorful GPU {protocol} (0x61)"),
            }
            return True
        except Exception as exc:  # noqa: BLE001 - 降级到桥接模式
            self._nvapi = None
            self._mode = "bridge"
            self._probe_data = {
                "bridge": str(self.bridge_dir / "gpu_color.txt"),
                "note": (f"NVAPI 不可用，转桥接模式: {exc}；"
                         "若已退出 iGame Center 仍握手失败，请完全关机并拔掉电源线约 10 秒后再开机，"
                         "让显卡灯控控制器断电复位"),
            }
            self.connected = True
            return True

    def _probe_protocol(self) -> str:
        """探测协议：优先 options 强制值 / 已连接 NVAPI 子系统，桥接时按硬件 ID 的 SUBSYS 判定。"""
        forced = str(self.options.get("protocol", "auto")).strip().lower()
        if forced in ("v1", "v2"):
            return forced
        if self._nvapi is not None:
            return "v2" if self._nvapi.subsys in C.GPU_V2_SUBSYSTEMS else "v1"
        hwid = str(self.descriptor.hardware_id or "").upper()
        for subsys in C.GPU_V2_SUBSYSTEMS:
            if f"SUBSYS_{subsys:08X}" in hwid:
                return "v2"
        return getattr(self, "_protocol", "v1")

    def probe(self) -> Dict[str, Any]:
        led_count = (C.GPU_V2_LED_COUNT if self._probe_protocol() == "v2"
                     else int(self.options.get("led_count", 1) or 1))
        return {"online": self.connected, "adapter": self.name, "mode": self.mode,
                "led_count": led_count, **self._probe_data}

    def _ensure_session(self) -> None:
        """写灯效前确认 I2C 会话可用；握手失败时重建 NVAPI 会话一次。"""
        if self._nvapi is None:
            raise RuntimeError("GPU 灯控会话未初始化")
        ok = False
        try:
            ok, _ = self._nvapi.handshake()
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            time.sleep(0.05)
            try:
                ok, _ = self._nvapi.handshake()
            except Exception:  # noqa: BLE001
                ok = False
        if ok:
            return
        nvapi = _NvapiI2C()
        ok, _ = nvapi.handshake()
        if not ok:
            raise RuntimeError("GPU 灯控握手失败（可能被 iGameCenter 等程序占用）")
        self._nvapi = nvapi
        self._protocol = self._select_protocol()

    def _write_v2_target_locked(self, target: Dict[str, Any]) -> None:
        """按共享时钟渲染并写入一帧 V2 Direct 数据（调用方需持有 self._lock）。"""
        if self._nvapi is None:
            raise RuntimeError("GPU 灯控会话未初始化")
        mode = C.RGBMode(target.get("mode", "static"))
        color = (0, 0, 0) if mode == C.RGBMode.OFF else parse_color(
            target.get("color", "#FFFFFF"))
        brightness = max(0, min(100, int(target.get("brightness", 100))))
        speed = max(1, min(10, int(target.get("speed", 5) or 5)))
        direction = str(target.get("direction", "forward") or "forward")
        colors = rgb_animation.render_colors(
            mode, color, brightness, C.GPU_V2_LED_COUNT,
            rgb_animation.animation_elapsed(), speed, direction,
            wave_colors=target.get("wave_colors"),
            led_colors=target.get("led_colors"))
        packet = build_v2_colors_packet(colors)
        self._last_packet = self._nvapi.write_packet(packet)

    def _start_v2_stream(self) -> None:
        if self._protocol != "v2":
            return
        if self._v2_thread is not None and self._v2_thread.is_alive():
            return
        stop = threading.Event()
        self._v2_stop = stop
        thread = threading.Thread(target=self._v2_stream_worker, args=(stop,),
                                  name="gpu-v2-stream", daemon=True)
        self._v2_thread = thread
        thread.start()

    def _v2_stream_worker(self, stop: threading.Event) -> None:
        # V2 控制器需要持续收到 Direct 帧才会保持点亮（只写一次会熄灭）；
        # 按 iGame Center 相近的 30fps 刷新，写入失败时指数退避，避免总线无响应时高频重试
        interval = 1.0 / 30.0
        raised = rgb_animation.begin_high_resolution_timer()
        try:
            failures = 0
            while not stop.is_set():
                frame_start = time.monotonic()
                try:
                    with self._lock:
                        if self._nvapi is None or self._v2_target is None:
                            break
                        self._write_v2_target_locked(self._v2_target)
                        self._online = True
                    failures = 0
                    wait = interval - (time.monotonic() - frame_start)
                    stop.wait(wait if wait > 0 else 0.005)
                except Exception:  # noqa: BLE001
                    with self._lock:
                        self._online = False
                    failures += 1
                    backoff = min(1.0, 0.08 * (2 ** min(failures, 4)))
                    stop.wait(backoff)
        finally:
            rgb_animation.end_high_resolution_timer(raised)

    def _stop_v2_stream(self) -> None:
        thread, stop = self._v2_thread, self._v2_stop
        self._v2_thread = None
        self._v2_stop = None
        self._v2_target = None
        if stop is not None:
            stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def apply_rgb(self, target: Dict[str, Any]) -> Dict[str, Any]:
        if self._nvapi is None and self.mode != "real":
            # 之前握手失败降级为 bridge 时，应用灯光再尝试恢复真实 NVAPI 会话
            self.connect()
        with self._lock:
            if self._nvapi is not None:
                self._ensure_session()
                if self._protocol == "v2":
                    self._v2_target = dict(target)
                    self._write_v2_target_locked(target)
                    self._start_v2_stream()
                    return {**target, "protocol": "V2", "animation": "software-synced"}
                packet = build_rgb_packet(target)
                self._last_packet = self._nvapi.write_packet(packet)
                return {**target, "protocol": self._protocol.upper()}
            packet = build_rgb_packet(target)
            self._last_packet = packet
            self.write_bridge_text("gpu_color.txt", target.get("color", "#FFFFFF"))
            self.write_bridge_json("gpu_rgb.json", {
                "device": self.descriptor.id,
                "mode": target["mode"],
                "color": target.get("color"),
                "brightness": target.get("brightness"),
                "speed": target.get("speed"),
                "direction": target.get("direction"),
                "last_packet": packet.hex(" ").upper(),
            })
            return dict(target)

    def disconnect(self) -> None:
        self._stop_v2_stream()
        super().disconnect()

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            if self._nvapi is not None:
                if self._protocol == "v2":
                    # V2 控制器收到握手/查询包后 Direct 灯效会被清空，回读改用缓存握手信息
                    return {**target, "handshake_ok": True, "protocol": "V2",
                            "controller_reply": str(getattr(self, "_probe_data", {}).get("handshake", ""))}
                ok, data = self._nvapi.handshake()
                return {**target, "handshake_ok": ok, "protocol": self._protocol.upper(),
                        "controller_reply": data[:8].hex(" ").upper()}
            return dict(target)

    def takeover_state(self, target: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        with self._lock:
            if self._nvapi is None:
                return None
            if self._protocol == "v2":
                # V2 握手会打断/清空 Direct 灯效，改由进程规则监测接管
                return None
            try:
                ok, _ = self._nvapi.handshake()
            except Exception as exc:  # noqa: BLE001
                return {"supported": True, "taken_over": True,
                        "reason": f"显卡灯控通信失败：{exc}"}
            if not ok:
                # 瞬时 I2C 抖动重试一次，避免误报接管
                time.sleep(0.05)
                try:
                    ok, _ = self._nvapi.handshake()
                except Exception:  # noqa: BLE001
                    ok = False
            if not ok:
                return {"supported": True, "taken_over": True,
                        "reason": "显卡灯控握手失败（可能被 iGameCenter 等程序占用）"}
            return {"supported": True, "taken_over": False, "reason": ""}

    def reclaim_control(self) -> None:
        """重新初始化 NVAPI I2C 会话并握手，用于结束占用后拿回 GPU 灯光控制权。"""
        self._stop_v2_stream()
        with self._lock:
            try:
                nvapi = _NvapiI2C()
                ok, data = nvapi.handshake()
                if not ok:
                    raise RuntimeError(
                        "GPU 灯控握手失败（可能仍被 iGameCenter 等程序占用；"
                        "若已停止占用仍失败，请完全关机并拔掉电源线约 10 秒后再开机，"
                        "让显卡灯控控制器断电复位）")
                self._nvapi = nvapi
                self._protocol = self._select_protocol()
                self._mode = "real"
                self.connected = True
                protocol = self._protocol.upper()
                dev_id = getattr(nvapi, "dev_id", 0)
                subsys = getattr(nvapi, "subsys", 0)
                if not isinstance(dev_id, int):
                    dev_id = 0
                if not isinstance(subsys, int):
                    subsys = 0
                self._probe_data = {
                    "pci": f"dev=0x{dev_id:04X} / "
                           f"subven:subdev={subsys & 0xFFFF:04X}:{subsys >> 16:04X}",
                    "handshake": data[:8].hex(" ").upper() if isinstance(data, (bytes, bytearray)) else "",
                    "protocol": protocol,
                    "controller": (f"Colorful GPU {protocol} (0x61, 122B direct)"
                                   if self._protocol == "v2" else f"Colorful GPU {protocol} (0x61)"),
                }
            except Exception:
                self._nvapi = None
                self._mode = "bridge"
                raise


ADAPTER_CLASS = ColorfulV1GpuAdapter
