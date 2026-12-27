"""罗技 G502 LIGHTSPEED 鼠标灯控适配器（LIGHTSPEED 接收器 HID++ 0x8070 直控）。

协议来源：OpenRGB LogitechProtocolCommon（公开实现）+ 本机实测：
- 接收器 VID=046D PID=C539，HID 集合 Usage Page=0xFF00 Usage=0x0002（20 字节长 FAP 报告）
- FAP 包：`11 <device_index> <feature_index> <command> <data...>`
- 先向 ROOT(0x00) 发 GET_FEATURE(0x01) [0x80,0x70] 找到 0x8070 功能索引与配对的鼠标槽位
- 0x8070 功能：0x00 GetCount -> 灯区数；0x10 GetInfo -> 位置/效果数；
  0x20 GetControl -> 每个效果模式（0x0001 Direct、0x0003 Spectrum、0x000A Breathing、0x0000 Off）；
  0x30 SetEffect -> 设置灯区灯效/颜色；0x80 SetSWCtl -> 切换软件直控模式
- 本机 G502 LIGHTSPEED 有 2 个灯区（G LOGO 与 DPI 指示灯），每区 4 个效果
实测确认：常亮模式下 G LOGO 灯区可被直接点亮为白色；DPI 指示区是否点亮还受
鼠标 DPI 指示灯固件设置/当前操作状态影响，写入本身会正常返回 ACK。
接收器不可用或未配对时退回 bridge 桥接文件模式。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .. import constants as C, rgb_animation
from ..models import parse_color
from . import _hid
from .base import DeviceAdapter

LOGITECH_VID = 0x046D
G502_RECEIVER_PID = 0xC539

REPORT_SHORT = 0x10
REPORT_LONG = 0x11
REPORT_LEN = 20

PAGE_ROOT = 0x00
CMD_ROOT_GET_FEATURE = 0x01
PAGE_RGB_EFFECTS1 = 0x8070

CMD_GET_COUNT = 0x00
CMD_GET_INFO = 0x10
CMD_GET_CONTROL = 0x20
CMD_SET_EFFECT = 0x30
CMD_SET_SW_CTL = 0x80

MODE_OFF = 0x0000
MODE_DIRECT = 0x0001
MODE_SPECTRUM = 0x0003
MODE_BREATHING = 0x000A

# 罗技模式速度范围：0xC8=最慢，0x32=正常，0x0A=最快（随后 ×100 写入协议）
LOGITECH_SPEED_SLOWEST = 0xC8
LOGITECH_SPEED_FASTEST = 0x0A


def build_fap_packet(device_index: int, feature_index: int, command: int,
                     data: bytes = b"") -> bytes:
    """构造 20 字节长 FAP 请求包。"""
    pkt = bytearray(REPORT_LEN)
    pkt[0] = REPORT_LONG
    pkt[1] = int(device_index) & 0xFF
    pkt[2] = int(feature_index) & 0xFF
    pkt[3] = int(command) & 0xFF
    payload = bytes(data)[:16]
    pkt[4:4 + len(payload)] = payload
    return bytes(pkt)


def logitech_speed(speed: int) -> int:
    """1..10 档速度 -> 罗技协议速度值（×100 后写入）。1=慢 0xC8，10=快 0x0A。"""
    s = max(C.RGB_SPEED_MIN, min(C.RGB_SPEED_MAX, int(speed)))
    val = LOGITECH_SPEED_SLOWEST - (s - 1) * (LOGITECH_SPEED_SLOWEST - LOGITECH_SPEED_FASTEST) / 9.0
    return int(round(val))


def build_sw_ctl_packet(device_index: int, feature_index: int, enabled: bool) -> bytes:
    v = 1 if enabled else 0
    return build_fap_packet(device_index, feature_index, CMD_SET_SW_CTL, bytes([v, v]))


def build_set_effect_packet(
    device_index: int,
    feature_index: int,
    zone: int,
    fx_index: int,
    fx_mode: int,
    rgb: Tuple[int, int, int],
    brightness: int = 100,
    speed: int = 5,
) -> bytes:
    """构造 0x30 SET_EFFECT 请求包（按 OpenRGB LogitechProtocolCommon.setMode）。"""
    data = bytearray(13)
    data[0] = int(zone) & 0xFF
    data[1] = int(fx_index) & 0xFF
    r, g, b = (int(c) & 0xFF for c in rgb)
    data[2], data[3], data[4] = r, g, b
    data[12] = 0x00  # persistence=0 / power mode=0
    bright = max(1, min(100, int(brightness)))
    if fx_mode == MODE_SPECTRUM:
        sp = (logitech_speed(speed) * 100) & 0xFFFF
        data[7] = (sp >> 8) & 0xFF
        data[8] = sp & 0xFF
        data[9] = bright
    elif fx_mode == MODE_BREATHING:
        sp = (logitech_speed(speed) * 100) & 0xFFFF
        data[5] = (sp >> 8) & 0xFF
        data[6] = sp & 0xFF
        data[7] = 0x00  # curve type default
        data[8] = bright
    return build_fap_packet(device_index, feature_index, CMD_SET_EFFECT, bytes(data))


def parse_root_feature(resp: bytes, slot: int) -> int:
    """解析 ROOT GET_FEATURE 响应，返回功能索引（0 表示不支持）。"""
    if len(resp) < 5 or resp[0] != REPORT_LONG or resp[1] != slot:
        return 0
    if resp[2] != PAGE_ROOT or resp[3] != CMD_ROOT_GET_FEATURE:
        return 0
    return int(resp[4])


def parse_zone_info(resp: bytes, zone: int) -> Optional[Dict[str, int]]:
    """解析 0x10 GetInfo 响应：返回 location / fx_count。"""
    if len(resp) < 8 or resp[0] != REPORT_LONG or resp[4] != zone:
        return None
    return {
        "zone": int(zone),
        "location": (resp[5] << 8) | resp[6],
        "fx_count": int(resp[7]),
    }


def parse_fx_control(resp: bytes, zone: int, fx_index: int) -> Optional[Dict[str, int]]:
    """解析 0x20 GetControl 响应：返回 mode / speed。"""
    if len(resp) < 12 or resp[0] != REPORT_LONG or resp[4] != zone or resp[5] != fx_index:
        return None
    return {
        "index": int(fx_index),
        "mode": (resp[6] << 8) | resp[7],
        "speed": (resp[10] << 8) | resp[11],
    }


class _LogitechReceiver:
    """LIGHTSPEED 接收器长 FAP 会话（一次只服务一个配对鼠标）。"""

    def __init__(self, info: Dict[str, Any], vid: int, pid: int):
        self.info = dict(info)
        self.vid = vid
        self.pid = pid
        self.handle: Optional[int] = None
        self.lock = threading.RLock()
        self.slot = 0
        self.feature_index = 0
        self.zones: List[Dict[str, Any]] = []

    def open(self) -> None:
        with self.lock:
            if self.handle is None:
                self.handle = _hid.open_hid(self.info["path"], overlapped=True)

    def close(self) -> None:
        with self.lock:
            _hid.close_hid(self.handle)
            self.handle = None

    def _transact(self, slot: int, feature_index: int, command: int,
                  data: bytes = b"", timeout_ms: int = 350) -> Optional[bytes]:
        with self.lock:
            if self.handle is None:
                self.open()
            _hid.drain_hid_input(self.handle, REPORT_LEN, max_frames=8, overlapped=True)
            pkt = build_fap_packet(slot, feature_index, command, data)
            if not _hid.hid_write(self.handle, pkt, timeout_ms=500, overlapped=True):
                return None
            deadline = time.time() + timeout_ms / 1000.0
            while time.time() < deadline:
                remain = max(5, int((deadline - time.time()) * 1000))
                resp = _hid.hid_read(self.handle, REPORT_LEN, timeout_ms=remain, overlapped=True)
                if resp is None:
                    break
                if len(resp) >= 4 and resp[0] == REPORT_LONG and resp[1] == slot:
                    if resp[2] == feature_index and resp[3] == command:
                        return resp
                    if resp[2] == 0x8F:  # HID++ error reply
                        return None
            return None

    def probe_slot(self, slot: int) -> int:
        """向槽位查询 0x8070 功能页索引；不存在返回 0。"""
        resp = self._transact(slot, PAGE_ROOT, CMD_ROOT_GET_FEATURE,
                              bytes([PAGE_RGB_EFFECTS1 >> 8, PAGE_RGB_EFFECTS1 & 0xFF]),
                              timeout_ms=200)
        if resp is None:
            return 0
        return parse_root_feature(resp, slot)

    def enumerate_zones(self) -> List[Dict[str, Any]]:
        slot, feat = self.slot, self.feature_index
        resp = self._transact(slot, feat, CMD_GET_COUNT)
        if resp is None or len(resp) < 5:
            raise RuntimeError("读取 0x8070 灯区数量失败")
        count = int(resp[4])
        zones: List[Dict[str, Any]] = []
        for zi in range(count):
            info = self._transact(slot, feat, CMD_GET_INFO, bytes([zi]))
            if info is None:
                raise RuntimeError(f"读取灯区 {zi} 信息失败")
            parsed = parse_zone_info(info, zi)
            if parsed is None:
                raise RuntimeError(f"解析灯区 {zi} 信息失败")
            fx: List[Dict[str, int]] = []
            for fi in range(parsed["fx_count"]):
                ctrl = self._transact(slot, feat, CMD_GET_CONTROL, bytes([zi, fi]))
                if ctrl is None:
                    raise RuntimeError(f"读取灯区 {zi} 效果 {fi} 失败")
                fp = parse_fx_control(ctrl, zi, fi)
                if fp is not None:
                    fx.append(fp)
            zones.append({"zone": zi, "location": parsed["location"], "fx": fx})
        return zones

    @staticmethod
    def find_fx(zone: Dict[str, Any], mode: int) -> Optional[Dict[str, int]]:
        for item in zone.get("fx", []):
            if item.get("mode") == mode:
                return item
        return None


_RECV_LOCK = threading.Lock()
_RECV_CACHE: Dict[Tuple[int, int, int], _LogitechReceiver] = {}


def get_receiver(vid: int, pid: int, slot: int = 0) -> Optional[_LogitechReceiver]:
    """查找/复用接收器会话并定位鼠标槽位与 0x8070 功能索引。"""
    key = (int(vid), int(pid), int(slot or 0))
    with _RECV_LOCK:
        rec = _RECV_CACHE.get(key)
        if rec is not None and rec.handle is not None and rec.feature_index:
            return rec
        info = _hid.find_hid(
            vid=int(vid), pid=int(pid), usage_page=0xFF00, usage=0x0002,
            output_len=REPORT_LEN, input_len=REPORT_LEN)
        if info is None:
            return None
        rec = _LogitechReceiver(info, int(vid), int(pid))
        try:
            rec.open()
            if slot:
                candidates = [int(slot)]
            else:
                candidates = [1, 2, 3, 4, 5, 6]
            found = 0
            for cand in candidates:
                fidx = rec.probe_slot(cand)
                if fidx > 0:
                    rec.slot = cand
                    rec.feature_index = fidx
                    found = fidx
                    break
            if not found:
                rec.close()
                return None
            rec.zones = rec.enumerate_zones()
        except Exception:  # noqa: BLE001
            rec.close()
            return None
        _RECV_CACHE[key] = rec
        return rec


def invalidate_receiver(vid: int, pid: int, slot: int = 0) -> None:
    key = (int(vid), int(pid), int(slot or 0))
    with _RECV_LOCK:
        rec = _RECV_CACHE.pop(key, None)
    if rec is not None:
        rec.close()


class LogitechG502Adapter(DeviceAdapter):
    name = "logitech_lightspeed"
    capabilities = ("rgb",)

    def __init__(self, descriptor, options=None):
        super().__init__(descriptor, options)
        self._vid = int(self.options.get("receiver_vid", LOGITECH_VID))
        self._pid = int(self.options.get("receiver_pid", G502_RECEIVER_PID))
        self._forced_slot = int(self.options.get("slot", 0) or 0)
        self._rec: Optional[_LogitechReceiver] = None
        self._lock = threading.RLock()
        self._online = False
        self._probe_data: Dict[str, Any] = {}
        self._anim_thread: Optional[threading.Thread] = None
        self._anim_stop: Optional[threading.Event] = None
        self._anim_active = False

    def connect(self) -> bool:
        rec = get_receiver(self._vid, self._pid, self._forced_slot)
        if rec is not None:
            self._rec = rec
            self._mode = "real"
            self.connected = True
            self._online = True
            self._probe_data = {
                "receiver": f"LIGHTSPEED {self._vid:04X}:{self._pid:04X}",
                "slot": rec.slot,
                "feature_index": rec.feature_index,
                "zones": [
                    {"zone": z["zone"], "location": z["location"], "effects": len(z["fx"])}
                    for z in rec.zones
                ],
                "protocol": "Logitech HID++ 0x8070",
            }
            return True
        self._rec = None
        self._mode = "bridge"
        self.connected = True
        self._online = True
        self._probe_data = {
            "receiver": f"LIGHTSPEED {self._vid:04X}:{self._pid:04X}",
            "note": "接收器不可用或未找到 0x8070 设备，转桥接模式",
            "consumer": "SignalRGB / G HUB",
        }
        return True

    def probe(self) -> Dict[str, Any]:
        return {
            "online": self._online,
            "adapter": self.name,
            "mode": self.mode,
            "hardware_id": self.descriptor.hardware_id,
            "led_count": int(self.options.get("led_count", 2) or 2),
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
        self._stop_animation()
        if self.mode != "real":
            self.connect()
            if self.mode != "real":
                return self._write_bridge(target)
        with self._lock:
            if self._rec is None or self._rec.handle is None:
                self._rec = get_receiver(self._vid, self._pid, self._forced_slot)
                if self._rec is None:
                    self._online = False
                    self._mode = "bridge"
                    self._probe_data["note"] = "接收器无响应，本次转桥接模式"
                    return self._write_bridge(target)
            rec = self._rec
            mode = C.RGBMode(target.get("mode", "static"))
            color = parse_color(target.get("color", "#FFFFFF"))
            brightness = int(target.get("brightness", 100))
            speed = int(target.get("speed", 5))
            speed = max(1, min(10, speed or 5))
            direction = str(target.get("direction", "forward") or "forward")
            wave_colors = target.get("wave_colors")
            if not isinstance(wave_colors, (list, tuple)):
                wave_colors = []
            led_colors = target.get("led_colors")
            if not isinstance(led_colors, (list, tuple)):
                led_colors = []
            scaled = _hid.scale_rgb(color, brightness)
            animation = False

            if mode in (C.RGBMode.STATIC, C.RGBMode.OFF):
                self._send(rec, lambda: build_sw_ctl_packet(rec.slot, rec.feature_index, True))
                for zone in rec.zones:
                    if mode == C.RGBMode.STATIC:
                        fx = rec.find_fx(zone, MODE_DIRECT) or {"index": 1, "mode": MODE_DIRECT}
                        rgb = scaled
                    else:
                        fx = rec.find_fx(zone, MODE_OFF) or {"index": 0, "mode": MODE_OFF}
                        rgb = (0, 0, 0)
                    pkt = build_set_effect_packet(
                        rec.slot, rec.feature_index, zone["zone"], fx["index"], fx["mode"],
                        rgb, brightness, speed)
                    self._send(rec, lambda p=pkt: p)
            else:
                # 动态灯效由主机共享时钟渲染成 Direct 颜色帧，保证整机同步
                self._send(rec, lambda: build_sw_ctl_packet(rec.slot, rec.feature_index, True))
                colors = rgb_animation.render_colors(
                    mode, color, brightness, max(1, len(rec.zones) or 2),
                    rgb_animation.animation_elapsed(), speed, direction,
                    wave_colors=list(wave_colors), led_colors=list(led_colors))
                direct_fx = []
                for idx, zone in enumerate(rec.zones):
                    fx = rec.find_fx(zone, MODE_DIRECT) or {"index": 1, "mode": MODE_DIRECT}
                    rgbc = colors[idx % len(colors)]
                    pkt = build_set_effect_packet(
                        rec.slot, rec.feature_index, zone["zone"], fx["index"],
                        MODE_DIRECT, rgbc, 100, speed)
                    self._send(rec, lambda p=pkt: p)
                    direct_fx.append((int(zone["zone"]), int(fx["index"])))
                self._start_animation(rec.slot, rec.feature_index, direct_fx,
                                      mode, color, brightness, speed, direction,
                                      list(wave_colors), list(led_colors))
                animation = True
            self._online = True
            res = {
                **target,
                "protocol": "Logitech HID++ 0x8070",
                "slot": rec.slot,
                "feature_index": rec.feature_index,
                "zones": len(rec.zones),
                "brightness": brightness,
            }
            if animation:
                res["animation"] = "software-synced"
            return res

    def _start_animation(self, slot: int, feature_index: int,
                         direct_fx: List[Tuple[int, int]], mode: C.RGBMode,
                         color: Tuple[int, int, int], brightness: int, speed: int,
                         direction: str, wave_colors: List[Any] | None = None,
                         led_colors: List[Any] | None = None) -> None:
        stop = threading.Event()
        state = {"slot": int(slot), "feature_index": int(feature_index),
                 "direct_fx": list(direct_fx), "mode": mode, "color": color,
                 "brightness": brightness, "speed": speed,
                 "direction": direction, "wave_colors": list(wave_colors or []),
                 "led_colors": list(led_colors or []), "stop": stop}
        self._anim_stop = stop
        self._anim_active = True
        thread = threading.Thread(target=self._animation_worker, args=(state,),
                                  name="logitech-rgb-animation", daemon=True)
        self._anim_thread = thread
        thread.start()

    def _animation_worker(self, state: Dict[str, Any]) -> None:
        stop: threading.Event = state["stop"]
        interval = 1.0 / 16.0
        while not stop.is_set():
            frame_start = time.monotonic()
            try:
                with self._lock:
                    rec = self._rec
                    if rec is None or rec.handle is None:
                        break
                    fx_list = state["direct_fx"]
                    colors = rgb_animation.render_colors(
                        state["mode"], state["color"], state["brightness"],
                        max(1, len(fx_list) or 1),
                        rgb_animation.animation_elapsed(), state["speed"],
                        state["direction"], wave_colors=state.get("wave_colors"),
                        led_colors=state.get("led_colors"))
                    for idx, (zone_id, fx_index) in enumerate(fx_list):
                        pkt = build_set_effect_packet(
                            rec.slot, rec.feature_index, zone_id, fx_index,
                            MODE_DIRECT, colors[idx % len(colors)], 100, state["speed"])
                        self._send(rec, lambda p=pkt: p)
            except Exception:  # noqa: BLE001 - 接收器休眠/断开时退出动画
                break
            wait = interval - (time.monotonic() - frame_start)
            stop.wait(wait if wait > 0 else 0.01)

    def _stop_animation(self) -> None:
        thread, stop = self._anim_thread, self._anim_stop
        self._anim_thread = None
        self._anim_stop = None
        self._anim_active = False
        if stop is not None:
            stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def disconnect(self) -> None:
        self._stop_animation()
        super().disconnect()

    def _send(self, rec: _LogitechReceiver, build_packet) -> None:
        pkt = build_packet()
        command = pkt[3]
        resp = rec._transact(rec.slot, rec.feature_index, command, pkt[4:], timeout_ms=400)
        if resp is None:
            self._online = False
            invalidate_receiver(self._vid, self._pid, self._forced_slot)
            self._rec = None
            raise RuntimeError("罗技 HID++ 写入失败（接收器无响应或设备已断开）")

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode != "real":
            saved = self.read_bridge_json("signalrgb_devices.json", {})
            return {**target, "bridge_ack": self.descriptor.id in saved}
        rec = self._rec
        if rec is None or rec.handle is None:
            return {**target, "handshake_ok": False}
        resp = rec._transact(rec.slot, PAGE_ROOT, CMD_ROOT_GET_FEATURE,
                             bytes([PAGE_RGB_EFFECTS1 >> 8, PAGE_RGB_EFFECTS1 & 0xFF]),
                             timeout_ms=400)
        ok = resp is not None and parse_root_feature(resp, rec.slot) == rec.feature_index
        return {
            **target,
            "handshake_ok": ok,
            "slot": rec.slot,
            "feature_index": rec.feature_index,
            "zone_effects": {
                str(z["zone"]): [f["mode"] for f in z["fx"]] for z in rec.zones
            },
        }


ADAPTER_CLASS = LogitechG502Adapter
