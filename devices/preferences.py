"""应用级偏好设置（持久化到 runtime/preferences.json）。

与设备状态（state.json）分离，仅保存界面/托盘等全局开关。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List

from . import constants as C

RUNTIME_DIR = Path(__file__).resolve().parents[1] / "runtime"
PREFERENCES_FILE = RUNTIME_DIR / "preferences.json"

# 各类桌面通知（系统托盘气泡 / Windows 通知）默认全部关闭，
# 避免启动与后台切换时弹出系统通知；可在设置页逐项开启。
NOTIFICATION_OPTIONS: Dict[str, tuple[str, str]] = {
    "startup": ("启动就绪提醒", "启动控制面板时提示「WebView2 控制面板已就绪」"),
    "background": ("后台运行提醒", "后台启动或转入后台运行时提示双击托盘图标打开面板"),
    "autostart": ("开机自启动提醒", "通过托盘菜单开启/关闭开机自启动时提示"),
    "error": ("异常提醒", "WebView2 面板异常、启动失败或未找到原生宿主时提示"),
    "battery_low": ("无线设备低电量提醒", "无线设备电量低于阈值时通过 Windows 通知提醒充电（阈值与严重提醒间隔可在下方修改）"),
}

# 无线设备低电量提示参数（秒数由分钟换算）：
# 低于 warning_percent 提醒一次；低于 critical_percent 时每 repeat_minutes 分钟重复提醒。
LOW_BATTERY_DEFAULTS: Dict[str, int] = {
    "warning_percent": 10,
    "critical_percent": 3,
    "repeat_minutes": 5,
}
LOW_BATTERY_LIMITS: Dict[str, tuple[int, int]] = {
    "warning_percent": (1, 100),
    "critical_percent": (1, 100),
    "repeat_minutes": (1, 1440),
}


def _low_battery_int(value: Any, label: str) -> int:
    if value is None or isinstance(value, bool):
        raise ValueError(f"{label}需为整数")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{label}需为整数")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label}需为整数") from None


def _validate_low_battery(warning_percent: Any, critical_percent: Any,
                          repeat_minutes: Any) -> Dict[str, int]:
    warning = _low_battery_int(warning_percent, "低电量阈值")
    critical = _low_battery_int(critical_percent, "严重低电量阈值")
    repeat = _low_battery_int(repeat_minutes, "重复提醒间隔")
    w_lo, w_hi = LOW_BATTERY_LIMITS["warning_percent"]
    c_lo, c_hi = LOW_BATTERY_LIMITS["critical_percent"]
    r_lo, r_hi = LOW_BATTERY_LIMITS["repeat_minutes"]
    if not w_lo <= warning <= w_hi:
        raise ValueError(f"低电量阈值需在 {w_lo}-{w_hi}% 之间")
    if not c_lo <= critical <= c_hi:
        raise ValueError(f"严重低电量阈值需在 {c_lo}-{c_hi}% 之间")
    if critical >= warning:
        raise ValueError("严重低电量阈值必须低于低电量阈值")
    if not r_lo <= repeat <= r_hi:
        raise ValueError(f"重复提醒间隔需在 {r_lo}-{r_hi} 分钟之间")
    return {"warning_percent": warning, "critical_percent": critical, "repeat_minutes": repeat}


def _parse_low_battery(raw: Any) -> Dict[str, int]:
    result = dict(LOW_BATTERY_DEFAULTS)
    if isinstance(raw, dict):
        for key in result:
            value = raw.get(key)
            if value is None or isinstance(value, bool):
                continue
            if isinstance(value, float) and not value.is_integer():
                continue
            try:
                result[key] = int(value)
            except (TypeError, ValueError):
                continue
    try:
        return _validate_low_battery(result["warning_percent"], result["critical_percent"],
                                     result["repeat_minutes"])
    except ValueError:
        return dict(LOW_BATTERY_DEFAULTS)

# 任务栏监控显示项（类似七彩虹 iGC 任务栏监控，可排序、可增减）
TASKBAR_ITEM_OPTIONS: Dict[str, tuple[str, str]] = {
    "cpu": ("处理器", "CPU 频率 / 温度 / 占用率"),
    "gpu": ("显卡", "GPU 频率 / 温度 / 占用率"),
    "memory": ("内存", "内存已用容量 / 温度 / 占用率"),
    "network": ("实时网速", "当前实时上传 / 下载速度"),
    "disk_io": ("硬盘传输速度", "硬盘实时读取 / 写入速度"),
    "disk_temp": ("硬盘温度", "NVMe / SATA 硬盘温度"),
    "disk_usage": ("硬盘占用", "硬盘活动时间占用率"),
}
TASKBAR_DEFAULT_ORDER: List[str] = list(TASKBAR_ITEM_OPTIONS)
TASKBAR_DEFAULT_ITEMS: Dict[str, bool] = {
    "cpu": True, "gpu": True, "memory": True,
    "network": False, "disk_io": False, "disk_temp": False, "disk_usage": False,
}
# 旧版显示项开关（show_cpu/show_gpu/show_memory）与显示项 ID 的兼容映射
TASKBAR_LEGACY_OPTION_ITEMS: Dict[str, str] = {
    "show_cpu": "cpu", "show_gpu": "gpu", "show_memory": "memory",
}
TASKBAR_OPTIONS: Dict[str, tuple[str, str]] = {
    "show_cpu": ("处理器", TASKBAR_ITEM_OPTIONS["cpu"][1]),
    "show_gpu": ("显卡", TASKBAR_ITEM_OPTIONS["gpu"][1]),
    "show_memory": ("内存", TASKBAR_ITEM_OPTIONS["memory"][1]),
}
# 图标颜色/字母所依据的指标（≤50 蓝色 / 51–75 橙色 / >75 红色；字母按类别 C/G/M/S）
TASKBAR_ICON_METRICS: Dict[str, tuple[str, str, str]] = {
    "cpu_temp": ("CPU 温度", "CPU 类 · C 图标（CPU 温度）", "C"),
    "cpu_usage": ("CPU 占用", "CPU 类 · C 图标（CPU 占用率）", "C"),
    "gpu_temp": ("GPU 温度", "GPU 类 · G 图标（GPU 温度）", "G"),
    "gpu_usage": ("GPU 占用", "GPU 类 · G 图标（GPU 占用率）", "G"),
    "mem_temp": ("内存温度", "内存类 · M 图标（内存温度）", "M"),
    "mem_usage": ("内存占用", "内存类 · M 图标（内存占用率）", "M"),
    "disk_temp": ("硬盘温度", "硬盘类 · S 图标（硬盘温度）", "S"),
    "disk_usage": ("硬盘占用", "硬盘类 · S 图标（硬盘占用率）", "S"),
}
TASKBAR_DEFAULT_ICON_METRIC = "cpu_temp"
TASKBAR_FONT_FAMILIES: List[str] = [
    "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "DengXian",
    "SimSun", "SimHei", "Consolas", "Arial",
]
TASKBAR_FONT_SIZE_MIN = 8
TASKBAR_FONT_SIZE_MAX = 24
TASKBAR_FONT_DEFAULTS: Dict[str, Any] = {
    "font_family": "Microsoft YaHei UI",
    "font_size": 14,
    "font_bold": False,
    "font_italic": False,
}


def _default_taskbar() -> Dict[str, Any]:
    return {
        "enabled": False,
        "order": list(TASKBAR_DEFAULT_ORDER),
        "items": dict(TASKBAR_DEFAULT_ITEMS),
        **TASKBAR_FONT_DEFAULTS,
        "icon_metric": TASKBAR_DEFAULT_ICON_METRIC,
        "right_click_passthrough": True,
    }


TASKBAR_DEFAULTS: Dict[str, Any] = _default_taskbar()


def _normalize_taskbar_order(raw: Any) -> List[str]:
    order: List[str] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, str) and item in TASKBAR_ITEM_OPTIONS and item not in order:
                order.append(item)
    for key in TASKBAR_DEFAULT_ORDER:
        if key not in order:
            order.append(key)
    return order


def _parse_taskbar(raw: Any) -> Dict[str, Any]:
    """规范化任务栏监控配置（兼容旧版 show_cpu/show_gpu/show_memory 字段）。"""
    result = _default_taskbar()
    if not isinstance(raw, dict):
        return result
    result["enabled"] = bool(raw.get("enabled", False))
    items = dict(TASKBAR_DEFAULT_ITEMS)
    raw_items = raw.get("items")
    if isinstance(raw_items, dict):
        for key in TASKBAR_ITEM_OPTIONS:
            if key in raw_items:
                items[key] = bool(raw_items[key])
    else:
        for legacy, key in TASKBAR_LEGACY_OPTION_ITEMS.items():
            if legacy in raw:
                items[key] = bool(raw[legacy])
    result["items"] = items
    result["order"] = _normalize_taskbar_order(raw.get("order"))
    family = raw.get("font_family")
    if isinstance(family, str):
        family = family.strip()
        if family and len(family) <= 64 and "\x00" not in family:
            result["font_family"] = family
    size = raw.get("font_size")
    if isinstance(size, (int, float)) and not isinstance(size, bool):
        if isinstance(size, float) and not size.is_integer():
            size = None
        else:
            size = int(size)
        if isinstance(size, int) and TASKBAR_FONT_SIZE_MIN <= size <= TASKBAR_FONT_SIZE_MAX:
            result["font_size"] = size
    result["font_bold"] = bool(raw.get("font_bold", False))
    result["font_italic"] = bool(raw.get("font_italic", False))
    metric = raw.get("icon_metric")
    if isinstance(metric, str) and metric in TASKBAR_ICON_METRICS:
        result["icon_metric"] = metric
    result["right_click_passthrough"] = bool(raw.get("right_click_passthrough", True))
    return result

# 功能模块开关：关闭后隐藏对应功能页/停止下发控制指令，但不影响实体设备显示
FEATURE_OPTIONS: Dict[str, tuple[str, str]] = {
    "rgb": ("RGB 灯光", "控制 RGB 灯光功能页与灯效指令下发"),
    "fan": ("风扇控制", "控制风扇控制功能页与风扇策略下发"),
    "lcd": ("水冷显示屏", "控制水冷显示屏功能页与屏幕画面下发"),
    "gpu_overclock": ("GPU 超频", "控制 GPU 超频功能"),
    "taskbar_monitor": ("任务栏监控", "控制任务栏监控页与任务栏实时监控条"),
}
FEATURE_DEFAULTS: Dict[str, bool] = {key: True for key in FEATURE_OPTIONS}
FEATURE_DEFAULTS["taskbar_monitor"] = bool(TASKBAR_DEFAULTS["enabled"])

# 音乐律动（RGB 模式 music）音频采集与跟随设置
MUSIC_DEFAULTS: Dict[str, Any] = dict(C.RGB_MUSIC_DEFAULTS)


def _parse_music(raw: Any) -> Dict[str, Any]:
    """规范化音乐律动设置（非法字段回退默认值）。"""
    result = dict(MUSIC_DEFAULTS)
    if not isinstance(raw, dict):
        return result
    source_type = str(raw.get("source_type", result["source_type"]) or "").strip().lower()
    if source_type not in C.MUSIC_SOURCE_TYPE_LABELS:
        source_type = result["source_type"]
    band = str(raw.get("band", result["band"]) or "").strip().lower()
    if band not in C.MUSIC_BAND_OPTIONS:
        band = result["band"]
    color_mode = str(raw.get("color_mode", result["color_mode"]) or "").strip().lower()
    if color_mode not in C.MUSIC_COLOR_MODE_LABELS:
        color_mode = result["color_mode"]

    def _int(key: str) -> int:
        value = raw.get(key, result[key])
        if isinstance(value, bool):
            return int(result[key])
        if isinstance(value, float) and not value.is_integer():
            return int(result[key])
        try:
            return int(value)
        except (TypeError, ValueError):
            return int(result[key])

    lo = max(C.RGB_BRIGHTNESS_MIN, min(C.RGB_BRIGHTNESS_MAX, _int("min_brightness")))
    hi = max(C.RGB_BRIGHTNESS_MIN, min(C.RGB_BRIGHTNESS_MAX, _int("max_brightness")))
    if lo > hi:
        lo, hi = hi, lo
    result.update({
        "source_type": source_type,
        "source_id": str(raw.get("source_id", "") or "").strip()[:512],
        "band": band,
        "color_mode": color_mode,
        "min_brightness": lo,
        "max_brightness": hi,
    })
    return result


def music_settings() -> Dict[str, Any]:
    """读取音乐律动设置：采集源类型/ID、频段、颜色模式、最暗/最亮亮度。"""
    return dict(load().get("music") or MUSIC_DEFAULTS)


def set_music_settings(**kwargs: Any) -> Dict[str, Any]:
    """保存音乐律动设置（未提供字段沿用当前值）；非法值抛出 ValueError。"""
    current = music_settings()
    merged = dict(current)
    for key in ("source_type", "source_id", "band", "color_mode",
                "min_brightness", "max_brightness"):
        if key in kwargs and kwargs[key] is not None:
            merged[key] = kwargs[key]
    source_type = str(merged.get("source_type", "") or "").strip().lower()
    if source_type not in C.MUSIC_SOURCE_TYPE_LABELS:
        raise ValueError(f"未知音频采集源类型: {merged.get('source_type')}")
    source_id = str(merged.get("source_id", "") or "").strip()
    if len(source_id) > 512:
        raise ValueError("采集源标识过长")
    if source_type == "program" and not source_id.isdigit():
        raise ValueError("请选择要采集的音频程序")
    band = str(merged.get("band", "") or "").strip().lower()
    if band not in C.MUSIC_BAND_OPTIONS:
        raise ValueError(f"未知跟随频段: {merged.get('band')}")
    color_mode = str(merged.get("color_mode", "") or "").strip().lower()
    if color_mode not in C.MUSIC_COLOR_MODE_LABELS:
        raise ValueError(f"未知颜色模式: {merged.get('color_mode')}")

    def _bright(key: str, label: str) -> int:
        value = merged.get(key)
        if isinstance(value, bool):
            raise ValueError(f"{label}需为 0-100 的整数")
        if isinstance(value, float) and not value.is_integer():
            raise ValueError(f"{label}需为 0-100 的整数")
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{label}需为 0-100 的整数") from None
        if not C.RGB_BRIGHTNESS_MIN <= number <= C.RGB_BRIGHTNESS_MAX:
            raise ValueError(f"{label}需在 {C.RGB_BRIGHTNESS_MIN}-{C.RGB_BRIGHTNESS_MAX}% 之间")
        return number

    lo = _bright("min_brightness", "最暗亮度")
    hi = _bright("max_brightness", "最亮亮度")
    if lo > hi:
        raise ValueError("最暗亮度不能高于最亮亮度")
    settings = {
        "source_type": source_type,
        "source_id": source_id,
        "band": band,
        "color_mode": color_mode,
        "min_brightness": lo,
        "max_brightness": hi,
    }
    data = load()
    data["music"] = settings
    save(data)
    return dict(settings)


# 可自定义路径的外部依赖（留空表示自动查找）
DEPENDENCY_PATH_KEYS = ("ffmpeg", "nvidia_smi", "nvml", "inpoutx64", "pillow")

DEFAULTS: Dict[str, Any] = {
    "notifications": False,
    "notification_options": {key: False for key in NOTIFICATION_OPTIONS},
    "low_battery": dict(LOW_BATTERY_DEFAULTS),
    "virtual_devices": True,
    "taskbar_monitor": dict(TASKBAR_DEFAULTS),
    "features": dict(FEATURE_DEFAULTS),
    "nav_order": [],
    "music": dict(MUSIC_DEFAULTS),
    "dependency_paths": {key: "" for key in DEPENDENCY_PATH_KEYS},
    "dependency_setup": {"first_run_done": False},
    "auto_admin": False,
}

NAV_ORDER_LIMIT = 64
_NAV_KEY_RE = re.compile(r"^[a-z0-9_]{1,32}$")


def _normalize_nav_order(raw: Any) -> List[str]:
    """规范化左侧导航自定义顺序：仅保留合法、去重后的页面标识。"""
    order: List[str] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if not isinstance(item, str):
                continue
            key = item.strip()
            if not _NAV_KEY_RE.match(key) or key in order:
                continue
            order.append(key)
            if len(order) >= NAV_ORDER_LIMIT:
                break
    return order


def load() -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "notifications": bool(DEFAULTS["notifications"]),
        "notification_options": dict(DEFAULTS["notification_options"]),
        "low_battery": dict(LOW_BATTERY_DEFAULTS),
        "virtual_devices": bool(DEFAULTS["virtual_devices"]),
        "taskbar_monitor": dict(TASKBAR_DEFAULTS),
        "features": dict(FEATURE_DEFAULTS),
        "nav_order": [],
        "music": dict(MUSIC_DEFAULTS),
        "dependency_paths": {key: "" for key in DEPENDENCY_PATH_KEYS},
        "dependency_setup": {"first_run_done": False},
        "auto_admin": bool(DEFAULTS["auto_admin"]),
    }
    try:
        raw = json.loads(PREFERENCES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    if isinstance(raw, dict):
        if "nav_order" in raw:
            data["nav_order"] = _normalize_nav_order(raw.get("nav_order"))
        if "virtual_devices" in raw:
            data["virtual_devices"] = bool(raw["virtual_devices"])
        if "music" in raw:
            data["music"] = _parse_music(raw.get("music"))
        opts = raw.get("notification_options")
        if isinstance(opts, dict):
            for key in NOTIFICATION_OPTIONS:
                if key in opts:
                    data["notification_options"][key] = bool(opts[key])
        elif "notifications" in raw:
            # 兼容旧版单一总开关：true 视为开启全部通知类型
            legacy = bool(raw["notifications"])
            for key in NOTIFICATION_OPTIONS:
                data["notification_options"][key] = legacy
        data["notifications"] = any(data["notification_options"].values())
        if "low_battery" in raw:
            data["low_battery"] = _parse_low_battery(raw.get("low_battery"))
        tb = raw.get("taskbar_monitor")
        if isinstance(tb, dict):
            data["taskbar_monitor"] = _parse_taskbar(tb)
        feats = raw.get("features")
        if isinstance(feats, dict):
            for key in FEATURE_OPTIONS:
                if key in feats:
                    data["features"][key] = bool(feats[key])
        data["features"]["taskbar_monitor"] = bool(data["taskbar_monitor"]["enabled"])
        dep_paths = raw.get("dependency_paths")
        if isinstance(dep_paths, dict):
            for key in DEPENDENCY_PATH_KEYS:
                value = dep_paths.get(key)
                if isinstance(value, str):
                    data["dependency_paths"][key] = value.strip()
        setup = raw.get("dependency_setup")
        if isinstance(setup, dict):
            data["dependency_setup"]["first_run_done"] = bool(setup.get("first_run_done", False))
        if "auto_admin" in raw:
            data["auto_admin"] = bool(raw["auto_admin"])
    return data


def save(data: Dict[str, Any]) -> None:
    PREFERENCES_FILE.parent.mkdir(parents=True, exist_ok=True)
    opts = data.get("notification_options") or {}
    options = {key: bool(opts.get(key, False)) for key in NOTIFICATION_OPTIONS}
    tb = data.get("taskbar_monitor") or {}
    taskbar = _parse_taskbar(tb)
    feats = data.get("features") or {}
    features = {key: bool(feats.get(key, FEATURE_DEFAULTS[key])) for key in FEATURE_OPTIONS}
    features["taskbar_monitor"] = bool(taskbar["enabled"])
    low_battery = _parse_low_battery(data.get("low_battery"))
    dep_paths = data.get("dependency_paths") or {}
    dependency_paths = {
        key: str(dep_paths.get(key) or "").strip()
        for key in DEPENDENCY_PATH_KEYS
    }
    payload = {
        "notifications": any(options.values()),
        "notification_options": options,
        "low_battery": low_battery,
        "virtual_devices": bool(data.get("virtual_devices", DEFAULTS["virtual_devices"])),
        "taskbar_monitor": taskbar,
        "features": features,
        "nav_order": _normalize_nav_order(data.get("nav_order")),
        "music": _parse_music(data.get("music")),
        "dependency_paths": dependency_paths,
        "dependency_setup": {
            "first_run_done": bool((data.get("dependency_setup") or {}).get("first_run_done", False))
        },
        "auto_admin": bool(data.get("auto_admin", DEFAULTS["auto_admin"])),
    }
    PREFERENCES_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def notification_options() -> Dict[str, bool]:
    data = load()
    options = data["notification_options"]
    return {key: bool(options.get(key, False)) for key in NOTIFICATION_OPTIONS}


def notification_option_enabled(key: str) -> bool:
    if key not in NOTIFICATION_OPTIONS:
        raise ValueError(f"未知通知选项: {key}")
    return notification_options()[key]


def set_notification_option(key: str, enabled: bool) -> bool:
    if key not in NOTIFICATION_OPTIONS:
        raise ValueError(f"未知通知选项: {key}")
    data = load()
    data["notification_options"][key] = bool(enabled)
    save(data)
    return data["notification_options"][key]


def notifications_enabled() -> bool:
    return any(notification_options().values())


def low_battery_settings() -> Dict[str, int]:
    """读取无线设备低电量提示参数：{warning_percent, critical_percent, repeat_minutes}。"""
    return dict(load().get("low_battery") or LOW_BATTERY_DEFAULTS)


def set_low_battery_settings(warning_percent: Any = None, critical_percent: Any = None,
                             repeat_minutes: Any = None) -> Dict[str, int]:
    """保存低电量提示参数（未提供的字段沿用当前值）；非法值抛出 ValueError。"""
    current = low_battery_settings()
    settings = _validate_low_battery(
        current["warning_percent"] if warning_percent is None else warning_percent,
        current["critical_percent"] if critical_percent is None else critical_percent,
        current["repeat_minutes"] if repeat_minutes is None else repeat_minutes,
    )
    data = load()
    data["low_battery"] = settings
    save(data)
    return settings


def set_notifications(enabled: bool) -> bool:
    data = load()
    for key in NOTIFICATION_OPTIONS:
        data["notification_options"][key] = bool(enabled)
    save(data)
    return bool(enabled)


def virtual_devices_enabled() -> bool:
    return bool(load().get("virtual_devices", DEFAULTS["virtual_devices"]))


def set_virtual_devices(enabled: bool) -> bool:
    data = load()
    data["virtual_devices"] = bool(enabled)
    save(data)
    return data["virtual_devices"]


def nav_order() -> List[str]:
    """左侧导航自定义顺序（页面 data-view 标识列表，空表示默认顺序）。"""
    return _normalize_nav_order(load().get("nav_order"))


def set_nav_order(order: Any) -> List[str]:
    data = load()
    data["nav_order"] = _normalize_nav_order(order)
    save(data)
    return data["nav_order"]


def taskbar_monitor() -> Dict[str, Any]:
    """读取任务栏监控配置（开关、显示项顺序与开关、字体、图标指标）。"""
    tb = _parse_taskbar(load().get("taskbar_monitor"))
    # 兼容旧调用方读取 show_cpu/show_gpu/show_memory 字段
    tb["show_cpu"] = bool(tb["items"].get("cpu"))
    tb["show_gpu"] = bool(tb["items"].get("gpu"))
    tb["show_memory"] = bool(tb["items"].get("memory"))
    return tb


def set_taskbar_monitor(enabled: bool) -> bool:
    data = load()
    tb = _parse_taskbar(data.get("taskbar_monitor"))
    tb["enabled"] = bool(enabled)
    data["taskbar_monitor"] = tb
    save(data)
    return tb["enabled"]


def set_taskbar_item(key: str, enabled: bool) -> bool:
    """开关单个任务栏监控显示项（key 为 TASKBAR_ITEM_OPTIONS 中的 ID）。"""
    if key not in TASKBAR_ITEM_OPTIONS:
        raise ValueError(f"未知任务栏监控显示项: {key}")
    data = load()
    tb = _parse_taskbar(data.get("taskbar_monitor"))
    tb["items"][key] = bool(enabled)
    data["taskbar_monitor"] = tb
    save(data)
    return tb["items"][key]


def set_taskbar_option(key: str, enabled: bool) -> bool:
    """兼容旧接口：show_cpu/show_gpu/show_memory 或显示项 ID。"""
    item_key = TASKBAR_LEGACY_OPTION_ITEMS.get(key, key)
    if item_key not in TASKBAR_ITEM_OPTIONS:
        raise ValueError(f"未知任务栏监控选项: {key}")
    return set_taskbar_item(item_key, enabled)


def set_taskbar_order(order: Any) -> List[str]:
    """设置任务栏监控显示顺序（全部显示项 ID 列表，非法/重复项被忽略，缺少项补到末尾）。"""
    if isinstance(order, str) or not isinstance(order, (list, tuple)):
        raise ValueError("显示顺序需为显示项 ID 列表")
    data = load()
    tb = _parse_taskbar(data.get("taskbar_monitor"))
    tb["order"] = _normalize_taskbar_order(order)
    data["taskbar_monitor"] = tb
    save(data)
    return list(tb["order"])


def set_taskbar_font(family: Any = None, size: Any = None,
                     bold: Any = None, italic: Any = None) -> Dict[str, Any]:
    """设置任务栏监控字体族/字号/粗体/斜体（未提供字段沿用当前值）。"""
    data = load()
    tb = _parse_taskbar(data.get("taskbar_monitor"))
    if family is not None:
        text = str(family).strip()
        if not text or len(text) > 64 or "\x00" in text:
            raise ValueError("字体名称无效")
        tb["font_family"] = text
    if size is not None:
        if isinstance(size, bool):
            raise ValueError("字号无效")
        try:
            num = float(size)
        except (TypeError, ValueError):
            raise ValueError("字号需为整数") from None
        if not num.is_integer():
            raise ValueError("字号需为整数")
        value = int(num)
        if not TASKBAR_FONT_SIZE_MIN <= value <= TASKBAR_FONT_SIZE_MAX:
            raise ValueError(f"字号需在 {TASKBAR_FONT_SIZE_MIN}-{TASKBAR_FONT_SIZE_MAX} 之间")
        tb["font_size"] = value
    if bold is not None:
        tb["font_bold"] = bool(bold)
    if italic is not None:
        tb["font_italic"] = bool(italic)
    data["taskbar_monitor"] = tb
    save(data)
    return {key: tb[key] for key in ("font_family", "font_size", "font_bold", "font_italic")}


def set_taskbar_icon_metric(metric: Any) -> str:
    """设置任务栏图标颜色/字母依据的指标。"""
    key = str(metric or "").strip()
    if key not in TASKBAR_ICON_METRICS:
        raise ValueError(f"未知图标指标: {metric}")
    data = load()
    tb = _parse_taskbar(data.get("taskbar_monitor"))
    tb["icon_metric"] = key
    data["taskbar_monitor"] = tb
    save(data)
    return key


def set_taskbar_right_click_passthrough(enabled: bool) -> bool:
    """设置「关闭右键菜单」：True=不弹出本程序监控菜单（右键交给任务栏），False=可打开监控菜单。"""
    data = load()
    tb = _parse_taskbar(data.get("taskbar_monitor"))
    tb["right_click_passthrough"] = bool(enabled)
    data["taskbar_monitor"] = tb
    save(data)
    return tb["right_click_passthrough"]


def features() -> Dict[str, bool]:
    data = load()
    feats = data.get("features") or {}
    result = {key: bool(feats.get(key, FEATURE_DEFAULTS[key])) for key in FEATURE_OPTIONS}
    result["taskbar_monitor"] = bool((data.get("taskbar_monitor") or {}).get("enabled", False))
    return result


def feature_enabled(key: str) -> bool:
    if key not in FEATURE_OPTIONS:
        raise ValueError(f"未知功能开关: {key}")
    return features()[key]


def set_feature(key: str, enabled: bool) -> bool:
    if key not in FEATURE_OPTIONS:
        raise ValueError(f"未知功能开关: {key}")
    if key == "taskbar_monitor":
        return set_taskbar_monitor(enabled)
    data = load()
    feats = dict(data.get("features") or FEATURE_DEFAULTS)
    feats[key] = bool(enabled)
    data["features"] = feats
    save(data)
    return feats[key]


def dependency_paths() -> Dict[str, str]:
    """读取所有可自定义依赖路径（空字符串表示自动查找）。"""
    paths = load().get("dependency_paths") or {}
    return {key: str(paths.get(key) or "").strip() for key in DEPENDENCY_PATH_KEYS}


def dependency_path(key: str) -> str:
    if key not in DEPENDENCY_PATH_KEYS:
        raise ValueError(f"未知依赖路径项: {key}")
    return dependency_paths()[key]


def set_dependency_path(key: str, path: str) -> str:
    if key not in DEPENDENCY_PATH_KEYS:
        raise ValueError(f"未知依赖路径项: {key}")
    data = load()
    paths = dict(data.get("dependency_paths") or {})
    paths[key] = str(path or "").strip()
    data["dependency_paths"] = paths
    save(data)
    return paths[key]


def dependency_setup_state() -> Dict[str, Any]:
    """首次开箱依赖安装向导状态。"""
    setup = load().get("dependency_setup") or {}
    return {"first_run_done": bool(setup.get("first_run_done", False))}


def set_dependency_setup_done(done: bool = True) -> bool:
    data = load()
    setup = dict(data.get("dependency_setup") or {})
    setup["first_run_done"] = bool(done)
    data["dependency_setup"] = setup
    save(data)
    return setup["first_run_done"]


def auto_admin_enabled() -> bool:
    """是否在每次启动时自动获取管理员权限（UAC）。"""
    return bool(load().get("auto_admin", DEFAULTS["auto_admin"]))


def set_auto_admin(enabled: bool) -> bool:
    data = load()
    data["auto_admin"] = bool(enabled)
    save(data)
    return data["auto_admin"]
