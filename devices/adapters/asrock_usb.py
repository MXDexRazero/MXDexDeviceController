"""华擎主板 USB HID 灯控适配器（ASRock Polychrome USB，VID 26CE / PID 01A2）。

本机 B650E PG Riptide WiFi 并未使用传统 SMBus 0x6A 灯控芯片，而是通过
USB HID "LED Controller"（26CE:01A2）暴露 8 个灯区通道：
  0=RGB LED 1 Header, 1=RGB LED 2 Header, 2=Addressable Header 1,
  3=Addressable Header 2, 4=PCH/芯片组, 5=IO Cover, 6=PCB, 7=Addressable Header 3/Audio
协议来源：OpenRGB ASRockPolychromeUSBController（公开实现）：
  - 65 字节输出/输入报告（report ID 0）
  - 0x14 读配置头（LED 数量 / RGSWAP / 可用灯区掩码）
  - 0x11 读灯区配置
  - 0x10 写灯区：byte1=0x10, byte3=zone, byte4=mode, byte5..7=G/R/B, byte8=speed,
    byte9=0xFF, byte16=allzone
  - 0x12 提交保存
本适配器直接写 USB HID（real 模式），找不到设备时退回 bridge 桥接文件模式。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .. import constants as C
from ..models import parse_color
from . import _hid
from .base import DeviceAdapter

ASROCK_VID = 0x26CE
ASROCK_PID = 0x01A2

# 控制器灯区编号
ZONE_RGB1 = 0
ZONE_RGB2 = 1
ZONE_ARGB1 = 2
ZONE_ARGB2 = 3
ZONE_PCH = 4
ZONE_IOCOVER = 5
ZONE_PCB = 6
ZONE_ARGB3_AUDIO = 7

ZONE_NAMES = {
    ZONE_RGB1: "RGB LED Header 1",
    ZONE_RGB2: "RGB LED Header 2",
    ZONE_ARGB1: "Addressable Header 1",
    ZONE_ARGB2: "Addressable Header 2",
    ZONE_PCH: "PCH / Chipset",
    ZONE_IOCOVER: "IO Cover",
    ZONE_PCB: "PCB",
    ZONE_ARGB3_AUDIO: "Addressable Header 3 / Audio",
}

# 灯效模式字节（与 OpenRGB / Polychrome USB 一致）
MODE_OFF = 0x00
MODE_STATIC = 0x01
MODE_BREATHING = 0x02
MODE_STROBE = 0x03
MODE_SPECTRUM = 0x04
MODE_RANDOM = 0x05
MODE_MUSIC = 0x06
MODE_WAVE = 0x07
MODE_RAINBOW = 0x0E
MODE_DIRECT = 0x0F

SPEED_MIN = 0xFF      # 最慢
SPEED_DEFAULT = 0xE0
SPEED_MAX = 0x00      # 最快

REPORT_LEN = 65
ZONE_MAX = 8


def speed_to_byte(speed: int) -> int:
    """把 1..10 档速度映射到 Polychrome USB 速度字节（0xFF 慢 -> 0x00 快）。"""
    s = max(C.RGB_SPEED_MIN, min(C.RGB_SPEED_MAX, int(speed)))
    return int(round(SPEED_MAX + (SPEED_MIN - SPEED_MAX) * (C.RGB_SPEED_MAX - s) / 9.0))


def map_mode(target: Dict[str, Any]) -> Tuple[int, Tuple[int, int, int]]:
    """把统一 RGB 模式映射为 Polychrome USB (mode_byte, 颜色)。"""
    m = C.RGBMode(target.get("mode", "static"))
    rgb = parse_color(target.get("color", "#FFFFFF"))
    if m == C.RGBMode.OFF:
        return MODE_OFF, (0, 0, 0)
    if m == C.RGBMode.STATIC:
        return MODE_STATIC, rgb
    if m == C.RGBMode.BREATHING:
        return MODE_BREATHING, rgb
    if m == C.RGBMode.RAINBOW:
        return MODE_RAINBOW, rgb
    if m == C.RGBMode.WAVE:
        wc = target.get("wave_colors")
        if isinstance(wc, (list, tuple)) and wc:
            try:
                rgb = parse_color(wc[0])
            except ValueError:
                pass
        return MODE_WAVE, rgb
    if m == C.RGBMode.MUSIC:
        return MODE_MUSIC, rgb
    if m == C.RGBMode.CUSTOM:
        lc = target.get("led_colors")
        if isinstance(lc, (list, tuple)) and lc:
            try:
                rgb = parse_color(lc[0])
            except ValueError:
                pass
        return MODE_STATIC, rgb
    # FOLLOW 无原生模式，退化为常亮
    return MODE_STATIC, rgb


def build_zone_packet(
    zone: int,
    mode_byte: int,
    speed_byte: int,
    rgb: Tuple[int, int, int],
    rgswap: bool = False,
) -> bytes:
    """构造 65 字节 SET_ZONE 报告（含 report ID 0）。"""
    pkt = bytearray(REPORT_LEN)
    pkt[1] = 0x10
    pkt[3] = int(zone) & 0xFF
    pkt[4] = int(mode_byte) & 0xFF
    r, g, b = (int(c) & 0xFF for c in rgb)
    if rgswap:
        pkt[5], pkt[6] = r, g
    else:
        pkt[5], pkt[6] = g, r
    pkt[7] = b
    pkt[8] = int(speed_byte) & 0xFF
    pkt[9] = 0xFF
    pkt[16] = 0x00
    return bytes(pkt)


def build_header_request(cfg_id: int) -> bytes:
    pkt = bytearray(REPORT_LEN)
    pkt[1] = 0x14
    pkt[3] = int(cfg_id) & 0xFF
    return bytes(pkt)


def build_zone_request(zone: int) -> bytes:
    pkt = bytearray(REPORT_LEN)
    pkt[1] = 0x11
    pkt[3] = int(zone) & 0xFF
    return bytes(pkt)


def build_commit_packet() -> bytes:
    pkt = bytearray(REPORT_LEN)
    pkt[1] = 0x12
    return bytes(pkt)


class _AsrockUsbController:
    """共享的 26CE:01A2 HID 控制器会话（多设备条目复用）。"""

    def __init__(self, info: Dict[str, Any]):
        self.info = dict(info)
        self.path = info["path"]
        self.handle: Optional[int] = None
        self.led_counts: List[int] = [0] * ZONE_MAX
        self.lock = threading.RLock()

    def open(self) -> None:
        with self.lock:
            if self.handle is not None:
                return
            self.handle = _hid.open_hid(self.path, overlapped=True)
            try:
                self._read_tables()
            except Exception:
                self.close()
                raise

    def close(self) -> None:
        with self.lock:
            _hid.close_hid(self.handle)
            self.handle = None

    def _transact(self, packet: bytes, expect_echo: Optional[int] = None) -> Optional[bytes]:
        with self.lock:
            if self.handle is None:
                self.open()
            _hid.drain_hid_input(self.handle, REPORT_LEN, max_frames=4, overlapped=True)
            if not _hid.hid_write(self.handle, packet, timeout_ms=500, overlapped=True):
                return None
            frame = _hid.hid_read(self.handle, REPORT_LEN, timeout_ms=500, overlapped=True)
            if frame is None or len(frame) < REPORT_LEN:
                return None
            if frame[0] != 0x00:
                return None
            if expect_echo is not None and frame[4] != (expect_echo & 0xFF):
                return None
            return frame

    def _read_tables(self) -> None:
        frame = self._transact(build_header_request(0x02), expect_echo=0x02)
        if frame is None:
            raise RuntimeError("读取 LED 数量表失败")
        self.led_counts = [int(b) for b in frame[5:5 + ZONE_MAX]]
        frame = self._transact(build_header_request(0x03), expect_echo=0x03)
        if frame is None:
            raise RuntimeError("读取 RGSWAP 表失败")
        self.rgswap_mask = int(frame[5])
        frame = self._transact(build_header_request(0x01), expect_echo=0x01)
        if frame is None:
            raise RuntimeError("读取可用灯区掩码失败")
        self.avail_mask = int(frame[5])

    def available_zones(self) -> List[int]:
        return [
            z for z in range(ZONE_MAX)
            if (self.avail_mask >> z) & 1 and self.led_counts[z] > 0
        ]

    def rgswap(self, zone: int) -> bool:
        return bool((self.rgswap_mask >> int(zone)) & 1)

    def write_zone(self, zone: int, mode_byte: int, speed_byte: int,
                   rgb: Tuple[int, int, int]) -> bool:
        pkt = build_zone_packet(zone, mode_byte, speed_byte, rgb, self.rgswap(zone))
        frame = self._transact(pkt)
        return frame is not None

    def read_zone_state(self, zone: int) -> Optional[Dict[str, Any]]:
        frame = self._transact(build_zone_request(zone), expect_echo=zone)
        if frame is None:
            return None
        return {
            "zone": int(zone),
            "mode": int(frame[5]),
            "rgb": tuple(int(b) for b in frame[6:9]),
            "speed": int(frame[9]),
        }

    def commit(self) -> bool:
        return self._transact(build_commit_packet()) is not None


_CTRL_LOCK = threading.Lock()
_CTRL_CACHE: Dict[Tuple[int, int], _AsrockUsbController] = {}


def get_controller(vid: int = ASROCK_VID, pid: int = ASROCK_PID) -> Optional[_AsrockUsbController]:
    """按 VID/PID 查找并打开共享的华擎 USB 灯控控制器；不可用时返回 None。"""
    key = (int(vid), int(pid))
    with _CTRL_LOCK:
        ctrl = _CTRL_CACHE.get(key)
        if ctrl is not None and ctrl.handle is not None:
            return ctrl
        info = _hid.find_hid(vid=key[0], pid=key[1])
        if info is None:
            return None
        ctrl = _AsrockUsbController(info)
        try:
            ctrl.open()
        except Exception:  # noqa: BLE001 - HID 不可用时回退 bridge
            return None
        _CTRL_CACHE[key] = ctrl
        return ctrl


def invalidate_controller(vid: int = ASROCK_VID, pid: int = ASROCK_PID) -> None:
    key = (int(vid), int(pid))
    with _CTRL_LOCK:
        ctrl = _CTRL_CACHE.pop(key, None)
    if ctrl is not None:
        ctrl.close()


class AsrockPolychromeUsbAdapter(DeviceAdapter):
    name = "asrock_polychrome_usb"
    capabilities = ("rgb",)

    def __init__(self, descriptor, options=None):
        super().__init__(descriptor, options)
        self.header = self.options.get("header", "ADDR_LED1")
        self.led_count = int(self.options.get("led_count", 12))
        self._vid = int(self.options.get("vid", ASROCK_VID))
        self._pid = int(self.options.get("pid", ASROCK_PID))
        zones = self.options.get("zones")
        if isinstance(zones, (list, tuple)):
            self.zones: Optional[List[int]] = [int(z) for z in zones]
        elif self.options.get("zone") is not None:
            self.zones = [int(self.options["zone"])]
        else:
            self.zones = None
        self._ctrl: Optional[_AsrockUsbController] = None
        self._online = False
        self._probe_data: Dict[str, Any] = {}
        self._lock = threading.RLock()

    def _active_zones(self, ctrl: _AsrockUsbController) -> List[int]:
        if self.zones:
            return [z for z in self.zones if 0 <= z < ZONE_MAX]
        return ctrl.available_zones()

    def _mark_real(self, ctrl: _AsrockUsbController, zones: List[int]) -> None:
        self._ctrl = ctrl
        self._mode = "real"
        self.connected = True
        self._online = True
        self._probe_data = {
            "controller": "ASRock Polychrome USB (26CE:01A2)",
            "zones": zones,
            "zone_names": [ZONE_NAMES.get(z, str(z)) for z in zones],
            "led_counts": [ctrl.led_counts[z] for z in zones],
            "available_zones": ctrl.available_zones(),
        }

    def connect(self) -> bool:
        ctrl = get_controller(self._vid, self._pid)
        if ctrl is not None:
            zones = self._active_zones(ctrl)
            if zones:
                self._mark_real(ctrl, zones)
                return True
            self._probe_data = {"note": "设备存在但配置灯区不可用，转桥接模式"}
        else:
            self._probe_data = {"note": "未找到华擎 USB HID 灯控 (26CE:01A2)，转桥接模式"}
        self._ctrl = None
        self._mode = "bridge"
        self.connected = True
        self._online = True
        self._probe_data = {
            "controller": "ASRock Polychrome USB (bridge)",
            "zone": self.zones[0] if self.zones else None,
            "consumer": "SignalRGB / ASRock Polychrome SYNC",
            **self._probe_data,
        }
        return True

    def probe(self) -> Dict[str, Any]:
        if self.mode == "real":
            get_controller(self._vid, self._pid)
            return {
                "online": self._online,
                "adapter": self.name,
                "mode": self.mode,
                "header": self.header,
                "led_count": self.led_count,
                **self._probe_data,
            }
        return {
            "online": self._online,
            "adapter": self.name,
            "mode": self.mode,
            "header": self.header,
            "led_count": self.led_count,
            **self._probe_data,
        }

    def _write_bridge(self, target: Dict[str, Any]) -> Dict[str, Any]:
        payload = {
            "device": self.descriptor.id,
            "header": self.header,
            "leds": target.get("led_count", self.led_count),
            **target,
        }
        self.write_bridge_json("asrock_rgb.json", payload)
        self.write_bridge_text("sync_color.txt", target.get("color", "#FFFFFF"))
        return dict(target)

    def _write_native(self, ctrl: _AsrockUsbController, zones: List[int],
                      target: Dict[str, Any]) -> Tuple[int, Tuple[int, int, int], int]:
        mode_byte, base_rgb = map_mode(target)
        scaled = _hid.scale_rgb(base_rgb, target.get("brightness", 100))
        speed_byte = speed_to_byte(target.get("speed", 5))
        if mode_byte in (MODE_OFF, MODE_STATIC):
            speed_byte = SPEED_DEFAULT
        for z in zones:
            if not ctrl.write_zone(z, mode_byte, speed_byte, scaled):
                raise RuntimeError(f"华擎 USB 灯区 {z} 写入失败")
        return mode_byte, scaled, speed_byte

    def apply_rgb(self, target: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            ctrl = self._ctrl
            if ctrl is None or self.mode != "real":
                ctrl = get_controller(self._vid, self._pid)
                if ctrl is None:
                    self._ctrl = None
                    self._mode = "bridge"
                    return self._write_bridge(target)
                zones = self._active_zones(ctrl)
                if not zones:
                    self._ctrl = None
                    self._mode = "bridge"
                    return self._write_bridge(target)
                self._mark_real(ctrl, zones)
            ctrl = self._ctrl
            if ctrl is None:
                return self._write_bridge(target)
            zones = self._active_zones(ctrl)
            try:
                # 华擎 Polychrome USB 控制器每次写入都会触发保存/刷新，
                # 逐帧刷写会闪烁，动态灯效改用控制器原生模式单次写入。
                mode_byte, rgb, _ = self._write_native(ctrl, zones, target)
            except Exception:
                self._online = False
                invalidate_controller(self._vid, self._pid)
                self._ctrl = None
                raise
            self._online = True
            return {
                **target,
                "zones": zones,
                "zone_mode": mode_byte,
                "zone_rgb": list(rgb),
                "protocol": "ASRock Polychrome USB HID",
            }

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        if self._ctrl is None or self.mode != "real":
            saved = self.read_bridge_json("asrock_rgb.json", {})
            return {**target, "bridge_ack": saved.get("device") == self.descriptor.id}
        ctrl = self._ctrl
        states: Dict[int, Dict[str, Any]] = {}
        ok = True
        for z in self._active_zones(ctrl):
            st = ctrl.read_zone_state(z)
            if st is None:
                ok = False
                continue
            states[z] = st
        return {**target, "handshake_ok": ok, "zone_states": states}

    def takeover_state(self, target: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if self.mode != "real" or self._ctrl is None or not self._online:
            return None
        ctrl = self._ctrl
        mode_byte = map_mode(target)[0]
        reasons: List[str] = []
        for z in self._active_zones(ctrl):
            try:
                state = ctrl.read_zone_state(z)
            except Exception:  # noqa: BLE001
                state = None
            if state is None:
                reasons.append(f"灯区 {z} 无响应（可能被其他程序占用）")
                continue
            actual_mode = int(state.get("mode", -1))
            if actual_mode != mode_byte:
                reasons.append(f"灯区 {z} 模式 {actual_mode}（预期 {mode_byte}）")
        return {"supported": True, "taken_over": bool(reasons), "reason": "；".join(reasons[:4])}


ADAPTER_CLASS = AsrockPolychromeUsbAdapter
