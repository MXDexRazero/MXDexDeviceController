"""Monka K100 / Sinowealth 258A:010C 键盘灯控适配器（HID Feature 报告直控）。

协议来源：OpenRGB Sinowealth10c + DeetsRGB 协议文档 + 本机实测：
- 使用 HID 集合 VID=258A PID=010C，Usage Page=0xFF00 Usage=0x0001，Feature 报告 520 字节（报告 ID 6）
- 请求格式：`06 CMD 00 00 01 00 L0 L1 <data...>`，CMD|0x80 为读；读流程为
  SET_FEATURE 请求 -> 等待 60ms -> GET_FEATURE(520) 读取回显
- 0x04/0x84：128 字节配置块（0x7E-0x7F 固定标记 5A A5；0x09 灯效类型；0x0A 当前灯效 id；
  效果表从 0x3A 起，每项 2 字节 [亮度 0-9][速度<<4 | 颜色槽]）
- 0x0A/0x8A：512 字节颜色表（24 块 × 21 字节 = 每灯效 7 个 RGB 槽，块号=灯效 id）
- 效果 id：0=关闭，1=常亮(Solid)，2=呼吸；K100 出厂彩虹灯效 id 为 6（已实测）
注意：慢速/逐键 0x08 实时流会阻塞键盘扫描导致按键卡顿/丢键，本适配器默认不使用流式帧，
只通过配置块写硬件内置灯效（常亮/呼吸/关闭/彩虹），无常驻保活线程、不影响打字。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional, Tuple

from .. import constants as C
from ..models import parse_color
from . import _hid
from .base import DeviceAdapter

SINOWEALTH_VID = 0x258A
SINOWEALTH_PID = 0x010C

REPORT_ID = 0x06
REPORT_LEN = 520
CFG_LEN = 0x80
CT_LEN = 0x200
PALETTE_STRIDE = 21
MARKER = b"\x5A\xA5"

CMD_CONFIG = 0x04
CMD_COLOR_TABLE = 0x0A

EFFECT_OFF = 0
EFFECT_SOLID = 1
EFFECT_BREATHING = 2
EFFECT_RAINBOW = 6  # Monka K100 出厂默认彩虹灯效 id

# 配置块中的效果表偏移（按 DeetsRGB 逆向表，Solid=0x3A 已在本机验证）
EFFECT_ENTRY_OFFSETS = {
    1: 0x3A, 2: 0x3C, 3: 0x3E, 4: 0x40, 5: 0x42,
    7: 0x46, 8: 0x48, 10: 0x4C, 11: 0x4E, 12: 0x50, 13: 0x52,
    15: 0x54, 16: 0x58, 17: 0x5A,
}
SOLID_ENTRY = EFFECT_ENTRY_OFFSETS[EFFECT_SOLID]
BREATHING_ENTRY = EFFECT_ENTRY_OFFSETS[EFFECT_BREATHING]

OFF_LIGHT_TYPE = 0x09
OFF_EFFECT = 0x0A
COLOR_BLOCK_SOLID = EFFECT_SOLID * PALETTE_STRIDE
COLOR_BLOCK_BREATHING = EFFECT_BREATHING * PALETTE_STRIDE


def build_command_packet(cmd: int, length: int, data: bytes = b"") -> bytes:
    """构造 520 字节 Feature 报告包（含 report ID 6）。"""
    pkt = bytearray(REPORT_LEN)
    pkt[0] = REPORT_ID
    pkt[1] = int(cmd) & 0xFF
    pkt[4] = 0x01
    pkt[6] = int(length) & 0xFF
    pkt[7] = (int(length) >> 8) & 0xFF
    pkt[8:8 + len(data)] = bytes(data)
    return bytes(pkt)


def brightness_to_level(brightness: int) -> int:
    """统一 0..100% 亮度 -> 键盘固件 0..9 档。"""
    b = max(C.RGB_BRIGHTNESS_MIN, min(C.RGB_BRIGHTNESS_MAX, int(brightness)))
    return max(0, min(9, int(round(b * 9 / 100.0))))


def speed_to_level(speed: int) -> int:
    """统一 1..10 档速度 -> 键盘固件 0..4 档（0 最慢，4 最快）。"""
    s = max(C.RGB_SPEED_MIN, min(C.RGB_SPEED_MAX, int(speed)))
    return max(0, min(4, int(round((s - 1) * 4 / 9.0))))


def patch_config_for_target(
    cfg: bytes, ct: bytes, target: Dict[str, Any]
) -> Tuple[bytes, Optional[bytes], Dict[str, Any]]:
    """按目标灯效生成新的 (config_block, color_table_or_None, meta)。

    仅修改必要字段，保留配置块中其他设置（轮询率/宏/键位等）与 5A A5 标记。
    """
    if len(cfg) < CFG_LEN or len(ct) < CT_LEN:
        raise ValueError("K100 配置块/颜色表长度不足")
    new_cfg = bytearray(cfg)
    new_ct: Optional[bytearray] = None
    mode = C.RGBMode(target.get("mode", "static"))
    r, g, b = parse_color(target.get("color", "#FFFFFF"))
    if mode == C.RGBMode.CUSTOM:
        lc = target.get("led_colors")
        if isinstance(lc, (list, tuple)) and lc:
            try:
                r, g, b = parse_color(lc[0])
            except ValueError:
                pass
    bval = brightness_to_level(target.get("brightness", 100))
    sval = speed_to_level(target.get("speed", 5))

    if mode == C.RGBMode.OFF:
        effect = EFFECT_OFF
        new_cfg[OFF_LIGHT_TYPE] = 0
        new_cfg[OFF_EFFECT] = EFFECT_OFF
        name = "off"
    elif mode in (C.RGBMode.STATIC, C.RGBMode.CUSTOM):
        effect = EFFECT_SOLID
        new_ct = bytearray(ct)
        # 7 个颜色槽全部写为目标色，避免固件沿用其他默认颜色槽
        new_ct[COLOR_BLOCK_SOLID:COLOR_BLOCK_SOLID + PALETTE_STRIDE] = bytes((r, g, b)) * 7
        new_cfg[OFF_LIGHT_TYPE] = 0
        new_cfg[OFF_EFFECT] = EFFECT_SOLID
        new_cfg[SOLID_ENTRY] = bval
        new_cfg[SOLID_ENTRY + 1] = 0x00  # 速度 0，颜色槽 0 = 用户颜色
        name = "static"
    elif mode == C.RGBMode.BREATHING:
        effect = EFFECT_BREATHING
        new_ct = bytearray(ct)
        # 呼吸灯会轮换该灯效的 7 个颜色槽，需全部设为同一目标色（否则红灯会渐变到粉/紫）
        new_ct[COLOR_BLOCK_BREATHING:COLOR_BLOCK_BREATHING + PALETTE_STRIDE] = bytes((r, g, b)) * 7
        new_cfg[OFF_LIGHT_TYPE] = 0
        new_cfg[OFF_EFFECT] = EFFECT_BREATHING
        new_cfg[BREATHING_ENTRY] = bval
        new_cfg[BREATHING_ENTRY + 1] = (sval << 4) | 0x00
        name = "breathing"
    else:
        # K100 原生彩虹灯效（id=6），wave/music/follow 统一映射为内置彩虹
        effect = EFFECT_RAINBOW
        new_cfg[OFF_LIGHT_TYPE] = 0
        new_cfg[OFF_EFFECT] = EFFECT_RAINBOW
        for off in range(0x3A, 0x5C, 2):
            new_cfg[off] = bval
            new_cfg[off + 1] = (sval << 4) | 0x07  # 多色/彩虹
        name = "rainbow"
    if bytes(new_cfg[0x7E:0x80]) != MARKER:
        raise ValueError("K100 配置块缺少 5A A5 标记，拒绝写入")
    return bytes(new_cfg), (bytes(new_ct) if new_ct is not None else None), {
        "effect": effect,
        "effect_name": name,
        "brightness_level": bval,
        "speed_level": sval,
    }


class SinowealthKeyboardAdapter(DeviceAdapter):
    name = "sinowealth_keyboard"
    capabilities = ("rgb",)

    def __init__(self, descriptor, options=None):
        super().__init__(descriptor, options)
        self._vid = int(self.options.get("vid", SINOWEALTH_VID))
        self._pid = int(self.options.get("pid", SINOWEALTH_PID))
        self._handle: Optional[int] = None
        self._lock = threading.RLock()
        self._online = False
        self._probe_data: Dict[str, Any] = {}

    def _open_device(self) -> bool:
        info = _hid.find_hid(
            vid=self._vid, pid=self._pid, usage_page=0xFF00, usage=0x0001,
            feature_len=REPORT_LEN)
        if info is None:
            info = _hid.find_hid(vid=self._vid, pid=self._pid, feature_len=REPORT_LEN)
        if info is None:
            return False
        self._handle = _hid.open_hid(info["path"], overlapped=False)
        self._probe_data["path"] = info.get("path", "")
        self._probe_data["product"] = info.get("product", "")
        return True

    def _read_block(self, cmd: int, length: int) -> Optional[bytes]:
        if self._handle is None:
            return None
        read_cmd = cmd | 0x80
        for _ in range(4):
            try:
                _hid.hid_set_feature(
                    self._handle, build_command_packet(read_cmd, length))
            except OSError:
                return None
            time.sleep(0.06)
            raw = _hid.hid_get_feature(self._handle, REPORT_LEN, report_id=REPORT_ID)
            if raw is not None and len(raw) >= 8 and raw[0] == REPORT_ID and raw[1] == read_cmd:
                data = raw[8:8 + length]
                if len(data) == length:
                    return data
            time.sleep(0.04)
        return None

    def _write_block(self, cmd: int, data: bytes) -> bool:
        if self._handle is None:
            return False
        try:
            _hid.hid_set_feature(
                self._handle, build_command_packet(cmd, len(data), data))
        except OSError:
            return False
        time.sleep(0.07)
        return True

    def connect(self) -> bool:
        try:
            if not _hid.IS_WINDOWS:
                raise RuntimeError("当前平台不支持 HID 访问")
            if not self._open_device():
                raise RuntimeError("未找到 258A:010C K100 键盘的特性报告集合")
            cfg = self._read_block(CMD_CONFIG, CFG_LEN)
            ct = self._read_block(CMD_COLOR_TABLE, CT_LEN)
            if cfg is None or ct is None:
                raise RuntimeError("读取 K100 配置块/颜色表失败")
            if bytes(cfg[0x7E:0x80]) != MARKER:
                raise RuntimeError("K100 配置块 5A A5 标记校验失败")
            self._mode = "real"
            self.connected = True
            self._online = True
            self._probe_data.update({
                "device": "Monka K100 (Sinowealth 258A:010C)",
                "effect": int(cfg[OFF_EFFECT]),
                "light_type": int(cfg[OFF_LIGHT_TYPE]),
                "brightness_level": int(cfg[SOLID_ENTRY]),
                "solid_rgb": list(ct[COLOR_BLOCK_SOLID:COLOR_BLOCK_SOLID + 3]),
            })
            return True
        except Exception as exc:  # noqa: BLE001 - 失败退回桥接模式
            self._close_device()
            self._mode = "bridge"
            self.connected = True
            self._online = True
            self._probe_data = {
                "device": "Monka K100 (Sinowealth 258A:010C, bridge)",
                "consumer": "SignalRGB / 原厂灯控",
                "note": f"HID 不可用，转桥接模式: {exc}",
            }
            return True

    def _close_device(self) -> None:
        if self._handle is not None:
            _hid.close_hid(self._handle)
            self._handle = None

    def disconnect(self) -> None:
        self._close_device()
        super().disconnect()

    def probe(self) -> Dict[str, Any]:
        return {
            "online": self._online,
            "adapter": self.name,
            "mode": self.mode,
            "hardware_id": self.descriptor.hardware_id,
            "led_count": int(self.options.get("led_count", 99) or 99),
            **self._probe_data,
        }

    def _write_bridge(self, target: Dict[str, Any]) -> Dict[str, Any]:
        current = self.read_bridge_json("signalrgb_devices.json", {})
        current[self.descriptor.id] = {
            "name": self.descriptor.name,
            "hardware_id": self.descriptor.hardware_id,
            **target,
        }
        self.write_bridge_json("signalrgb_devices.json", current)
        self.write_bridge_text("sync_color.txt", target.get("color", "#FFFFFF"))
        return dict(target)

    def apply_rgb(self, target: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode != "real":
            self.connect()
            if self.mode != "real":
                return self._write_bridge(target)
        with self._lock:
            if self._handle is None:
                try:
                    if not self._open_device():
                        raise RuntimeError("K100 键盘未连接")
                except Exception as exc:  # noqa: BLE001
                    self._online = False
                    raise RuntimeError(f"K100 键盘重连失败: {exc}") from exc
            cfg = self._read_block(CMD_CONFIG, CFG_LEN)
            ct = self._read_block(CMD_COLOR_TABLE, CT_LEN)
            if cfg is None or ct is None:
                self._online = False
                raise RuntimeError("读取 K100 配置块/颜色表失败（设备可能已断开）")
            new_cfg, new_ct, meta = patch_config_for_target(cfg, ct, target)
            ok = True
            if new_ct is not None:
                ok = self._write_block(CMD_COLOR_TABLE, new_ct)
            if ok:
                ok = self._write_block(CMD_CONFIG, new_cfg)
            chk = self._read_block(CMD_CONFIG, CFG_LEN)
            if not ok or chk is None or chk[OFF_EFFECT] != new_cfg[OFF_EFFECT] \
                    or chk[OFF_LIGHT_TYPE] != new_cfg[OFF_LIGHT_TYPE]:
                self._online = False
                self._close_device()
                raise RuntimeError("K100 配置写入后回读校验失败")
            self._online = True
            self._probe_data.update({
                "effect": int(chk[OFF_EFFECT]),
                "light_type": int(chk[OFF_LIGHT_TYPE]),
                "brightness_level": int(chk[SOLID_ENTRY]),
            })
            return {
                **target,
                "effect": meta["effect"],
                "effect_name": meta["effect_name"],
                "brightness_level": meta["brightness_level"],
                "speed_level": meta["speed_level"],
                "protocol": "Sinowealth HID feature report 6",
            }

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode != "real":
            saved = self.read_bridge_json("signalrgb_devices.json", {})
            return {**target, "bridge_ack": self.descriptor.id in saved}
        with self._lock:
            if self._handle is None:
                return {**target, "handshake_ok": False}
            cfg = self._read_block(CMD_CONFIG, CFG_LEN)
            if cfg is None:
                return {**target, "handshake_ok": False}
            return {
                **target,
                "handshake_ok": True,
                "actual_effect": int(cfg[OFF_EFFECT]),
                "actual_light_type": int(cfg[OFF_LIGHT_TYPE]),
                "actual_brightness_level": int(cfg[SOLID_ENTRY]),
            }

    def takeover_state(self, target: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if self.mode != "real":
            return None
        with self._lock:
            if self._handle is None:
                return None
            cfg = self._read_block(CMD_CONFIG, CFG_LEN)
        if cfg is None:
            return None
        mode = C.RGBMode(target.get("mode", "static"))
        if mode == C.RGBMode.OFF:
            expected = EFFECT_OFF
        elif mode in (C.RGBMode.STATIC, C.RGBMode.CUSTOM):
            expected = EFFECT_SOLID
        elif mode == C.RGBMode.BREATHING:
            expected = EFFECT_BREATHING
        else:
            expected = EFFECT_RAINBOW
        actual = int(cfg[OFF_EFFECT])
        actual_type = int(cfg[OFF_LIGHT_TYPE])
        reasons: List[str] = []
        if actual != expected:
            reasons.append(f"键盘当前灯效 id={actual}（预期 {expected}）")
        if actual_type != 0:
            reasons.append(f"键盘灯效类型={actual_type}（预期 0）")
        return {"supported": True, "taken_over": bool(reasons), "reason": "；".join(reasons)}


ADAPTER_CLASS = SinowealthKeyboardAdapter
