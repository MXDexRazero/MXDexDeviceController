"""无线外设电池电量监测（只读）。

通过各无线设备接收器的 HID 接口读取电量，不写入任何设备设置：
- compx_by：Compx "BY" 2.4G 键盘接收器（3554:FA09 等；Monka K100 / AULA / MCHOSE 同系固件）
  vendor collection FF02:0002（20 字节输入/输出报告）：
  请求 ``13 4A <pk> 00 ... <sum>``（pk 0/1 交替重发），
  应答 ``13 4A 01 00 02 <电量%> <标志> ... <sum>``；电量 1..100，标志高 4 位为 1 表示接通线缆充电。
  身份帧 ``13 05 01 00 ...`` 的回复 [5:11] 为 6 字节型号码。
- logitech_hidpp：罗技 LIGHTSPEED / Unifying 接收器长 FAP 报告（HID++ 2.0）：
  ROOT(0x00) getFeature(0x01) 查询电池功能索引：
  0x1004 Unified Battery（fn 1）、0x1000 Battery Status（fn 0，电量 + 充电状态）、
  0x1001 Battery Voltage（fn 0，电压 mV + 充电标志，按锂离子电压曲线换算百分比）。
- steelseries_gamebuds：赛睿 Arctis GameBuds（1038:230A）vendor collection FFC0:0001（65 字节报告）：
  写入 ``[00 B0 00 ...]`` 查询，0xB0 状态帧 [3]/[4] 左右耳状态字节（1=盒内，2=已取出，3=佩戴中），
  [5]/[6] 左右耳电量百分比。仅当设备上报有效电量时判定为「已连接」，否则显示「未连接」；
  状态字节不足以可靠判断真实佩戴情况，因此不向用户展示佩戴状态。
  同一设备条目下的 ``case`` 配置（steelseries_gamebuds_case，赛睿寒冰豆充电盒 1038:230C，
  仅接入 USB 时枚举，FFC0:0001）会额外写入 ``[00 B7 00 ...]`` 查询，应答 [3] 为充电盒电量百分比
  （0..100，0xFF 视为未知）；充电盒电量合并输出在该耳机条目的 ``case`` 字段中，不再作为独立设备。
  充电盒只在接入 USB 时枚举，因此只要检测到即视为有线供电（低于 100% 显示充电中）。

所有解码函数均为纯函数便于单元测试；硬件访问失败不会抛出异常，
返回 offline / unplugged 状态并在可用时保留上次读数（stale=True）。
"""
from __future__ import annotations

import copy
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from . import preferences
from .adapters import _hid
from .adapters import logitech_lightspeed as _logi

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_FILE = PROJECT_ROOT / "config" / "wireless_devices.json"

# ---------------- Compx "BY" 2.4G 键盘接收器 ----------------
COMPX_REPORT_ID = 0x13
COMPX_CMD_IDENTITY = 0x05
COMPX_CMD_BATTERY = 0x4A
COMPX_FRAME_LEN = 20

# ---------------- 罗技 HID++ 2.0 ----------------
LOGITECH_PAGE_ROOT = 0x00
LOGITECH_CMD_ROOT_GET_FEATURE = 0x01
LOGITECH_BATTERY_UNIFIED = 0x1004   # 查询 fn 1
LOGITECH_BATTERY_STATUS = 0x1000    # 查询 fn 0
LOGITECH_BATTERY_VOLTAGE = 0x1001   # 查询 fn 0
LOGITECH_BATTERY_FEATURES = (
    (LOGITECH_BATTERY_UNIFIED, 1),
    (LOGITECH_BATTERY_STATUS, 0),
    (LOGITECH_BATTERY_VOLTAGE, 0),
)
LOGITECH_FEATURE_LABELS = {
    LOGITECH_BATTERY_UNIFIED: "HID++ 0x1004 Unified Battery",
    LOGITECH_BATTERY_STATUS: "HID++ 0x1000 Battery Status",
    LOGITECH_BATTERY_VOLTAGE: "HID++ 0x1001 Battery Voltage",
}

# ---------------- 赛睿 Arctis GameBuds ----------------
GAMEBUDS_CMD_STATUS = 0xB0
GAMEBUDS_REPORT_STATUS = 0xB0
GAMEBUDS_REPORT_WEAR = 0xB5
GAMEBUDS_REPORT_BATTERY = 0xB7
GAMEBUDS_STATE_IN_CASE = 1
GAMEBUDS_STATE_OUT = 2
GAMEBUDS_STATE_WORN = 3
GAMEBUDS_ANC_TEXT = {0: "关闭", 1: "通透模式", 2: "主动降噪"}
GAMEBUDS_CASE_PID = 0x230C
GAMEBUDS_CASE_CMD_BATTERY = 0xB7
GAMEBUDS_CASE_REPORT_BATTERY = 0xB7

# 单节锂离子电池电压(mV) -> 电量百分比（Logitech G 系列 / 社区实测曲线）
LI_ION_CURVE = (
    (4186, 100), (4067, 90), (3989, 80), (3922, 70), (3859, 60),
    (3811, 50), (3778, 40), (3751, 30), (3717, 20), (3671, 10),
    (3646, 5), (3579, 2), (3500, 0),
)

IDLE_SKIP_SECONDS = 90.0   # 无人操作超过该时长不再向 2.4G 键盘发电量查询，避免阻止键盘休眠
SNAPSHOT_MAX_AGE = 8.0     # 连续刷新时复用最近读数的窗口（秒）
LOW_BATTERY_WARNING = 10   # 默认电量低于 10% 提醒一次（可在设置页通知设置中修改）
LOW_BATTERY_CRITICAL = 3   # 默认电量低于 3% 升级严重提醒并每 5 分钟重复提醒
LOW_BATTERY_REPEAT_MINUTES = 5

CONNECTION_TEXT = {
    "wired": "有线（USB）",
    "wireless": "无线（2.4G）",
    "unplugged": "未接入",
    "unknown": "",
}

DEFAULT_DEVICES: List[Dict[str, Any]] = [
    {
        "id": "bat.monka_k100",
        "name": "Monka 魔咖 K100 键盘",
        "vendor": "Monka",
        "kind": "keyboard",
        "protocol": "compx_by",
        "protocol_label": "Compx 2.4G · 13 4A 电量帧",
        "connection": "2.4G 接收器 3554:FA09 · 13 4A 电量帧",
        "hardware_id": "HID\\VID_3554&PID_FA09",
        "vid": "0x3554",
        "pid": "0xFA09",
        "wired": {"vid": "0x258A", "pid": "0x010C", "label": "USB 有线 K100"},
        "options": {"usage_page": "0xFF02", "usage": "0x0002", "report_len": 20, "timeout_ms": 1300},
    },
    {
        "id": "bat.logitech_g502",
        "name": "罗技 G502 LIGHTSPEED",
        "vendor": "Logitech",
        "kind": "mouse",
        "protocol": "logitech_hidpp",
        "protocol_label": "Logitech HID++ 电池功能",
        "connection": "LIGHTSPEED 接收器 046D:C539 · HID++ 0x1001 电池电压",
        "hardware_id": "HID\\VID_046D&PID_C539",
        "vid": "0x046D",
        "pid": "0xC539",
        "wired": {"vid": "0x046D", "pid": "0xC08D", "label": "USB 有线 G502"},
        "options": {"usage_page": "0xFF00", "usage": "0x0002", "report_len": 20, "slot": 0, "timeout_ms": 900},
    },
    {
        "id": "bat.steelseries_gamebuds",
        "name": "赛睿寒冰豆 Arctis GameBuds",
        "vendor": "SteelSeries",
        "kind": "headset",
        "protocol": "steelseries_gamebuds",
        "protocol_label": "SteelSeries · 0xB0 状态帧",
        "connection": "2.4G 接收器 1038:230A · 0xB0 状态帧（左右耳）· 充电盒 1038:230C · 0xB7 电量帧",
        "hardware_id": "HID\\VID_1038&PID_230A",
        "vid": "0x1038",
        "pid": "0x230A",
        "case": {
            "vid": "0x1038",
            "pid": "0x230C",
            "label": "充电盒",
            "unplugged_text": "未接入 USB",
            "protocol_label": "SteelSeries · 0xB7 充电盒电量帧",
            "options": {"usage_page": "0xFFC0", "usage": "0x0001", "timeout_ms": 1100},
        },
        "options": {"usage_page": "0xFFC0", "usage": "0x0001", "report_len": 65, "timeout_ms": 1100},
    },
]


# ====================================================================== 工具
def _to_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    """解析整数配置（支持 0x 十六进制字符串）；缺省或非法返回 default。"""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip(), 0)
    except (TypeError, ValueError):
        return default


def _clamp_percent(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        v = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    return max(0, min(100, v))


def _format_model(model: Any) -> str:
    if not model:
        return ""
    return " ".join(f"{int(b):02X}" for b in model)


def wired_device_present(entry: Dict[str, Any]) -> bool:
    """检测设备是否以 USB 有线模式连接（配置 ``wired.vid`` / ``wired.pid`` 对应的 HID 是否存在）。

    Monka K100 插上 Type-C 数据线后会自动切换到有线模式并枚举 258A:010C
    （与 2.4G 接收器 3554:FA09 的厂商集合不同）；罗技 G502 LIGHTSPEED 接数据线后
    枚举为 046D:C08D（无线接收器为 046D:C539）。此时 2.4G 接收器不再回应电量查询。
    未配置 ``wired`` 的设备（如寒冰豆耳机，无有线数据模式）始终返回 False。
    """
    wired = entry.get("wired")
    if not isinstance(wired, dict):
        return False
    wvid = _to_int(wired.get("vid"), None)
    wpid = _to_int(wired.get("pid"), None)
    if wvid is None or wpid is None:
        return False
    try:
        return _hid.find_hid(vid=wvid, pid=wpid) is not None
    except Exception:  # noqa: BLE001
        return False


def li_ion_percent(mv: int) -> int:
    """单节锂离子电池电压(mV) → 电量百分比（线性插值，曲线外饱和到 0/100）。"""
    mv = int(mv)
    if mv >= LI_ION_CURVE[0][0]:
        return 100
    for (hi_v, hi_p), (lo_v, lo_p) in zip(LI_ION_CURVE, LI_ION_CURVE[1:]):
        if mv >= lo_v:
            ratio = (mv - lo_v) / float(hi_v - lo_v)
            return int(round(lo_p + (hi_p - lo_p) * ratio))
    return 0


def _normalize_alert_settings(raw: Any) -> Dict[str, Any]:
    """规范化低电量提醒参数（阈值百分比与严重提醒重复间隔分钟）。"""
    cfg = raw if isinstance(raw, dict) else {}
    warning = _to_int(cfg.get("warning_percent"), LOW_BATTERY_WARNING)
    critical = _to_int(cfg.get("critical_percent"), LOW_BATTERY_CRITICAL)
    repeat = _to_int(cfg.get("repeat_minutes"), LOW_BATTERY_REPEAT_MINUTES)
    warning = LOW_BATTERY_WARNING if warning is None else max(1, min(100, warning))
    critical = LOW_BATTERY_CRITICAL if critical is None else max(1, min(100, critical))
    if critical >= warning:
        critical = max(1, warning - 1)
    repeat = LOW_BATTERY_REPEAT_MINUTES if repeat is None else max(1, min(1440, repeat))
    return {
        "warning_percent": warning,
        "critical_percent": critical,
        "repeat_minutes": repeat,
        "repeat_seconds": float(repeat * 60),
    }


def _default_alert_settings() -> Dict[str, Any]:
    try:
        return _normalize_alert_settings(preferences.low_battery_settings())
    except Exception:  # noqa: BLE001
        return _normalize_alert_settings({})


def low_battery_level(percent: Optional[int], charging: bool = False,
                      warning: Optional[int] = None,
                      critical: Optional[int] = None) -> Optional[str]:
    """低电量等级：低于 critical 为 critical，低于 warning 为 warning；充电中或电量未知返回 None。"""
    if charging or percent is None or isinstance(percent, bool):
        return None
    try:
        value = int(round(float(percent)))
    except (TypeError, ValueError):
        return None
    warning = LOW_BATTERY_WARNING if warning is None else int(warning)
    critical = LOW_BATTERY_CRITICAL if critical is None else int(critical)
    if value < critical:
        return "critical"
    if value < warning:
        return "warning"
    return None


def _low_battery_message(device: Dict[str, Any], level: str, percent: int,
                         warning: Optional[int] = None,
                         critical: Optional[int] = None) -> str:
    name = str(device.get("name") or device.get("id") or "无线设备")
    parts = device.get("parts") or []
    warning = LOW_BATTERY_WARNING if warning is None else int(warning)
    critical = LOW_BATTERY_CRITICAL if critical is None else int(critical)
    threshold = critical if level == "critical" else warning
    detail = ""
    if parts:
        low_parts = []
        for part in parts:
            pp = part.get("percent")
            if pp is None:
                continue
            try:
                pv = int(round(float(pp)))
            except (TypeError, ValueError):
                continue
            if pv < threshold:
                low_parts.append(f"{part.get('label', '')} {pv}%")
        if low_parts:
            detail = f"（{'、'.join(low_parts)}）"
    if level == "critical":
        return f"{name} 电量仅剩 {percent}%{detail}，已低于 {critical}%，请立即充电！"
    return f"{name} 电量仅 {percent}%{detail}，已低于 {warning}%，请注意充电"


def build_battery_alert(device: Dict[str, Any], level: str, now: Optional[float] = None,
                        warning: Optional[int] = None, critical: Optional[int] = None,
                        repeat_minutes: Optional[int] = None) -> Dict[str, Any]:
    """构造低电量提醒对象（device 为电量快照中的单台设备条目）。"""
    percent = _clamp_percent(device.get("percent"))
    percent = 0 if percent is None else percent
    warning = LOW_BATTERY_WARNING if warning is None else int(warning)
    critical = LOW_BATTERY_CRITICAL if critical is None else int(critical)
    repeat = LOW_BATTERY_REPEAT_MINUTES if repeat_minutes is None else int(repeat_minutes)
    threshold = critical if level == "critical" else warning
    return {
        "device_id": str(device.get("id") or ""),
        "name": str(device.get("name") or device.get("id") or ""),
        "level": level,
        "threshold": threshold,
        "warning_threshold": warning,
        "critical_threshold": critical,
        "repeat_minutes": repeat if level == "critical" else None,
        "percent": percent,
        "message": _low_battery_message(device, level, percent, warning, critical),
        "time": float(now if now is not None else time.time()),
    }


# ====================================================================== Compx 键盘
def build_compx_frame(command: int, packets: int = 0, payload: bytes = b"") -> bytes:
    """构造 20 字节 0x13 报告帧：``13 <cmd> <packets> 00 ... <payload> <checksum>``。"""
    pkt = bytearray(COMPX_FRAME_LEN)
    pkt[0] = COMPX_REPORT_ID
    pkt[1] = int(command) & 0xFF
    pkt[2] = int(packets) & 0xFF
    data = bytes(payload)[:COMPX_FRAME_LEN - 6]
    pkt[5:5 + len(data)] = data
    pkt[COMPX_FRAME_LEN - 1] = sum(pkt[:COMPX_FRAME_LEN - 1]) & 0xFF
    return bytes(pkt)


def decode_compx_battery(reply: bytes) -> Optional[Dict[str, Any]]:
    """解析 0x4A 电量应答，返回 {percent, charging, flags}；非应答帧返回 None。"""
    if len(reply) < COMPX_FRAME_LEN or reply[0] != COMPX_REPORT_ID:
        return None
    if (reply[1] & 0x7F) != COMPX_CMD_BATTERY:
        return None
    if not any(reply[4:COMPX_FRAME_LEN - 1]):
        return None  # 请求回显（负载全 0）
    checksum_ok = reply[COMPX_FRAME_LEN - 1] == (sum(reply[:COMPX_FRAME_LEN - 1]) & 0xFF)
    mchose_single = reply[COMPX_FRAME_LEN - 1] == 0 and reply[2] == 1 and reply[3] == 0
    if not (checksum_ok or mchose_single):
        return None
    level = int(reply[5])
    if not 1 <= level <= 100:
        return None
    flags = int(reply[6])
    return {"percent": level, "charging": (flags >> 4) == 1, "flags": flags}


def decode_compx_identity(reply: bytes) -> Optional[List[int]]:
    """解析 0x05 设备信息应答，返回 6 字节型号码；非法帧返回 None。"""
    if len(reply) < COMPX_FRAME_LEN or reply[0] != COMPX_REPORT_ID:
        return None
    if reply[1] != COMPX_CMD_IDENTITY or reply[2] != 1 or reply[3] != 0:
        return None
    if reply[COMPX_FRAME_LEN - 1] != (sum(reply[:COMPX_FRAME_LEN - 1]) & 0xFF):
        return None
    model = [int(b) for b in reply[5:11]]
    return model if any(model) else None


# ====================================================================== 罗技 HID++
def decode_logitech_battery(feature_id: int, data: bytes) -> Optional[Dict[str, Any]]:
    """解析 HID++ 2.0 电池功能返回的参数字节（不含 ``11 <slot> <feat> <cmd>`` 头）。"""
    if len(data) < 3:
        return None
    if feature_id == LOGITECH_BATTERY_UNIFIED:
        level, grade, status = int(data[0]), int(data[1]), int(data[2])
        full = status == 3
        charging = status in (1, 2, 4)
        if 1 <= level <= 100:
            percent: Optional[int] = level
        elif level == 0 and grade:
            if grade & 0x08:
                percent = 100
            elif grade & 0x04:
                percent = 60
            elif grade & 0x02:
                percent = 20
            elif grade & 0x01:
                percent = 5
            else:
                percent = None
        else:
            percent = None
        return {"percent": percent, "charging": charging, "full": full, "status_code": status}
    if feature_id == LOGITECH_BATTERY_STATUS:
        level, status = int(data[0]), int(data[2])
        full = status == 3
        charging = status in (1, 2, 4)
        if 1 <= level <= 100:
            percent = level
        elif level == 0 and status == 3:
            percent = 100
        else:
            percent = None
        return {"percent": percent, "charging": charging, "full": full, "status_code": status}
    if feature_id == LOGITECH_BATTERY_VOLTAGE:
        mv = (int(data[0]) << 8) | int(data[1])
        flags = int(data[2])
        if not 2500 <= mv <= 5000:
            return None
        external = bool(flags & 0x80)
        charge_status = flags & 0x07
        full = external and charge_status == 1
        charging = external and charge_status == 0
        return {
            "percent": li_ion_percent(mv),
            "charging": charging,
            "full": full,
            "voltage_mv": mv,
            "external_power": external,
            "status_code": charge_status,
        }
    return None


# ====================================================================== 赛睿 GameBuds
def normalize_gamebuds_frame(frame: bytes) -> bytes:
    """去掉 Windows HID 读取结果前导的报告 ID 0x00；无前缀时原样返回。"""
    if len(frame) > 1 and frame[0] == 0x00 and frame[1] != 0x00:
        return bytes(frame[1:])
    return bytes(frame)


def _gamebud_part(key: str, label: str, state: int, level: int) -> Dict[str, Any]:
    """单只耳机：仅在设备上报有效电量时视为「已连接」，否则为「未连接」（不输出佩戴状态）。"""
    percent: Optional[int] = None
    if state == GAMEBUDS_STATE_WORN:
        percent = level if 0 <= level <= 100 else None
    elif state == GAMEBUDS_STATE_OUT:
        percent = level if 1 <= level <= 100 else None
    return {
        "key": key,
        "label": label,
        "percent": percent,
        "state_text": "已连接" if percent is not None else "未连接",
    }


def decode_gamebuds_status(frame: bytes) -> Optional[Dict[str, Any]]:
    """解析 0xB0 状态帧（report ID 前缀可有可无）。

    协议状态字节无法可靠判断真实佩戴情况，因此对外只区分「已连接 / 未连接」：
    至少一只耳机上报有效电量（状态 3 佩戴中，或状态 2 已取出且电量 1..100）即视为
    「已连接」，否则为「未连接」；未连接时不显示降噪模式。
    """
    payload = normalize_gamebuds_frame(frame)
    if len(payload) < 7 or payload[0] != GAMEBUDS_REPORT_STATUS:
        return None
    left_state, right_state = int(payload[3]), int(payload[4])
    left_level, right_level = int(payload[5]), int(payload[6])
    left = _gamebud_part("left", "左耳", left_state, left_level)
    right = _gamebud_part("right", "右耳", right_state, right_level)
    parts = [left, right]
    valid = [p["percent"] for p in parts if p["percent"] is not None]
    percent = min(valid) if valid else None
    connected = percent is not None
    anc_text = ""
    if connected and len(payload) > 9:
        anc_text = GAMEBUDS_ANC_TEXT.get(int(payload[9]), "")
    return {
        "percent": percent,
        "charging": None,
        "full": False,
        "online": connected,
        "status": "connected" if connected else "disconnected",
        "status_text": "已连接" if connected else "未连接",
        "parts": parts,
        "anc_text": anc_text,
        "protocol_label": "SteelSeries · 0xB0 状态帧",
    }


def decode_gamebuds_case_battery(frame: bytes) -> Optional[Dict[str, Any]]:
    """解析充电盒 0xB7 电量应答：payload[3] 为充电盒电量百分比（0..100，0xFF 视为未知）。"""
    payload = normalize_gamebuds_frame(frame)
    if len(payload) < 4 or payload[0] != GAMEBUDS_CASE_REPORT_BATTERY:
        return None
    level = int(payload[3])
    if level > 100:
        return None
    return {"percent": level}


# ====================================================================== HID 查询
def _hid_query(
    handle: int,
    packets: Sequence[bytes],
    in_len: int,
    timeout_ms: int,
    resend_ms: int,
    matcher: Callable[[bytes], bool],
) -> Optional[bytes]:
    """写入报告并等待满足 matcher 的输入报告；超时前按 resend_ms 循环重发 packets。"""
    if not packets:
        return None
    _hid.drain_hid_input(handle, in_len, max_frames=8, overlapped=True)
    deadline = time.time() + timeout_ms / 1000.0
    next_send = 0.0
    idx = 0
    while True:
        now = time.time()
        if now >= deadline:
            return None
        if now >= next_send:
            if not _hid.hid_write(handle, packets[idx % len(packets)], timeout_ms=500, overlapped=True):
                return None
            idx += 1
            next_send = now + resend_ms / 1000.0
        wait_end = min(deadline, next_send)
        wait_ms = max(5, int((wait_end - time.time()) * 1000))
        started = time.time()
        frame = _hid.hid_read(handle, in_len, timeout_ms=wait_ms, overlapped=True)
        if frame is None:
            if (time.time() - started) * 1000.0 + 25 < wait_ms:
                return None  # 立刻返回错误（接收器被拔出/句柄失效），无需等超时
            continue
        if matcher(frame):
            return frame


def _probe_compx(entry: Dict[str, Any], runtime: Dict[str, Any]) -> Dict[str, Any]:
    """读取 Compx BY 2.4G 键盘接收器的电量帧（只读 0x05 / 0x4A 查询）。"""
    opts = entry.get("options") or {}
    vid = _to_int(entry.get("vid"), 0x3554) or 0x3554
    pid = _to_int(entry.get("pid"), 0xFA09) or 0xFA09
    usage = _to_int(opts.get("usage"), 0x0002)
    frame_len = max(COMPX_FRAME_LEN, _to_int(opts.get("report_len"), COMPX_FRAME_LEN) or COMPX_FRAME_LEN)
    timeout_ms = max(200, _to_int(opts.get("timeout_ms"), 1300) or 1300)
    pages: List[int] = []
    for page in (_to_int(opts.get("usage_page"), 0xFF02), 0xFF02, 0xFF04):
        if page is not None and page not in pages:
            pages.append(page)
    info = None
    for page in pages:
        info = _hid.find_hid(vid=vid, pid=pid, usage_page=page, usage=usage,
                             input_len=frame_len, output_len=frame_len)
        if info is not None:
            break
    if info is None:
        return {"ok": False, "present": False,
                "error": f"未检测到 2.4G 键盘接收器 ({vid:04X}:{pid:04X})"}
    try:
        handle = _hid.open_hid(info["path"], overlapped=True)
    except OSError as exc:
        return {"ok": False, "present": False, "error": f"无法打开 2.4G 接收器: {exc}"}
    try:
        model = runtime.get("model")
        if model is None:
            ident = _hid_query(handle, [build_compx_frame(COMPX_CMD_IDENTITY, 1)], frame_len, 450, 220,
                               lambda r: decode_compx_identity(r) is not None)
            if ident is not None:
                model = decode_compx_identity(ident)
                if model is not None:
                    runtime["model"] = model
        packets = [build_compx_frame(COMPX_CMD_BATTERY, 0), build_compx_frame(COMPX_CMD_BATTERY, 1)]
        frame = _hid_query(handle, packets, frame_len, timeout_ms, 430,
                           lambda r: decode_compx_battery(r) is not None)
    except OSError as exc:
        return {"ok": False, "present": True, "error": f"读取 2.4G 键盘失败: {exc}"}
    finally:
        _hid.close_hid(handle)
    if frame is None:
        return {"ok": False, "present": True,
                "error": "接收器已连接，但键盘未响应电量查询（可能休眠或固件不支持）"}
    parsed = decode_compx_battery(frame)
    if parsed is None:
        return {"ok": False, "present": True, "error": "键盘电量帧解析失败"}
    charging = bool(parsed["charging"])
    return {
        "ok": True,
        "present": True,
        "online": True,
        "percent": parsed["percent"],
        "charging": charging,
        "full": False,
        "status": "charging" if charging else "discharging",
        "status_text": "充电中（2.4G 接收器）" if charging else "使用中（2.4G 接收器）",
        "parts": [],
        "model": _format_model(model),
        "protocol_label": "Compx 2.4G · 13 4A 电量帧",
    }


def _logitech_result(feature_id: int, parsed: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    full = bool(parsed.get("full"))
    charging = bool(parsed.get("charging")) and not full
    external = bool(parsed.get("external_power"))
    if parsed.get("percent") is None and parsed.get("voltage_mv") is None:
        return None
    if full:
        status, text = "full", "已充满"
    elif charging:
        status, text = "charging", "充电中"
    elif external:
        status, text = "discharging", "已接通电源（未充电）"
    else:
        status, text = "discharging", "使用中（2.4G）"
    return {
        "ok": True,
        "present": True,
        "online": True,
        "percent": parsed.get("percent"),
        "charging": charging,
        "full": full,
        "status": status,
        "status_text": text,
        "parts": [],
        "voltage_mv": parsed.get("voltage_mv"),
        "protocol_label": LOGITECH_FEATURE_LABELS.get(feature_id, "Logitech HID++"),
    }


def _query_logitech_feature(transact, slot: int, feature_id: int, feature_index: int,
                            timeout_ms: int, function: Optional[int] = None) -> Optional[Dict[str, Any]]:
    if function is None:
        function = dict(LOGITECH_BATTERY_FEATURES).get(feature_id, 0)
    resp = transact(slot, feature_index, function, b"", timeout_ms)
    if resp is None or len(resp) < 7:
        return None
    if resp[2] != feature_index or resp[3] != function:
        return None
    return decode_logitech_battery(feature_id, resp[4:])


def _read_logitech_battery(transact, forced_slot: int, runtime: Dict[str, Any],
                           timeout_ms: int) -> Optional[Dict[str, Any]]:
    """扫描接收器配对槽位，返回首个支持电池功能的设备的读数。"""
    cached_slot = _to_int(runtime.get("slot"), 0) or 0
    cached_feature = _to_int(runtime.get("feature"), 0) or 0
    cached_index = _to_int(runtime.get("feature_index"), 0) or 0
    if forced_slot:
        slots = [forced_slot]
    elif cached_slot:
        slots = [cached_slot] + [s for s in range(1, 7) if s != cached_slot]
    else:
        slots = [1, 2, 3, 4, 5, 6]
    for slot in slots:
        if slot == cached_slot and cached_feature and cached_index:
            parsed = _query_logitech_feature(transact, slot, cached_feature, cached_index, timeout_ms)
            if parsed is not None:
                result = _logitech_result(cached_feature, parsed)
                if result is not None:
                    return result
            runtime.pop("slot", None)
            runtime.pop("feature", None)
            runtime.pop("feature_index", None)
        for feature_id, function in LOGITECH_BATTERY_FEATURES:
            resp = transact(slot, LOGITECH_PAGE_ROOT, LOGITECH_CMD_ROOT_GET_FEATURE,
                            bytes([(feature_id >> 8) & 0xFF, feature_id & 0xFF]),
                            min(300, timeout_ms))
            if resp is None or len(resp) < 5:
                continue
            if resp[2] != LOGITECH_PAGE_ROOT or resp[3] != LOGITECH_CMD_ROOT_GET_FEATURE:
                continue
            index = int(resp[4])
            if index <= 0:
                continue
            parsed = _query_logitech_feature(transact, slot, feature_id, index, timeout_ms, function)
            if parsed is None:
                continue
            result = _logitech_result(feature_id, parsed)
            if result is None:
                continue
            runtime["slot"] = slot
            runtime["feature"] = feature_id
            runtime["feature_index"] = index
            return result
    return None


def _probe_logitech(entry: Dict[str, Any], runtime: Dict[str, Any]) -> Dict[str, Any]:
    """读取罗技 LIGHTSPEED / Unifying 接收器所连鼠标的 HID++ 电池信息。"""
    opts = entry.get("options") or {}
    vid = _to_int(entry.get("vid"), 0x046D) or 0x046D
    pid = _to_int(entry.get("pid"), 0xC539) or 0xC539
    slot = _to_int(opts.get("slot"), 0) or 0
    usage_page = _to_int(opts.get("usage_page"), 0xFF00)
    usage = _to_int(opts.get("usage"), 0x0002)
    report_len = _to_int(opts.get("report_len"), 20) or 20
    timeout_ms = max(150, _to_int(opts.get("timeout_ms"), 900) or 900)

    # 1) 优先复用灯控适配器已缓存的接收器会话（共享其锁，避免并发抢读）
    rec = _logi.get_receiver(vid, pid, slot)
    if rec is not None:
        def rec_transact(s, f, c, data=b"", t=350):
            return rec._transact(s, f, c, data, timeout_ms=t)

        result = _read_logitech_battery(rec_transact, rec.slot, runtime, timeout_ms)
        if result is not None:
            return result
        # 缓存会话可能因接收器重插/睡眠而失效：作废后走独立会话重试
        _logi.invalidate_receiver(vid, pid, slot)
        runtime.pop("slot", None)
        runtime.pop("feature", None)
        runtime.pop("feature_index", None)

    # 2) 独立会话：检查接收器是否存在并直接扫描槽位的电池功能
    info = _hid.find_hid(vid=vid, pid=pid, usage_page=usage_page, usage=usage,
                         output_len=report_len, input_len=report_len)
    if info is None:
        return {"ok": False, "present": False,
                "error": f"未检测到 LIGHTSPEED 接收器 ({vid:04X}:{pid:04X})"}
    tmp = _logi._LogitechReceiver(info, vid, pid)
    try:
        tmp.open()

        def tmp_transact(s, f, c, data=b"", t=350):
            return tmp._transact(s, f, c, data, timeout_ms=t)

        result = _read_logitech_battery(tmp_transact, slot, runtime, timeout_ms)
    except OSError as exc:
        return {"ok": False, "present": False, "error": f"无法打开 LIGHTSPEED 接收器: {exc}"}
    finally:
        tmp.close()
    if result is not None:
        return result
    return {"ok": False, "present": True,
            "error": "接收器已连接，但鼠标未响应电池查询（可能休眠、未配对或固件不支持）"}


def _probe_gamebuds(entry: Dict[str, Any], runtime: Dict[str, Any]) -> Dict[str, Any]:
    """读取赛睿 Arctis GameBuds 2.4G 接收器的 0xB0 状态帧（左右耳电量与连接状态）。"""
    opts = entry.get("options") or {}
    vid = _to_int(entry.get("vid"), 0x1038) or 0x1038
    pid = _to_int(entry.get("pid"), 0x230A) or 0x230A
    usage_page = _to_int(opts.get("usage_page"), 0xFFC0)
    usage = _to_int(opts.get("usage"), 0x0001)
    timeout_ms = max(200, _to_int(opts.get("timeout_ms"), 1100) or 1100)
    info = _hid.find_hid(vid=vid, pid=pid, usage_page=usage_page, usage=usage)
    if info is None or info["input_len"] < 7 or info["output_len"] < 2:
        return {"ok": False, "present": False,
                "error": f"未检测到 GameBuds 接收器 ({vid:04X}:{pid:04X})"}
    in_len, out_len = info["input_len"], info["output_len"]
    pkt = bytearray(out_len)
    pkt[0] = 0x00  # Windows HID 输出报告首字节为报告 ID
    pkt[1] = GAMEBUDS_CMD_STATUS
    try:
        handle = _hid.open_hid(info["path"], overlapped=True)
    except OSError as exc:
        return {"ok": False, "present": False, "error": f"无法打开 GameBuds 接收器: {exc}"}
    try:
        frame = _hid_query(handle, [bytes(pkt)], in_len, timeout_ms, 360,
                           lambda r: decode_gamebuds_status(r) is not None)
    except OSError as exc:
        return {"ok": False, "present": True, "error": f"读取 GameBuds 失败: {exc}"}
    finally:
        _hid.close_hid(handle)
    if frame is None:
        return {"ok": False, "present": True, "error": "接收器已连接，但耳机未响应状态查询"}
    parsed = decode_gamebuds_status(frame)
    if parsed is None:
        return {"ok": False, "present": True, "error": "GameBuds 状态帧解析失败"}
    return {"ok": True, "present": True, "online": True, **parsed}


def _probe_gamebuds_case(entry: Dict[str, Any], runtime: Dict[str, Any]) -> Dict[str, Any]:
    """读取赛睿寒冰豆充电盒（1038:230C，仅接入 USB 时枚举）的 0xB7 电量应答。"""
    opts = entry.get("options") or {}
    vid = _to_int(entry.get("vid"), 0x1038) or 0x1038
    pid = _to_int(entry.get("pid"), GAMEBUDS_CASE_PID) or GAMEBUDS_CASE_PID
    usage_page = _to_int(opts.get("usage_page"), 0xFFC0)
    usage = _to_int(opts.get("usage"), 0x0001)
    timeout_ms = max(200, _to_int(opts.get("timeout_ms"), 1100) or 1100)
    info = _hid.find_hid(vid=vid, pid=pid, usage_page=usage_page, usage=usage)
    if info is None or info["input_len"] < 4 or info["output_len"] < 2:
        return {"ok": False, "present": False,
                "error": f"未检测到充电盒 ({vid:04X}:{pid:04X}，需接入 USB)"}
    in_len, out_len = info["input_len"], info["output_len"]
    pkt = bytearray(out_len)
    pkt[0] = 0x00  # Windows HID 输出报告首字节为报告 ID
    pkt[1] = GAMEBUDS_CASE_CMD_BATTERY
    try:
        handle = _hid.open_hid(info["path"], overlapped=True)
    except OSError as exc:
        return {"ok": False, "present": False, "error": f"无法打开充电盒: {exc}"}
    try:
        frame = _hid_query(handle, [bytes(pkt)], in_len, timeout_ms, 360,
                           lambda r: decode_gamebuds_case_battery(r) is not None)
    except OSError as exc:
        return {"ok": False, "present": True, "error": f"读取充电盒失败: {exc}"}
    finally:
        _hid.close_hid(handle)
    if frame is None:
        return {"ok": False, "present": True, "error": "充电盒未响应电量查询"}
    parsed = decode_gamebuds_case_battery(frame)
    if parsed is None:
        return {"ok": False, "present": True, "error": "充电盒电量帧解析失败"}
    percent = int(parsed["percent"])
    full = percent >= 100
    return {
        "ok": True,
        "present": True,
        "online": True,
        "percent": percent,
        "charging": not full,
        "full": full,
        "status": "full" if full else "charging",
        "status_text": "已充满" if full else "充电中",
        "parts": [],
        "connection_mode": "wired",
        "connection_text": CONNECTION_TEXT["wired"],
        "wired_present": True,
        "protocol_label": "SteelSeries · 0xB7 充电盒电量帧",
    }


PROBES: Dict[str, Callable[[Dict[str, Any], Dict[str, Any]], Dict[str, Any]]] = {
    "compx_by": _probe_compx,
    "logitech_hidpp": _probe_logitech,
    "steelseries_gamebuds": _probe_gamebuds,
    "steelseries_gamebuds_case": _probe_gamebuds_case,
}


def _user_idle_seconds() -> float:
    """距上一次键盘/鼠标输入的秒数（非 Windows 或失败时返回 0）。"""
    if os.name != "nt":
        return 0.0
    try:
        import ctypes
        from ctypes import wintypes

        class _LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        user32 = ctypes.windll.user32
        user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
        user32.GetLastInputInfo.restype = wintypes.BOOL
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            return 0.0
        kernel32 = ctypes.windll.kernel32
        kernel32.GetTickCount.restype = wintypes.DWORD
        tick = int(kernel32.GetTickCount())
        return max(0.0, ((tick - int(info.dwTime)) & 0xFFFFFFFF) / 1000.0)
    except Exception:  # noqa: BLE001
        return 0.0


# ====================================================================== 监测器
class WirelessBatteryMonitor:
    """按配置轮询无线设备电量，维护最近一次成功读数与缓存快照。"""

    def __init__(
        self,
        config_path: Optional[str | Path] = None,
        probes: Optional[Dict[str, Callable[[Dict[str, Any], Dict[str, Any]], Dict[str, Any]]]] = None,
        idle_provider: Optional[Callable[[], float]] = None,
        wired_probe: Optional[Callable[[Dict[str, Any]], bool]] = None,
        settings_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        time_provider: Optional[Callable[[], float]] = None,
    ):
        self.config_path = Path(config_path) if config_path else DEFAULT_CONFIG_FILE
        self._probes = dict(PROBES)
        if probes:
            self._probes.update(probes)
        self._idle_provider = idle_provider or _user_idle_seconds
        self._wired_probe = wired_probe or wired_device_present
        self._settings_provider = settings_provider or _default_alert_settings
        self._clock = time_provider or time.time
        self._lock = threading.RLock()
        self._runtime: Dict[str, Dict[str, Any]] = {}
        self._last: Dict[str, Dict[str, Any]] = {}
        self._case_last: Dict[str, Dict[str, Any]] = {}
        self._alert_levels: Dict[str, str] = {}
        self._alert_last: Dict[str, float] = {}
        self._pending_alerts: List[Dict[str, Any]] = []
        self._entries = self._load_entries()
        self._snapshot = self._empty_snapshot()

    @staticmethod
    def _empty_snapshot() -> Dict[str, Any]:
        return {"updated_at": 0.0, "devices": [], "alerts": [],
                "thresholds": {"warning": LOW_BATTERY_WARNING, "critical": LOW_BATTERY_CRITICAL,
                               "repeat_minutes": LOW_BATTERY_REPEAT_MINUTES},
                "summary": {"total": 0, "online": 0, "charging": 0, "low": 0}}

    def _alert_settings(self) -> Dict[str, Any]:
        try:
            raw = self._settings_provider() or {}
        except Exception:  # noqa: BLE001
            raw = {}
        return _normalize_alert_settings(raw)

    def _load_entries(self) -> List[Dict[str, Any]]:
        items: Any = None
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                items = data.get("devices")
        except (OSError, ValueError):
            items = None
        if not isinstance(items, list) or not items:
            items = DEFAULT_DEVICES
        entries: List[Dict[str, Any]] = []
        for raw in items:
            if not isinstance(raw, dict) or not raw.get("id"):
                continue
            entries.append({**raw, "options": dict(raw.get("options") or {})})
        return entries

    @staticmethod
    def _base_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": str(entry.get("id", "")),
            "name": str(entry.get("name") or entry.get("id") or ""),
            "vendor": str(entry.get("vendor") or ""),
            "kind": str(entry.get("kind") or "other"),
            "protocol": str(entry.get("protocol") or ""),
            "protocol_label": str(entry.get("protocol_label") or ""),
            "connection": str(entry.get("connection") or ""),
            "hardware_id": str(entry.get("hardware_id") or ""),
            "connection_mode": "unknown",
            "connection_text": "",
            "wired_present": False,
            "present": False,
            "online": False,
            "percent": None,
            "charging": None,
            "full": False,
            "status": "unplugged",
            "status_text": "未检测到接收器",
            "stale": False,
            "parts": [],
            "case": None,
            "voltage_mv": None,
            "voltage": "",
            "model": "",
            "anc_text": "",
            "error": "",
            "alert_level": None,
            "alert_text": "",
            "updated_at": 0.0,
        }

    def devices(self) -> List[Dict[str, Any]]:
        """配置中的无线设备条目（副本）。"""
        return copy.deepcopy(self._entries)

    def _poll_case(self, dev_id: str, cfg: Dict[str, Any], now: float) -> Dict[str, Any]:
        """读取设备附属充电盒（如寒冰豆充电盒 1038:230C）的电量，合并到主设备条目的 ``case`` 字段。"""
        label = str(cfg.get("label") or "充电盒")
        unplugged_text = str(cfg.get("unplugged_text") or "未接入 USB")
        protocol_label = str(cfg.get("protocol_label") or "SteelSeries · 0xB7 充电盒电量帧")
        base: Dict[str, Any] = {
            "label": label,
            "present": False,
            "online": False,
            "percent": None,
            "charging": None,
            "full": False,
            "status": "unplugged",
            "status_text": unplugged_text,
            "stale": False,
            "error": "",
            "protocol_label": protocol_label,
            "updated_at": 0.0,
        }
        protocol = str(cfg.get("protocol") or "steelseries_gamebuds_case")
        probe = self._probes.get(protocol)
        if probe is None:
            return {**base, "status": "error", "status_text": "不支持的读取协议",
                    "error": f"未知电池协议: {protocol or '(空)'}"}
        sub_entry = {
            "vid": cfg.get("vid", "0x1038"),
            "pid": cfg.get("pid", GAMEBUDS_CASE_PID),
            "options": dict(cfg.get("options") or {}),
        }
        runtime = self._runtime.setdefault(f"{dev_id}#case", {})
        try:
            res = probe(sub_entry, runtime) or {"ok": False, "present": False, "error": "读取无返回"}
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "present": False, "error": f"读取失败: {exc}"}
        if res.get("ok"):
            full = bool(res.get("full"))
            charging = bool(res.get("charging")) and not full
            out = {
                **base,
                "present": True,
                "online": bool(res.get("online", True)),
                "percent": _clamp_percent(res.get("percent")),
                "charging": charging,
                "full": full,
                "status": str(res.get("status") or ("full" if full else "charging")),
                "status_text": str(res.get("status_text") or ("已充满" if full else "充电中")),
                "protocol_label": str(res.get("protocol_label") or protocol_label),
                "updated_at": now,
            }
            self._case_last[dev_id] = copy.deepcopy(out)
            return out
        error = str(res.get("error") or "")
        if not res.get("present"):
            self._case_last.pop(dev_id, None)
            return {**base, "error": error}
        last = self._case_last.get(dev_id)
        if last is not None:
            out = copy.deepcopy(last)
            out.update({"online": False, "stale": True, "error": error})
            return out
        return {**base, "present": True, "online": False, "status": "offline",
                "status_text": "充电盒未响应", "error": error}

    def _poll_device(self, entry: Dict[str, Any], now: float) -> Dict[str, Any]:
        out = self._poll_device_core(entry, now)
        case_cfg = entry.get("case")
        if isinstance(case_cfg, dict):
            out["case"] = self._poll_case(out["id"], case_cfg, now)
        return out

    def _poll_device_core(self, entry: Dict[str, Any], now: float) -> Dict[str, Any]:
        base = self._base_entry(entry)
        dev_id = base["id"]
        protocol = base["protocol"]
        runtime = self._runtime.setdefault(dev_id, {})
        last = self._last.get(dev_id)
        # 1) 优先检测 USB 有线模式：键盘自动切到有线/鼠标接数据线后，2.4G 接收器不再回应电量查询
        wired = False
        try:
            wired = bool(self._wired_probe(entry))
        except Exception:  # noqa: BLE001
            wired = False
        if wired:
            self._alert_levels.pop(dev_id, None)
            self._alert_last.pop(dev_id, None)
            wired_cfg = entry.get("wired") if isinstance(entry.get("wired"), dict) else {}
            return {
                **base,
                "present": True,
                "online": True,
                "status": "wired",
                "status_text": "有线连接（USB）",
                "connection_mode": "wired",
                "connection_text": CONNECTION_TEXT["wired"],
                "protocol_label": str(wired_cfg.get("label") or "USB 有线"),
                "wired_present": True,
                "model": _format_model(runtime.get("model")),
                "updated_at": now,
            }
        # 2) 空闲时跳过会唤醒键盘的查询，避免阻止键盘进入休眠
        if protocol == "compx_by" and last is not None:
            try:
                idle = float(self._idle_provider() or 0.0)
            except Exception:  # noqa: BLE001
                idle = 0.0
            if idle >= IDLE_SKIP_SECONDS:
                return copy.deepcopy(last)
        probe = self._probes.get(protocol)
        if probe is None:
            return {**base, "status": "error", "status_text": "不支持的读取协议",
                    "error": f"未知电池协议: {protocol or '(空)'}"}
        try:
            res = probe(entry, runtime) or {"ok": False, "present": False, "error": "读取无返回"}
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "present": False, "error": f"读取失败: {exc}"}
        if res.get("ok"):
            voltage_mv = _to_int(res.get("voltage_mv"), None)
            out = {
                **base,
                "present": True,
                "online": bool(res.get("online", True)),
                "connection_mode": str(res.get("connection_mode") or "wireless"),
                "connection_text": str(res.get("connection_text") or CONNECTION_TEXT["wireless"]),
                "wired_present": bool(res.get("wired_present", False)),
                "percent": _clamp_percent(res.get("percent")),
                "charging": res.get("charging") if res.get("charging") is None else bool(res.get("charging")),
                "full": bool(res.get("full")),
                "status": str(res.get("status") or "discharging"),
                "status_text": str(res.get("status_text") or ""),
                "parts": copy.deepcopy(list(res.get("parts") or [])),
                "voltage_mv": voltage_mv,
                "voltage": f"{voltage_mv / 1000.0:.2f} V" if voltage_mv else "",
                "model": str(res.get("model") or ""),
                "anc_text": str(res.get("anc_text") or ""),
                "protocol_label": str(res.get("protocol_label") or base["protocol_label"]),
                "updated_at": now,
            }
            if out["online"]:
                self._last[dev_id] = copy.deepcopy(out)
            return out
        error = str(res.get("error") or "")
        if not res.get("present"):
            return {**base, "present": False, "online": False, "status": "unplugged",
                    "connection_mode": "unplugged", "connection_text": CONNECTION_TEXT["unplugged"],
                    "status_text": str(entry.get("unplugged_text") or "未检测到接收器"),
                    "error": error}
        if last is not None:
            out = copy.deepcopy(last)
            out.update({
                "online": False,
                "stale": True,
                "status": "asleep",
                "status_text": "休眠 / 未唤醒（显示上次读数）",
                "connection_mode": "wireless",
                "connection_text": CONNECTION_TEXT["wireless"],
                "error": error,
            })
            return out
        return {**base, "present": True, "online": False, "status": "offline",
                "connection_mode": "wireless", "connection_text": CONNECTION_TEXT["wireless"],
                "status_text": "接收器已连接，设备未响应", "error": error}

    def poll(self) -> Dict[str, Any]:
        """立即重新读取所有设备并返回最新快照；按设置生成低电量提醒。

        低于 warning 阈值时提醒一次；低于 critical 阈值时首次立即提醒，
        之后持续处于 critical 期间按 repeat_minutes（默认 5 分钟）重复提醒。
        """
        with self._lock:
            now = float(self._clock())
            settings = self._alert_settings()
            warning = settings["warning_percent"]
            critical = settings["critical_percent"]
            repeat_minutes = settings["repeat_minutes"]
            repeat_seconds = settings["repeat_seconds"]
            devices = [self._poll_device(entry, now) for entry in self._entries]
            alerts: List[Dict[str, Any]] = []
            for device in devices:
                level = low_battery_level(device.get("percent"), device.get("charging") is True,
                                          warning=warning, critical=critical)
                device["alert_level"] = level
                device["alert_text"] = ""
                dev_id = device["id"]
                if level is None:
                    self._alert_levels.pop(dev_id, None)
                    self._alert_last.pop(dev_id, None)
                    continue
                prev = self._alert_levels.get(dev_id)
                last_emit = self._alert_last.get(dev_id)
                emit = False
                if prev is None:
                    emit = True
                elif level == "critical":
                    if prev != "critical":
                        emit = True
                    elif last_emit is None or (now - last_emit) >= repeat_seconds:
                        emit = True
                # 活动提醒时间保持为最近一次实际弹出时间：仅在新提醒/每 5 分钟重复时变化，
                # 前端据此判断是否需要再次弹出页内提示。
                emitted_at = now if emit else (last_emit if last_emit is not None else now)
                alert = build_battery_alert(device, level, emitted_at, warning=warning,
                                            critical=critical, repeat_minutes=repeat_minutes)
                device["alert_text"] = alert["message"]
                alerts.append(alert)
                self._alert_levels[dev_id] = level
                if emit:
                    self._alert_last[dev_id] = now
                    self._pending_alerts.append(alert)
            if len(self._pending_alerts) > 32:
                self._pending_alerts = self._pending_alerts[-32:]
            low = sum(1 for d in devices
                      if d["percent"] is not None and d["percent"] < 20 and not d["charging"])
            snap = {
                "updated_at": now,
                "devices": devices,
                "alerts": alerts,
                "thresholds": {"warning": warning, "critical": critical,
                               "repeat_minutes": repeat_minutes},
                "summary": {
                    "total": len(devices),
                    "online": sum(1 for d in devices if d["online"]),
                    "charging": sum(1 for d in devices if d["charging"] is True),
                    "low": low,
                },
            }
            self._snapshot = snap
            return copy.deepcopy(snap)

    def consume_alerts(self) -> List[Dict[str, Any]]:
        """取出并清空自上次调用以来新产生的低电量提醒（供后台托盘通知使用）。"""
        with self._lock:
            out = copy.deepcopy(self._pending_alerts)
            self._pending_alerts.clear()
            return out

    def active_alerts(self) -> List[Dict[str, Any]]:
        """当前仍处于低电量状态的设备提醒列表。"""
        with self._lock:
            return copy.deepcopy(self._snapshot.get("alerts") or [])

    def snapshot(self, force: bool = False, max_age: float = SNAPSHOT_MAX_AGE) -> Dict[str, Any]:
        """返回电量快照；max_age 秒内的缓存直接复用（force=True 时强制重新读取）。"""
        with self._lock:
            snap = self._snapshot
            if not force and snap.get("updated_at") and (float(self._clock()) - snap["updated_at"]) < max_age:
                return copy.deepcopy(snap)
        return self.poll()


_DEFAULT_MONITOR: Optional[WirelessBatteryMonitor] = None
_MONITOR_LOCK = threading.Lock()


def default_monitor() -> WirelessBatteryMonitor:
    """进程级默认监测器（按 config/wireless_devices.json 加载设备列表）。"""
    global _DEFAULT_MONITOR
    with _MONITOR_LOCK:
        if _DEFAULT_MONITOR is None:
            _DEFAULT_MONITOR = WirelessBatteryMonitor()
        return _DEFAULT_MONITOR


def snapshot(force: bool = False, max_age: float = SNAPSHOT_MAX_AGE) -> Dict[str, Any]:
    """读取默认监测器的电量快照（面板 / CLI 共用）。"""
    return default_monitor().snapshot(force=force, max_age=max_age)


def consume_alerts() -> List[Dict[str, Any]]:
    """取出默认监测器尚未消费的低电量提醒。"""
    return default_monitor().consume_alerts()
