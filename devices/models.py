"""设备状态数据模型与参数校验。"""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from . import constants as C

HEX_COLOR_RE = re.compile(r"^#?([0-9A-Fa-f]{6})$")


def parse_color(value: str) -> Tuple[int, int, int]:
    """解析 #RRGGBB 或 'R G B' / 'R,G,B'，返回 (r,g,b)。"""
    if isinstance(value, (tuple, list)) and len(value) == 3:
        r, g, b = (int(x) for x in value)
    else:
        text = str(value).strip()
        m = HEX_COLOR_RE.match(text)
        if m:
            h = m.group(1)
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        else:
            parts = text.replace(",", " ").split()
            if len(parts) != 3:
                raise ValueError(f"颜色格式错误: {value}（应为 #RRGGBB 或 R G B）")
            r, g, b = (int(x) for x in parts)
    for name, v in (("R", r), ("G", g), ("B", b)):
        if not 0 <= v <= 255:
            raise ValueError(f"{name} 分量超出 0..255: {v}")
    return r, g, b


def color_to_hex(rgb: Tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _normalize_wave_colors(value: Any) -> List[str]:
    """校验波浪模式多色顺序列表（1..RGB_WAVE_COLORS_MAX 个 #RRGGBB）。"""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        items = [part for part in re.split(r"[,;\s]+", value.strip()) if part]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ValueError("波浪颜色应为颜色列表")
    if len(items) > C.RGB_WAVE_COLORS_MAX:
        raise ValueError(f"波浪颜色数量超出上限 {C.RGB_WAVE_COLORS_MAX}")
    colors: List[str] = []
    for item in items:
        r, g, b = parse_color(item)
        colors.append(color_to_hex((r, g, b)))
    return colors


def _normalize_color_list(value: Any, limit: int, label: str) -> List[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        items = [part for part in re.split(r"[,;\s]+", value.strip()) if part]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ValueError(f"{label}应为颜色列表")
    if len(items) > limit:
        raise ValueError(f"{label}数量超出上限 {limit}")
    colors: List[str] = []
    for item in items:
        r, g, b = parse_color(item)
        colors.append(color_to_hex((r, g, b)))
    return colors


def validate_rgb(
    mode: str = "static",
    color: str = "#FFFFFF",
    brightness: int = 100,
    speed: int = 5,
    direction: str = "forward",
    led_count: int = 1,
    wave_colors: Any = None,
    led_colors: Any = None,
    **_: Any,
) -> Dict[str, Any]:
    """校验 RGB 参数并归一化，超出范围直接报错。"""
    m = C.RGBMode(mode)
    r, g, b = parse_color(color)
    if not C.RGB_BRIGHTNESS_MIN <= brightness <= C.RGB_BRIGHTNESS_MAX:
        raise ValueError(f"亮度超出 {C.RGB_BRIGHTNESS_MIN}..{C.RGB_BRIGHTNESS_MAX}%: {brightness}")
    if not C.RGB_SPEED_MIN <= speed <= C.RGB_SPEED_MAX:
        raise ValueError(f"速度超出 {C.RGB_SPEED_MIN}..{C.RGB_SPEED_MAX}: {speed}")
    d = C.Direction(direction)
    if not C.RGB_LED_COUNT_MIN <= led_count <= C.RGB_LED_COUNT_MAX:
        raise ValueError(f"灯珠数超出 {C.RGB_LED_COUNT_MIN}..{C.RGB_LED_COUNT_MAX}: {led_count}")
    palette = _normalize_wave_colors(wave_colors)
    led_palette = _normalize_color_list(led_colors, C.RGB_LED_COLORS_MAX, "逐灯颜色")
    return {
        "mode": m.value,
        "color": color_to_hex((r, g, b)),
        "brightness": int(brightness),
        "speed": int(speed),
        "direction": d.value,
        "led_count": int(led_count),
        "wave_colors": palette,
        "led_colors": led_palette,
    }


def validate_curve(curve: List[List[int]]) -> List[List[int]]:
    """校验风机曲线：2..8 点，温度严格递增，占空比随温度单调不减且在 0..100。"""
    if not C.FAN_CURVE_POINTS_MIN <= len(curve) <= C.FAN_CURVE_POINTS_MAX:
        raise ValueError(f"曲线点数需在 {C.FAN_CURVE_POINTS_MIN}..{C.FAN_CURVE_POINTS_MAX} 之间")
    result: List[List[int]] = []
    prev_temp = -1
    prev_duty = -1
    for point in curve:
        if len(point) != 2:
            raise ValueError("曲线点格式应为 [温度°C, 占空比%]")
        temp, duty = int(point[0]), int(point[1])
        if not C.FAN_CURVE_TEMP_MIN <= temp <= C.FAN_CURVE_TEMP_MAX:
            raise ValueError(f"曲线温度超出 {C.FAN_CURVE_TEMP_MIN}..{C.FAN_CURVE_TEMP_MAX}°C: {temp}")
        if not C.FAN_DUTY_MIN <= duty <= C.FAN_DUTY_MAX:
            raise ValueError(f"曲线占空比超出 {C.FAN_DUTY_MIN}..{C.FAN_DUTY_MAX}%: {duty}")
        if temp <= prev_temp:
            raise ValueError("曲线温度必须严格递增（后一项温度不能低于前一项）")
        if duty < prev_duty:
            raise ValueError("曲线占空比不能随温度下降（后一项占空比不能低于前一项）")
        prev_temp = temp
        prev_duty = duty
        result.append([temp, duty])
    return result


def validate_fan(
    strategy: str = "balanced",
    duty: int = 50,
    curve: Optional[List[List[int]]] = None,
    stop_temp: int = 0,
    hysteresis: int = 3,
    min_duty: int = 20,
    **_: Any,
) -> Dict[str, Any]:
    s = C.FanStrategy(strategy)
    if not C.FAN_DUTY_MIN <= duty <= C.FAN_DUTY_MAX:
        raise ValueError(f"占空比超出 {C.FAN_DUTY_MIN}..{C.FAN_DUTY_MAX}%: {duty}")
    if not C.FAN_STOP_TEMP_MIN <= stop_temp <= C.FAN_STOP_TEMP_MAX:
        raise ValueError(f"停转温度超出 {C.FAN_STOP_TEMP_MIN}..{C.FAN_STOP_TEMP_MAX}°C: {stop_temp}")
    if not C.FAN_HYSTERESIS_MIN <= hysteresis <= C.FAN_HYSTERESIS_MAX:
        raise ValueError(f"滞回超出 {C.FAN_HYSTERESIS_MIN}..{C.FAN_HYSTERESIS_MAX}°C: {hysteresis}")
    if not C.FAN_MIN_DUTY_MIN <= min_duty <= C.FAN_MIN_DUTY_MAX:
        raise ValueError(f"最低占空比超出 {C.FAN_MIN_DUTY_MIN}..{C.FAN_MIN_DUTY_MAX}%: {min_duty}")
    if curve is None:
        curve = C.FAN_CURVES.get(s.value, C.FAN_CURVES["balanced"])
    return {
        "strategy": s.value,
        "duty": int(duty),
        "curve": validate_curve(curve),
        "stop_temp": int(stop_temp),
        "hysteresis": int(hysteresis),
        "min_duty": int(min_duty),
    }


def validate_gpu_curve(curve: List[List[int]]) -> List[List[int]]:
    """校验 GPU 风扇温控曲线：2..8 点，温度严格递增且在范围内，转速 0..100。"""
    if not C.GPU_OC_FAN_CURVE_POINTS_MIN <= len(curve) <= C.GPU_OC_FAN_CURVE_POINTS_MAX:
        raise ValueError(
            f"GPU 风扇曲线点数需在 {C.GPU_OC_FAN_CURVE_POINTS_MIN}..{C.GPU_OC_FAN_CURVE_POINTS_MAX} 之间")
    result: List[List[int]] = []
    prev_temp = -1
    for point in curve:
        if len(point) != 2:
            raise ValueError("GPU 风扇曲线点格式应为 [温度°C, 转速%]")
        temp, speed = int(point[0]), int(point[1])
        if not C.GPU_OC_FAN_CURVE_TEMP_MIN <= temp <= C.GPU_OC_FAN_CURVE_TEMP_MAX:
            raise ValueError(
                f"GPU 风扇曲线温度超出 {C.GPU_OC_FAN_CURVE_TEMP_MIN}..{C.GPU_OC_FAN_CURVE_TEMP_MAX}°C: {temp}")
        if not C.GPU_OC_FAN_SPEED_MIN <= speed <= C.GPU_OC_FAN_SPEED_MAX:
            raise ValueError(
                f"GPU 风扇曲线转速超出 {C.GPU_OC_FAN_SPEED_MIN}..{C.GPU_OC_FAN_SPEED_MAX}%: {speed}")
        if temp <= prev_temp:
            raise ValueError("GPU 风扇曲线温度必须严格递增")
        prev_temp = temp
        result.append([temp, speed])
    return result


def validate_gpu_oc(
    core_offset: int = 0,
    mem_offset: int = 0,
    voltage: int = 100,
    power_limit: int = 100,
    temp_limit: int = C.GPU_OC_TEMP_DEFAULT,
    safety_seconds: int = C.GPU_OC_SAFETY_DEFAULT,
    fan_mode: str = "auto",
    fan_speed: int = C.GPU_OC_FAN_SPEED_DEFAULT,
    fan_stop: bool = False,
    fan_curve: Optional[List[List[int]]] = None,
    **_: Any,
) -> Dict[str, Any]:
    """校验 GPU 超频参数并归一化（核心/显存偏移、电压%、功耗%、温度上限、安全时间、风扇）。"""
    def _int(name: str, value: Any) -> int:
        try:
            if isinstance(value, bool):
                raise ValueError
            return int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name} 必须为整数: {value}")

    core = _int("核心频率偏移", core_offset)
    mem = _int("显存频率偏移", mem_offset)
    volt = _int("电压百分比", voltage)
    power = _int("功耗上限", power_limit)
    temp = _int("温度上限", temp_limit)
    safety = _int("安全时间", safety_seconds)
    fan_spd = _int("风扇转速", fan_speed)
    if not C.GPU_OC_CORE_OFFSET_MIN <= core <= C.GPU_OC_CORE_OFFSET_MAX:
        raise ValueError(
            f"核心频率偏移超出 {C.GPU_OC_CORE_OFFSET_MIN}..{C.GPU_OC_CORE_OFFSET_MAX} MHz: {core}")
    if not C.GPU_OC_MEM_OFFSET_MIN <= mem <= C.GPU_OC_MEM_OFFSET_MAX:
        raise ValueError(
            f"显存频率偏移超出 {C.GPU_OC_MEM_OFFSET_MIN}..{C.GPU_OC_MEM_OFFSET_MAX} MHz: {mem}")
    if not C.GPU_OC_VOLTAGE_MIN <= volt <= C.GPU_OC_VOLTAGE_MAX:
        raise ValueError(
            f"电压百分比超出 {C.GPU_OC_VOLTAGE_MIN}..{C.GPU_OC_VOLTAGE_MAX}%: {volt}")
    if not C.GPU_OC_POWER_MIN <= power <= C.GPU_OC_POWER_MAX:
        raise ValueError(f"功耗上限超出 {C.GPU_OC_POWER_MIN}..{C.GPU_OC_POWER_MAX}%: {power}")
    if not C.GPU_OC_TEMP_MIN <= temp <= C.GPU_OC_TEMP_MAX:
        raise ValueError(f"温度上限超出 {C.GPU_OC_TEMP_MIN}..{C.GPU_OC_TEMP_MAX}°C: {temp}")
    if not C.GPU_OC_SAFETY_MIN <= safety <= C.GPU_OC_SAFETY_MAX:
        raise ValueError(f"安全时间超出 {C.GPU_OC_SAFETY_MIN}..{C.GPU_OC_SAFETY_MAX} 秒: {safety}")
    if fan_mode not in C.GPU_OC_FAN_MODES:
        raise ValueError(f"未知 GPU 风扇模式: {fan_mode}（可选: {', '.join(C.GPU_OC_FAN_MODES)}）")
    if not C.GPU_OC_FAN_SPEED_MIN <= fan_spd <= C.GPU_OC_FAN_SPEED_MAX:
        raise ValueError(
            f"风扇转速超出 {C.GPU_OC_FAN_SPEED_MIN}..{C.GPU_OC_FAN_SPEED_MAX}%: {fan_spd}")
    curve = C.GPU_OC_FAN_CURVE_DEFAULT if fan_curve is None else fan_curve
    if not isinstance(curve, (list, tuple)):
        raise ValueError("fan_curve 必须为 [[温度°C, 转速%], ...] 列表")
    return {
        "core_offset": core,
        "mem_offset": mem,
        "voltage": volt,
        "power_limit": power,
        "temp_limit": temp,
        "safety_seconds": safety,
        "fan_mode": fan_mode,
        "fan_speed": fan_spd,
        "fan_stop": bool(fan_stop),
        "fan_curve": validate_gpu_curve([list(p) for p in curve]),
    }


def compute_gpu_fan_speed(target: Dict[str, Any], temp: float) -> Optional[int]:
    """按 GPU 风扇模式计算目标转速 %；auto 返回 None（交给驱动自动策略）。"""
    mode = target.get("fan_mode", "auto")
    if mode == "auto":
        return None
    fan_stop = bool(target.get("fan_stop", False))
    if mode == "manual":
        speed = int(target.get("fan_speed", C.GPU_OC_FAN_SPEED_DEFAULT))
    else:
        curve = target.get("fan_curve") or C.GPU_OC_FAN_CURVE_DEFAULT
        speed = interpolate_curve(curve, float(temp))
    if not fan_stop:
        speed = max(speed, C.GPU_OC_FAN_MIN_SPIN)
    return int(clamp(speed, C.GPU_OC_FAN_SPEED_MIN, C.GPU_OC_FAN_SPEED_MAX))


@dataclass
class DeviceDescriptor:
    id: str
    name: str
    category: C.Category
    vendor: str
    adapter: str
    connection: str = ""
    hardware_id: str = ""
    options: Dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    support_id: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DeviceDescriptor":
        return cls(
            id=data["id"],
            name=data["name"],
            category=C.Category(data["category"]),
            vendor=data.get("vendor", ""),
            adapter=data["adapter"],
            connection=data.get("connection", ""),
            hardware_id=data.get("hardware_id", ""),
            options=data.get("options", {}),
            enabled=data.get("enabled", True),
            support_id=data.get("support_id", ""),
        )

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["category"] = self.category.value
        return d


@dataclass
class DeviceStatus:
    descriptor: DeviceDescriptor
    online: bool = False
    mode: str = "bridge"       # real | bridge | simulated | offline
    last_error: str = ""
    last_sync: float = 0.0
    telemetry: Dict[str, Any] = field(default_factory=dict)
    target: Dict[str, Any] = field(default_factory=dict)
    actual: Dict[str, Any] = field(default_factory=dict)

    def note(self, message: str) -> None:
        self.last_error = message

    def synced_now(self) -> None:
        self.last_sync = time.time()

    @property
    def age(self) -> float:
        return 0.0 if not self.last_sync else time.time() - self.last_sync


def _parse_lcd_items(value: Any, allowed: tuple, default: tuple, label: str = "显示项") -> List[str]:
    if value is None or value == "":
        items = list(default)
    elif isinstance(value, str):
        raw = value.replace("，", ",")
        items = [x.strip().lower() for part in raw.split(",") for x in part.split() if x.strip()]
    elif isinstance(value, (list, tuple)):
        items = [str(x).strip().lower() for x in value if str(x).strip()]
    else:
        raise ValueError(f"{label}必须为列表或逗号分隔字符串")
    for item in items:
        if item not in allowed:
            raise ValueError(f"未知{label}: {item}（可选: {', '.join(allowed)}）")
    seen: set = set()
    return [x for x in items if not (x in seen or seen.add(x))]


def _parse_lcd_list(value: Any, label: str) -> List[Any]:
    if isinstance(value, str):
        raw = value.replace("，", ",")
        return [x.strip() for part in raw.split(",") for x in part.split() if x.strip()]
    if isinstance(value, (list, tuple)):
        return [x for x in value]
    raise ValueError(f"{label}格式无效")


def _normalize_font_family(value: Any) -> str:
    """字体族名称：空 = 默认；预设名称统一大小写；其余允许任意系统字体（最多 64 字符）。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    if len(raw) > 64:
        raise ValueError("字体名称过长（最多 64 字符）")
    fam_map = {f.lower(): f for f in C.LCD_FONT_FAMILIES if f}
    return fam_map.get(raw.lower(), raw)


def _parse_lcd_source_map(value: Any, label: str) -> Dict[str, str]:
    """解析监控项采集源覆盖：{cpu/gpu/ram/fan: 采集源}，空值表示沿用默认组合源。"""
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ValueError(f"{label}格式无效") from None
    if not isinstance(value, dict):
        raise ValueError(f"{label}格式无效")
    out: Dict[str, str] = {}
    for raw_key, raw_val in value.items():
        key = str(raw_key or "").strip().lower()
        if key not in C.LCD_MONITOR_ITEM_KEYS:
            raise ValueError(f"未知监控项: {key}")
        src = str(raw_val or "").strip().lower()
        if not src:
            continue
        if src not in C.LCD_MONITOR_SOURCE_KEYS:
            raise ValueError(f"未知采集源: {src}（可选: {', '.join(C.LCD_MONITOR_SOURCE_KEYS)}）")
        out[key] = src
    return out


def _parse_lcd_device_map(value: Any, label: str) -> Dict[str, str]:
    """解析监控项设备选择：{cpu/gpu/ram/fan: 设备ID}，空值表示默认（GPU1/内存平均值/默认风扇）。"""
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ValueError(f"{label}格式无效") from None
    if not isinstance(value, dict):
        raise ValueError(f"{label}格式无效")
    out: Dict[str, str] = {}
    for raw_key, raw_val in value.items():
        key = str(raw_key or "").strip().lower()
        if key not in C.LCD_MONITOR_ITEM_KEYS:
            raise ValueError(f"未知监控项: {key}")
        dev = str(raw_val or "").strip()
        if not dev:
            continue
        if len(dev) > 120:
            raise ValueError(f"{label}设备 ID 过长: {key}")
        out[key] = dev
    return out


def _parse_lcd_font_items(value: Any) -> Dict[str, Dict[str, Any]]:
    """解析各行字体覆盖：{行键: {font_family/font_bold/font_italic/font_size}}，未设置沿用全局。"""
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ValueError("行字体设置格式无效") from None
    if not isinstance(value, dict):
        raise ValueError("行字体设置格式无效")
    allowed = set(C.LCD_FONT_LINE_KEYS)
    out: Dict[str, Dict[str, Any]] = {}
    for raw_key, raw_val in value.items():
        key = str(raw_key or "").strip()
        if key not in allowed:
            raise ValueError(f"未知行字体键: {key}")
        if not isinstance(raw_val, dict):
            raise ValueError(f"行字体设置格式无效: {key}")
        entry: Dict[str, Any] = {}
        raw_fam = raw_val.get("font_family", raw_val.get("family", ""))
        fam = _normalize_font_family(raw_fam)
        if fam:
            entry["font_family"] = fam
        if "font_bold" in raw_val or "bold" in raw_val:
            b = raw_val.get("font_bold", raw_val.get("bold"))
            if isinstance(b, str):
                b = b.strip().lower() in ("1", "true", "yes", "on", "粗体")
            entry["font_bold"] = bool(b)
        if "font_italic" in raw_val or "italic" in raw_val:
            it = raw_val.get("font_italic", raw_val.get("italic"))
            if isinstance(it, str):
                it = it.strip().lower() in ("1", "true", "yes", "on", "斜体")
            entry["font_italic"] = bool(it)
        if "font_size" in raw_val or "size" in raw_val:
            raw_sz = raw_val.get("font_size", raw_val.get("size"))
            try:
                sz = int(round(float(raw_sz)))
            except (TypeError, ValueError):
                raise ValueError(f"行字体大小无效: {key}") from None
            if not C.LCD_FONT_LINE_SIZE_MIN <= sz <= C.LCD_FONT_LINE_SIZE_MAX:
                raise ValueError(
                    f"行字体大小必须为 {C.LCD_FONT_LINE_SIZE_MIN}..{C.LCD_FONT_LINE_SIZE_MAX}%: {sz}")
            if sz != 100:
                entry["font_size"] = sz
        if entry:
            out[key] = entry
    return out


def validate_lcd(
    content: str = "clock",
    text: str = "MXDex",
    brightness: int = 60,
    fps: int = 10,
    rotation: int = 0,
    timeout: int = 0,
    theme_color: str = "#00E5FF",
    gauge: int = 50,
    gauge_source: str = "manual",
    media_path: str = "",
    resolution: str = "warframe_320",
    pixel_order: str = "rgb565_le",
    invert_rgb565: bool = False,
    text_align: str = "center",
    info_title: str = "MXDEX SYSTEM",
    info_items: Any = None,
    clock_items: Any = None,
    monitor_title: str = "SYSTEM MONITOR",
    monitor_items: Any = None,
    gauge_count: int = 1,
    gauge_sources: Any = None,
    gauge_values: Any = None,
    gauge_fan_ids: Any = None,
    media_fit: str = "cover",
    media_items: Any = None,
    font_scale: int = 100,
    font_family: str = "",
    font_bold: bool = True,
    font_italic: bool = False,
    font_items: Any = None,
    info_sources: Any = None,
    monitor_sources: Any = None,
    info_devices: Any = None,
    monitor_devices: Any = None,
    gauge_devices: Any = None,
    **_: Any,
) -> Dict[str, Any]:
    c = C.LCDContent(content)
    if not C.LCD_BRIGHTNESS_MIN <= brightness <= C.LCD_BRIGHTNESS_MAX:
        raise ValueError(f"屏幕亮度超出 {C.LCD_BRIGHTNESS_MIN}..{C.LCD_BRIGHTNESS_MAX}%: {brightness}")
    if not C.LCD_FPS_MIN <= fps <= C.LCD_FPS_MAX:
        raise ValueError(f"刷新率超出 {C.LCD_FPS_MIN}..{C.LCD_FPS_MAX} fps: {fps}")
    if rotation not in C.LCD_ROTATIONS:
        raise ValueError(f"旋转角度必须为 {C.LCD_ROTATIONS}: {rotation}")
    if not C.LCD_TIMEOUT_MIN <= timeout <= C.LCD_TIMEOUT_MAX:
        raise ValueError(f"熄屏超时超出 {C.LCD_TIMEOUT_MIN}..{C.LCD_TIMEOUT_MAX} 分钟: {timeout}")
    text = str(text if text is not None else "MXDex")
    text_max = (C.LCD_TEXT_TEMPLATE_MAX_LEN
                if c in (C.LCDContent.TEXT, C.LCDContent.IMAGE, C.LCDContent.GIF, C.LCDContent.VIDEO)
                else C.LCD_TEXT_MAX_LEN)
    if len(text) > text_max:
        raise ValueError(f"文本长度超过 {text_max} 字符")
    if text_align not in C.LCD_TEXT_ALIGNS:
        raise ValueError(f"文字对齐必须为 {C.LCD_TEXT_ALIGNS}: {text_align}")
    info_title = str(info_title if info_title is not None else "MXDEX SYSTEM")
    if len(info_title) > C.LCD_INFO_TITLE_MAX_LEN:
        raise ValueError(f"系统信息标题超过 {C.LCD_INFO_TITLE_MAX_LEN} 字符")
    items = _parse_lcd_items(info_items, C.LCD_INFO_ITEMS, C.LCD_INFO_DEFAULT_ITEMS, "系统信息显示项")
    clock_items_norm = _parse_lcd_items(clock_items, C.LCD_CLOCK_ITEMS,
                                        C.LCD_CLOCK_DEFAULT_ITEMS, "时钟显示项")
    monitor_title = str(monitor_title if monitor_title is not None else "SYSTEM MONITOR")
    if len(monitor_title) > C.LCD_MONITOR_TITLE_MAX_LEN:
        raise ValueError(f"系统监控标题超过 {C.LCD_MONITOR_TITLE_MAX_LEN} 字符")
    monitor_items_norm = _parse_lcd_items(monitor_items, C.LCD_MONITOR_ITEMS,
                                          C.LCD_MONITOR_DEFAULT_ITEMS, "系统监控显示项")
    media_items_norm = _parse_lcd_items(media_items, C.LCD_MEDIA_ITEMS,
                                        C.LCD_MEDIA_DEFAULT_ITEMS, "素材显示项")
    if media_fit not in C.LCD_MEDIA_FITS:
        raise ValueError(f"素材填充方式必须为 {C.LCD_MEDIA_FITS}: {media_fit}")
    try:
        font_scale_int = int(font_scale)
    except (TypeError, ValueError):
        raise ValueError(f"字体大小无效: {font_scale}") from None
    if not C.LCD_FONT_SCALE_MIN <= font_scale_int <= C.LCD_FONT_SCALE_MAX:
        raise ValueError(f"字体大小必须为 {C.LCD_FONT_SCALE_MIN}..{C.LCD_FONT_SCALE_MAX}%: {font_scale}")
    font_family_out = _normalize_font_family(font_family)
    font_bold_out = bool(font_bold)
    font_italic_out = bool(font_italic)
    font_items_out = _parse_lcd_font_items(font_items)
    info_sources_out = _parse_lcd_source_map(info_sources, "系统信息采集源")
    monitor_sources_out = _parse_lcd_source_map(monitor_sources, "系统监控采集源")
    info_devices_out = _parse_lcd_device_map(info_devices, "系统信息设备来源")
    monitor_devices_out = _parse_lcd_device_map(monitor_devices, "系统监控设备来源")
    if not C.LCD_GAUGE_MIN <= gauge <= C.LCD_GAUGE_MAX:
        raise ValueError(f"仪表值超出 {C.LCD_GAUGE_MIN}..{C.LCD_GAUGE_MAX}: {gauge}")
    gs = C.LCDGaugeSource(gauge_source)
    try:
        gauge_count_int = int(gauge_count)
    except (TypeError, ValueError):
        raise ValueError(f"仪表数量无效: {gauge_count}") from None
    if not 1 <= gauge_count_int <= C.LCD_GAUGE_MAX_COUNT:
        raise ValueError(f"仪表数量必须为 1..{C.LCD_GAUGE_MAX_COUNT}: {gauge_count}")
    valid_sources = [g.value for g in C.LCDGaugeSource]
    if gauge_sources is None or gauge_sources == "":
        first = gs.value
        pool = [s for s in ("cpu_temp", "gpu_temp", "cpu_usage", "gpu_usage",
                            "ram_usage", "fan_rpm", "manual") if s != first]
        sources = [first] + pool[: max(0, gauge_count_int - 1)]
    else:
        sources = [str(x).strip().lower() for x in _parse_lcd_list(gauge_sources, "仪表数据源列表") if str(x).strip()]
        if not sources:
            raise ValueError("至少需要一个仪表数据源")
        for src in sources:
            if src not in valid_sources:
                raise ValueError(f"未知仪表数据源: {src}（可选: {', '.join(valid_sources)}）")
        if len(sources) < gauge_count_int:
            sources = sources + [sources[-1]] * (gauge_count_int - len(sources))
        sources = sources[:gauge_count_int]
    if gauge_values is None or gauge_values == "":
        gauge_int = int(gauge)
        gauge_vals = [gauge_int] * gauge_count_int
    else:
        raw_vals = _parse_lcd_list(gauge_values, "仪表值列表")
        if not raw_vals:
            raise ValueError("至少需要一个仪表值")
        gauge_vals = []
        for raw in raw_vals:
            try:
                iv = int(round(float(raw)))
            except (TypeError, ValueError):
                raise ValueError(f"仪表值无效: {raw}") from None
            if not C.LCD_GAUGE_MIN <= iv <= C.LCD_GAUGE_MAX:
                raise ValueError(f"仪表值超出 {C.LCD_GAUGE_MIN}..{C.LCD_GAUGE_MAX}: {iv}")
            gauge_vals.append(iv)
        if len(gauge_vals) < gauge_count_int:
            gauge_vals = gauge_vals + [gauge_vals[-1]] * (gauge_count_int - len(gauge_vals))
        gauge_vals = gauge_vals[:gauge_count_int]
    if gauge_fan_ids is None or gauge_fan_ids == "":
        gauge_fan_list = [""] * gauge_count_int
    else:
        raw_fans = _parse_lcd_list(gauge_fan_ids, "仪表风扇来源列表")
        gauge_fan_list = []
        for raw in raw_fans[:gauge_count_int]:
            fid = str(raw or "").strip()
            if len(fid) > 120:
                raise ValueError("仪表风扇来源 ID 过长")
            gauge_fan_list.append(fid)
        while len(gauge_fan_list) < gauge_count_int:
            gauge_fan_list.append("")
    if gauge_devices is None or gauge_devices == "":
        gauge_dev_list = [""] * gauge_count_int
    else:
        raw_devs = _parse_lcd_list(gauge_devices, "仪表设备来源列表")
        gauge_dev_list = []
        for raw in raw_devs[:gauge_count_int]:
            did = str(raw or "").strip()
            if len(did) > 120:
                raise ValueError("仪表设备来源 ID 过长")
            gauge_dev_list.append(did)
        while len(gauge_dev_list) < gauge_count_int:
            gauge_dev_list.append("")
    media_path = str(media_path or "").strip()
    if len(media_path) > 1024:
        raise ValueError("素材路径过长")
    if resolution not in C.LCD_RESOLUTIONS:
        raise ValueError(f"未知分辨率档位: {resolution}")
    if pixel_order not in ("rgb565_le", "rgb565_be"):
        raise ValueError("pixel_order 必须为 rgb565_le 或 rgb565_be")
    raw_theme = str(theme_color or "").strip().lower()
    if raw_theme == "rainbow":
        theme_out = "rainbow"
    elif raw_theme in ("follow_rgb", "follow", "rgb"):
        theme_out = "follow_rgb"
    else:
        _, _, _ = parse_color(theme_color)
        theme_out = color_to_hex(parse_color(theme_color))
    return {
        "content": c.value,
        "text": text,
        "text_align": text_align,
        "info_title": info_title,
        "info_items": items,
        "clock_items": clock_items_norm,
        "monitor_title": monitor_title,
        "monitor_items": monitor_items_norm,
        "gauge_count": gauge_count_int,
        "gauge_sources": sources,
        "gauge_values": gauge_vals,
        "gauge_fan_ids": gauge_fan_list,
        "gauge_devices": gauge_dev_list,
        "media_fit": media_fit,
        "media_items": media_items_norm,
        "font_scale": font_scale_int,
        "font_family": font_family_out,
        "font_bold": font_bold_out,
        "font_italic": font_italic_out,
        "font_items": font_items_out,
        "info_sources": info_sources_out,
        "monitor_sources": monitor_sources_out,
        "info_devices": info_devices_out,
        "monitor_devices": monitor_devices_out,
        "brightness": int(brightness),
        "fps": int(fps),
        "rotation": int(rotation),
        "timeout": int(timeout),
        "theme_color": theme_out,
        "gauge": gauge_vals[0],
        "gauge_source": sources[0],
        "media_path": media_path,
        "resolution": resolution,
        "pixel_order": pixel_order,
        "invert_rgb565": bool(invert_rgb565),
    }


def default_target(category: C.Category, descriptor: "DeviceDescriptor | None" = None) -> Dict[str, Any]:
    if category == C.Category.RGB:
        return validate_rgb()
    if category == C.Category.FAN:
        return validate_fan()
    if category == C.Category.GPU:
        return validate_gpu_oc()
    kwargs: Dict[str, Any] = {}
    if descriptor is not None:
        opts = descriptor.options or {}
        if opts.get("resolution") in C.LCD_RESOLUTIONS:
            kwargs["resolution"] = opts["resolution"]
        if opts.get("pixel_order") in ("rgb565_le", "rgb565_be"):
            kwargs["pixel_order"] = opts["pixel_order"]
        if opts.get("rotation") in C.LCD_ROTATIONS:
            kwargs["rotation"] = opts["rotation"]
    return validate_lcd(**kwargs)


def interpolate_curve(curve: List[List[int]], temp: float) -> int:
    """按分段线性插值计算给定温度下的占空比。"""
    if temp <= curve[0][0]:
        return int(curve[0][1])
    if temp >= curve[-1][0]:
        return int(curve[-1][1])
    for (t0, d0), (t1, d1) in zip(curve, curve[1:]):
        if t0 <= temp <= t1:
            ratio = (temp - t0) / (t1 - t0)
            return int(round(d0 + (d1 - d0) * ratio))
    return int(curve[-1][1])


def is_pump_name(name: str) -> bool:
    """仅按控制器名称判断是否为水冷水泵（包含「泵」或 Pump，忽略大小写）。"""
    text = str(name or "")
    return "泵" in text or "pump" in text.lower()


def compute_fan_duty(target: Dict[str, Any], temp: float, is_critical: bool = False,
                     min_floor: int = 0) -> int:
    """根据运行策略与当前温度计算目标占空比（含停转滞回与安全保护）。

    min_floor 用于水冷水泵等不可停转设备，保证最终占空比不低于该下限。
    """
    strategy = C.FanStrategy(target["strategy"])
    min_duty = int(target.get("min_duty", 20))
    stop_temp = int(target.get("stop_temp", 0))
    hyst = int(target.get("hysteresis", 3))
    floor = int(clamp(int(min_floor), C.FAN_DUTY_MIN, C.FAN_DUTY_MAX))

    if is_critical:
        return C.FAN_DUTY_MAX
    if strategy == C.FanStrategy.STOP:
        return max(C.FAN_DUTY_MIN, floor)
    if strategy == C.FanStrategy.MANUAL:
        return int(clamp(max(int(target["duty"]), floor),
                         C.FAN_DUTY_MIN, C.FAN_DUTY_MAX))
    if strategy == C.FanStrategy.AUTO:
        duty = interpolate_curve(target["curve"], temp)
    elif strategy == C.FanStrategy.SILENT:
        duty = interpolate_curve(C.FAN_CURVES["silent"], temp)
    elif strategy == C.FanStrategy.BALANCED:
        duty = interpolate_curve(C.FAN_CURVES["balanced"], temp)
    elif strategy == C.FanStrategy.PERFORMANCE:
        duty = interpolate_curve(C.FAN_CURVES["performance"], temp)
    else:  # CURVE
        duty = interpolate_curve(target["curve"], temp)

    if duty == 0 or (stop_temp and temp < stop_temp):
        return floor
    # 停转滞回：刚启动时不立即降回 0
    if stop_temp and temp < stop_temp + hyst and duty < min_duty:
        return floor
    return int(clamp(max(duty, min_duty, floor), C.FAN_DUTY_MIN, C.FAN_DUTY_MAX))
