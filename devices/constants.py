"""MXDexDeviceController 全局常量：参数范围、枚举与预设。

所有可调参数范围集中在此定义，UI、校验与适配器共用，保证边界一致。
"""
from __future__ import annotations

from enum import Enum


class Category(str, Enum):
    RGB = "rgb"
    FAN = "fan"
    LCD = "lcd"
    GPU = "gpu"


class RGBMode(str, Enum):
    OFF = "off"
    STATIC = "static"
    BREATHING = "breathing"
    RAINBOW = "rainbow"
    WAVE = "wave"
    MUSIC = "music"
    CUSTOM = "custom"
    FOLLOW = "follow"


class FanStrategy(str, Enum):
    AUTO = "auto"
    SILENT = "silent"
    BALANCED = "balanced"
    PERFORMANCE = "performance"
    CURVE = "curve"
    MANUAL = "manual"
    STOP = "stop"


class LCDContent(str, Enum):
    OFF = "off"
    CLOCK = "clock"
    SYSTEM_INFO = "system_info"
    SYSTEM_MONITOR = "system_monitor"
    TEXT = "text"
    RAINBOW = "rainbow"
    GAUGE = "gauge"
    IMAGE = "image"
    GIF = "gif"
    VIDEO = "video"


class LCDGaugeSource(str, Enum):
    MANUAL = "manual"
    CPU_TEMP = "cpu_temp"
    GPU_TEMP = "gpu_temp"
    CPU_USAGE = "cpu_usage"
    GPU_USAGE = "gpu_usage"
    RAM_USAGE = "ram_usage"
    RAM_TEMP = "ram_temp"
    FAN_RPM = "fan_rpm"


class Direction(str, Enum):
    FORWARD = "forward"
    REVERSE = "reverse"


# 面向用户展示的中文名称（API/配置仍使用英文枚举值）
RGB_MODE_LABELS = {
    RGBMode.OFF.value: "关闭",
    RGBMode.STATIC.value: "常亮",
    RGBMode.BREATHING.value: "呼吸",
    RGBMode.RAINBOW.value: "彩虹",
    RGBMode.WAVE.value: "波浪",
    RGBMode.MUSIC.value: "音乐律动",
    RGBMode.CUSTOM.value: "逐灯自定义",
    RGBMode.FOLLOW.value: "温度跟随",
}
DIRECTION_LABELS = {
    Direction.FORWARD.value: "正向",
    Direction.REVERSE.value: "反向",
}

# 音乐律动音频采集设置（面板可选值 / 显示名称 / 默认值）
MUSIC_SOURCE_TYPE_LABELS = {
    "device": "音频设备",
    "program": "音频程序",
}
MUSIC_BAND_OPTIONS = {
    "auto": "自动检测",
    "bass": "低音（20-250 Hz）",
    "low_mid": "中低音（250-500 Hz）",
    "mid": "中音（500-2000 Hz）",
    "high_mid": "中高音（2000-4000 Hz）",
    "high": "高音（4000-8000 Hz）",
}
MUSIC_COLOR_MODE_LABELS = {
    "single": "单色",
    "rainbow": "彩虹",
}
RGB_MUSIC_DEFAULTS = {
    "source_type": "device",
    "source_id": "",
    "band": "auto",
    "color_mode": "single",
    "min_brightness": 0,
    "max_brightness": 100,
}


def _enum_text(value: object) -> str:
    raw = getattr(value, "value", value)
    return "" if raw is None else str(raw).strip()


def rgb_mode_label(value: object) -> str:
    key = _enum_text(value).lower()
    return RGB_MODE_LABELS.get(key, key or "--")


def rgb_mode_value(text: object) -> str:
    key = _enum_text(text)
    lowered = key.lower()
    if lowered in RGB_MODE_LABELS:
        return lowered
    for value, label in RGB_MODE_LABELS.items():
        if label == key:
            return value
    raise ValueError(f"可选: {' / '.join(RGB_MODE_LABELS.values())}")


def direction_label(value: object) -> str:
    key = _enum_text(value).lower()
    return DIRECTION_LABELS.get(key, key or "--")


def direction_value(text: object) -> str:
    key = _enum_text(text)
    lowered = key.lower()
    if lowered in DIRECTION_LABELS:
        return lowered
    for value, label in DIRECTION_LABELS.items():
        if label == key:
            return value
    raise ValueError(f"可选: {' / '.join(DIRECTION_LABELS.values())}")


# ---------------- RGB 灯光参数范围 ----------------
RGB_COLOR_MIN = 0x000000
RGB_COLOR_MAX = 0xFFFFFF
RGB_BRIGHTNESS_MIN = 0            # 0%
RGB_BRIGHTNESS_MAX = 100          # 100%
RGB_SPEED_MIN = 1                 # 1 档（最慢）
RGB_SPEED_MAX = 10                # 10 档（最快）
RGB_LED_COUNT_MIN = 1
RGB_LED_COUNT_MAX = 80            # 华擎 5V ARGB 单针脚规格：WS2812B ≤80 颗 / 3A@5V / ≤2m
RGB_WAVE_COLORS_MIN = 1           # 波浪模式颜色顺序（1 个时按单色波浪渲染）
RGB_WAVE_COLORS_MAX = 8           # 波浪模式最多颜色数量
RGB_WAVE_DEFAULT_COLORS = ("#00E5FF", "#7C3AED", "#FF2D95")
RGB_LED_COLORS_MAX = RGB_LED_COUNT_MAX  # 逐灯自定义颜色数量上限（与灯珠数上限一致）
RGB_TRANSITION_MIN = 0            # ms
RGB_TRANSITION_MAX = 5000

# ---------------- 虚拟仿真设备规格 ----------------
VIRTUAL_FAN_RPM_MIN = 100         # 仿真风扇最大转速下限
VIRTUAL_FAN_RPM_MAX = 12000       # 仿真风扇最大转速上限
VIRTUAL_DEFAULT_MAX_RPM = 3000    # 与 FAN_RPM_MAX 一致
VIRTUAL_DEFAULT_RESOLUTION = "dv_320x240"
VIRTUAL_SPEC_KEYS = ("led_count", "max_rpm", "resolution")

# 七彩虹 V1 GPU 控制器映射（speed 1..10 -> 0..4）
GPU_V1_SPEED_STEPS = 5
GPU_V1_I2C_ADDR = 0x61
GPU_V1_I2C_PORT = 1
GPU_V1_HANDSHAKE = bytes([0xAA, 0xEF, 0x81, 0x02, 0x1C, 0x02])
GPU_V1_HEADER = bytes([0xAA, 0xEF, 0x12, 0x03])
GPU_V1_MODE_OFF = 0x00
GPU_V1_MODE_DIRECT = 0x01
GPU_V1_MODE_BREATHING = 0x02
GPU_V1_MODE_SPECTRUM = 0x03
GPU_V1_BREATHING_TIMING = (
    (0x02, 0x03, 0x02, 0x03),
    (0x01, 0x02, 0x01, 0x02),
    (0x01, 0x01, 0x01, 0x01),
    (0x03, 0x02, 0x03, 0x02),
    (0x02, 0x01, 0x02, 0x01),
)
# 本机已验证 PCI 子系统 10DE:2786 / 7377:1300
COLORFUL_GPU_V1_SUBSYS = 0x13007377

# 七彩虹 V2 GPU 控制器（RTX 40 系 Vulcan / 水神）：122 字节逐灯 Direct 帧（38 颗 LED），仅支持常亮
GPU_V2_HEADER = bytes([0xAA, 0xEF, 0x01, 0x04, 0x88, 0x26])
GPU_V2_HEADER_LEN = 6
GPU_V2_LED_COUNT = 38
GPU_V2_PACKET_LEN = GPU_V2_HEADER_LEN + GPU_V2_LED_COUNT * 3 + 2
# 已知使用 V2 控制器的子系统 ID（NVAPI subsys = (subdev << 16) | 0x7377）
# 握手无法区分 V1/V2，需按型号判定；可在 devices.json 的 options.protocol 强制 v1/v2
GPU_V2_SUBSYSTEMS = {
    0x12007377: "iGame GeForce RTX 4070 Vulcan OC-V",
    0x13007377: "iGame GeForce RTX 4070 Neptune OC-V",
    0x13017377: "iGame GeForce RTX 4090 Neptune OC-V",
}

# ---------------- GPU 超频调校参数范围（NVML） ----------------
GPU_OC_CORE_OFFSET_MIN = -500     # MHz，核心频率偏移
GPU_OC_CORE_OFFSET_MAX = 500
GPU_OC_MEM_OFFSET_MIN = -1000     # MHz，显存频率偏移
GPU_OC_MEM_OFFSET_MAX = 3000
GPU_OC_VOLTAGE_MIN = 50           # %（100 = 默认电压；当前 NVML/NVAPI 未暴露电压域时仅允许 100）
GPU_OC_VOLTAGE_MAX = 150
GPU_OC_VOLTAGE_DEFAULT = 100
GPU_OC_POWER_MIN = 50             # % of default TDP
GPU_OC_POWER_MAX = 150
GPU_OC_POWER_DEFAULT = 100
GPU_OC_TEMP_MIN = 60              # °C 温度上限
GPU_OC_TEMP_MAX = 95
GPU_OC_TEMP_DEFAULT = 84
GPU_OC_SAFETY_MIN = 0             # 秒（0 = 关闭自动回滚）
GPU_OC_SAFETY_MAX = 120
GPU_OC_SAFETY_DEFAULT = 20
GPU_OC_FAN_MODES = ("auto", "manual", "curve")
GPU_OC_FAN_SPEED_MIN = 0
GPU_OC_FAN_SPEED_MAX = 100
GPU_OC_FAN_SPEED_DEFAULT = 30
GPU_OC_FAN_MIN_SPIN = 30          # 未开启「风扇停转」时的最低转速 %
GPU_OC_FAN_CURVE_POINTS_MIN = 2
GPU_OC_FAN_CURVE_POINTS_MAX = 8
GPU_OC_FAN_CURVE_TEMP_MIN = 20
GPU_OC_FAN_CURVE_TEMP_MAX = 100
GPU_OC_FAN_CURVE_DEFAULT = [[45, 30], [60, 45], [75, 70], [85, 100]]
GPU_OC_FAN_CURVE_INTERVAL = 2.0   # 自定义曲线软件调速周期（秒）

# ---------------- 风扇控制参数范围 ----------------
FAN_DUTY_MIN = 0                  # 0%（停转）
FAN_DUTY_MAX = 100                # 100%（全速）
FAN_RPM_MIN = 0
FAN_RPM_MAX = 3000                # 常见 4-pin PWM 风扇上限
FAN_CURVE_POINTS_MIN = 2
FAN_CURVE_POINTS_MAX = 8
FAN_CURVE_TEMP_MIN = 20           # °C
FAN_CURVE_TEMP_MAX = 100          # °C
FAN_STOP_TEMP_MIN = 0             # 0 = 禁止停转
FAN_STOP_TEMP_MAX = 60            # °C
FAN_HYSTERESIS_MIN = 1            # °C
FAN_HYSTERESIS_MAX = 10           # °C
FAN_MIN_DUTY_MIN = 0
FAN_MIN_DUTY_MAX = 100
FAN_CRITICAL_TEMP = 85            # °C，超过后强制全速保护
FAN_PUMP_MIN_DUTY = 15            # 水冷水泵最低占空比（不可停转）
MONITOR_INTERVAL_MIN = 0.5        # 秒
MONITOR_INTERVAL_MAX = 10.0
DEVICE_NAME_MAX_LEN = 48          # 设备管理：自定义设备名长度上限

# 预设曲线（温度 °C -> 占空比 %）
FAN_CURVES = {
    "silent":      [(30, 0), (45, 25), (55, 35), (65, 50), (75, 70), (85, 100)],
    "balanced":    [(30, 20), (45, 35), (55, 50), (65, 65), (75, 85), (85, 100)],
    "performance": [(30, 40), (45, 55), (55, 70), (65, 85), (75, 100)],
}

# ---------------- 水冷显示屏参数范围 ----------------
LCD_RESOLUTIONS = {
    "bulk_960x540": (960, 540),    # 利民 Dynamic Vision 360 ARGB 5.5 寸（87AD Bulk · PM10/SUB7 · JPEG · 可竖屏 540x960）
    "warframe_320": (320, 320),    # 320×320 方屏（87AD PM 32 或 SCSI FBL 100）
    "dv_320x240": (320, 240),      # 利民寒冰堡垒 Frozen Warframe 2.4 寸（SCSI 0402:3922 FBL 50，线序 90° 预旋转）
    "dv_854x480": (854, 480),      # 宽屏 5 寸水冷屏（FBL 224）
    "square_480": (480, 480),      # 480×480 方屏（部分 Bulk 型号）
    "custom": (320, 240),
}
LCD_BRIGHTNESS_MIN = 0
LCD_BRIGHTNESS_MAX = 100
LCD_FPS_MIN = 1
LCD_FPS_MAX = 30
LCD_ROTATIONS = (0, 90, 180, 270)
LCD_TIMEOUT_MIN = 0               # 0 = 不熄屏
LCD_TIMEOUT_MAX = 60              # 分钟
LCD_TEXT_MAX_LEN = 64
LCD_TEXT_TEMPLATE_MAX_LEN = 512   # 「文本」内容支持多行模板与变量占位符
LCD_TEXT_ALIGNS = ("left", "center", "right")
LCD_INFO_ITEMS = ("title", "cpu", "gpu", "ram", "fan", "custom")  # 系统信息可自定义显示项
LCD_INFO_DEFAULT_ITEMS = ("title", "cpu", "gpu", "fan", "custom")
LCD_INFO_TITLE_MAX_LEN = 32
LCD_CLOCK_ITEMS = ("time", "date", "weekday", "custom")
LCD_CLOCK_DEFAULT_ITEMS = ("time", "date", "weekday")
LCD_MONITOR_ITEMS = ("title", "time", "cpu", "gpu", "ram", "fan", "custom")
LCD_MONITOR_DEFAULT_ITEMS = ("title", "time", "cpu", "gpu", "ram", "fan")
LCD_MONITOR_TITLE_MAX_LEN = 32
# 系统信息 / 系统监控的监控项与可选自定义采集源
LCD_MONITOR_ITEM_KEYS = ("cpu", "gpu", "ram", "fan")
LCD_MONITOR_SOURCE_KEYS = (
    "cpu", "gpu", "ram", "fan",
    "cpu_temp", "gpu_temp", "cpu_usage", "gpu_usage", "ram_usage", "ram_temp", "fan_rpm",
)
# 采集源对应的多设备类型：gpu=多显卡 / ram=多根内存 / fan=多个风扇控制器
LCD_SOURCE_DEVICE_KINDS = {
    "gpu": "gpu", "gpu_temp": "gpu", "gpu_usage": "gpu",
    "ram_temp": "ram",
    "fan": "fan", "fan_rpm": "fan",
}
LCD_GAUGE_MAX_COUNT = 4
LCD_FONT_SCALE_MIN = 50
LCD_FONT_SCALE_MAX = 200
LCD_FONT_SCALE_DEFAULT = 100
# 「文本」内容可选字体（空字符串 = 默认 Consolas / 微软雅黑）
LCD_FONT_FAMILIES = (
    "", "Consolas", "Microsoft YaHei", "DengXian", "SimHei", "SimSun",
    "KaiTi", "Segoe UI", "Arial", "Verdana", "Times New Roman",
)
# 各行可单独设置字体/字号的行键（按显示内容区分）
LCD_FONT_LINE_KEYS = (
    "clock_time", "clock_date", "clock_weekday", "clock_custom",
    "info_title", "info_cpu", "info_gpu", "info_ram", "info_fan", "info_custom",
    "mon_title", "mon_time", "mon_cpu", "mon_gpu", "mon_ram", "mon_fan", "mon_custom",
    *[f"gauge_{i}" for i in range(1, LCD_GAUGE_MAX_COUNT + 1)],
    *[f"text_line_{i}" for i in range(1, 13)],
    *[f"media_line_{i}" for i in range(1, 13)],
)
LCD_FONT_LINE_SIZE_MIN = 50
LCD_FONT_LINE_SIZE_MAX = 200
LCD_MEDIA_FITS = ("cover", "contain")
LCD_MEDIA_ITEMS = ("overlay",)          # 图片/GIF/视频可叠加自定义文本
LCD_MEDIA_DEFAULT_ITEMS = ()
LCD_GAUGE_MIN = 0
LCD_GAUGE_MAX = 100
LCD_PX_FORMAT = "RGB565"          # 利民社区插件需按型号选择 RGB565 字节序
LCD_MEDIA_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif",
    ".mp4", ".webm", ".mkv", ".mov", ".avi", ".m4v",
)
LCD_MEDIA_MAX_BYTES = 300 * 1024 * 1024
LCD_MEDIA_DIR = "lcd_media"

# ---------------- 全局预设 ----------------
PRESETS = {
    "quiet": {
        "description": "静音夜间：灯光低亮常亮蓝、风扇静音曲线、屏幕时钟低亮",
        "rgb": {"mode": "static", "color": "#1E5EFF", "brightness": 25, "speed": 3},
        "fan": {"strategy": "silent", "stop_temp": 40, "hysteresis": 3},
        "lcd": {"content": "clock", "brightness": 25, "fps": 5},
    },
    "balanced": {
        "description": "均衡日常：彩虹灯效、均衡风扇曲线、屏幕系统信息",
        "rgb": {"mode": "rainbow", "brightness": 70, "speed": 5, "direction": "forward"},
        "fan": {"strategy": "balanced", "stop_temp": 0, "hysteresis": 3},
        "lcd": {"content": "system_info", "brightness": 60, "fps": 10},
    },
    "performance": {
        "description": "性能满载：高亮彩虹、性能风扇曲线、屏幕温度仪表",
        "rgb": {"mode": "rainbow", "brightness": 100, "speed": 8, "direction": "forward"},
        "fan": {"strategy": "performance", "stop_temp": 0, "hysteresis": 2},
        "lcd": {"content": "gauge", "brightness": 100, "fps": 15},
    },
    "lights_off": {
        "description": "全关灯：灯光关闭、屏幕熄屏、风扇保持均衡",
        "rgb": {"mode": "off", "brightness": 0},
        "fan": {"strategy": "balanced"},
        "lcd": {"content": "off", "brightness": 0},
    },
}

APP_NAME = "MXDexDeviceController"
APP_VERSION = "0.18.4"
