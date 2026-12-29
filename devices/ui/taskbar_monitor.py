"""Windows 任务栏监控条（仿七彩虹 iGC，纯 ctypes 标准库实现）。

主要特性：
- 停靠为任务栏（Shell_TrayWnd）子窗口（WS_CHILD + SetParent），不再使用悬浮置顶窗口，
  随任务栏一起移动/隐藏，不遮挡任务栏图标；通过枚举任务栏子窗口计算空闲区间，
  仅在任务栏空闲区域停靠；背景使用色键透明（LWA_COLORKEY），无底色，仅显示图标与文字；
- 任务栏图标过多导致空间不足时，按显示顺序自动减少显示项，仍放不下则自动隐藏，
  并在任务栏监控页给出空间不足提示（通过 layout_info 暴露给面板）；
- 可配置显示项（处理器 / 显卡 / 内存 / 实时网速 / 硬盘传输速度 / 硬盘温度 / 硬盘占用），
  支持自定义显示顺序、字体族/字号/粗体/斜体；
- 动态图标与项目图标同风格（圆角方形渐变 + 白色字母）：按所选指标（CPU/GPU/内存/硬盘）
  显示 C/G/M/S，并按数值分三档（≤50 蓝色项目图标色 / 51–75 橙色 / >75 红色）；
- 右键默认透传给任务栏（转发右键消息弹出任务栏自身菜单，不拦截），可在配置页关闭后
  改回监控菜单（打开控制面板 / 隐藏任务栏监控 / 退出程序）。
"""
from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from ctypes import wintypes as W
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import hardware, preferences

IS_WIN = sys.platform == "win32"
TASKBAR_REFRESH_INTERVAL = 1.0
TASKBAR_TEXT_SEPARATOR = "   "
TASKBAR_LAYOUT_RECHECK = 0.5
TASKBAR_BG_RECHECK = 8.0
TASKBAR_SPACE_GAP = 6  # 监控条与任务栏图标/托盘之间的最小间隔（像素）

_DPI_SET = False
_MENU_OPEN, _MENU_DISABLE, _MENU_EXIT = 2001, 2002, 2003
_PASSTHROUGH_RESTORE_DELAY = 0.15  # 右键透传时窗口保持鼠标穿透的时长（秒）

TASKBAR_LABELS = {
    "cpu": "处理器", "gpu": "显卡", "memory": "内存", "network": "实时网速",
    "disk_io": "硬盘传输速度", "disk_temp": "硬盘温度", "disk_usage": "硬盘占用",
}

# 图标指标 -> 取值来源键
TASKBAR_ICON_VALUE_KEYS: Dict[str, Tuple[str, ...]] = {
    "cpu_temp": ("cpu_temp",),
    "cpu_usage": ("cpu_usage", "cpu_percent"),
    "gpu_temp": ("gpu_temp",),
    "gpu_usage": ("gpu_usage", "gpu_percent"),
    "mem_temp": ("mem_temp",),
    "mem_usage": ("mem_percent",),
    "disk_temp": ("disk_temp",),
    "disk_usage": ("disk_usage",),
}
TASKBAR_ICON_LEVELS = (
    (50.0, 0),   # ≤50：蓝色（项目图标色）
    (75.0, 1),   # 51–75：橙色
)
TASKBAR_ICON_GRADIENTS = (
    ((0x38, 0xBD, 0xF8), (0x81, 0x8C, 0xF8)),  # 项目图标蓝色渐变
    ((0xFB, 0xBF, 0x24), (0xF9, 0x73, 0x16)),  # 橙色
    ((0xF8, 0x71, 0x71), (0xDC, 0x26, 0x26)),  # 红色
)
TASKBAR_ICON_LEVEL_LABELS = ("蓝色（项目图标色）", "橙色", "红色")


# ---------------------------------------------------------------------------
# 纯逻辑：格式化 / 图标状态 / 布局规划（可单元测试）
# ---------------------------------------------------------------------------
def _fmt_int(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return str(int(round(num)))


def format_bytes_rate(value: Any) -> str:
    if value is None:
        return "--"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "--"
    if not math.isfinite(num) or num < 0:
        return "--"
    if num >= 1024.0 * 1024.0 * 1024.0:
        return f"{num / (1024.0 ** 3):.2f}GB/s"
    if num >= 1024.0 * 1024.0:
        return f"{num / (1024.0 * 1024.0):.2f}MB/s"
    if num >= 1024.0:
        return f"{num / 1024.0:.1f}KB/s"
    return f"{int(round(num))}B/s"


def format_cpu_segment(stats: Dict[str, Any]) -> str:
    clock = stats.get("cpu_clock_ghz")
    if clock is None and stats.get("cpu_clock_mhz") is not None:
        try:
            clock = float(stats["cpu_clock_mhz"]) / 1000.0
        except (TypeError, ValueError):
            clock = None
    if clock is None:
        freq_text = "--GHz"
    else:
        try:
            freq_text = f"P{float(clock):.2f}GHz"
        except (TypeError, ValueError):
            freq_text = "--GHz"
    temp = _fmt_int(stats.get("cpu_temp"))
    usage = _fmt_int(stats.get("cpu_usage", stats.get("cpu_percent")))
    return (f"{TASKBAR_LABELS['cpu']}: {freq_text} "
            f"{temp + '°C' if temp is not None else '--°C'} "
            f"{usage + '%' if usage is not None else '--%'}")


def format_gpu_segment(stats: Dict[str, Any]) -> str:
    clock = _fmt_int(stats.get("gpu_clock"))
    temp = _fmt_int(stats.get("gpu_temp"))
    usage = _fmt_int(stats.get("gpu_usage", stats.get("gpu_percent")))
    return (f"{TASKBAR_LABELS['gpu']}: "
            f"{clock + 'MHz' if clock is not None else '--MHz'} "
            f"{temp + '°C' if temp is not None else '--°C'} "
            f"{usage + '%' if usage is not None else '--%'}")


def format_memory_segment(stats: Dict[str, Any]) -> str:
    used = stats.get("mem_used_gb")
    try:
        used_text = f"{float(used):.1f}GB" if used is not None and math.isfinite(float(used)) else "--GB"
    except (TypeError, ValueError):
        used_text = "--GB"
    temp = _fmt_int(stats.get("mem_temp"))
    usage = _fmt_int(stats.get("mem_percent"))
    return (f"{TASKBAR_LABELS['memory']}: {used_text} "
            f"{temp + '°C' if temp is not None else '--°C'} "
            f"{usage + '%' if usage is not None else '--%'}")


def format_network_segment(stats: Dict[str, Any]) -> str:
    up = format_bytes_rate(stats.get("net_up_bps"))
    down = format_bytes_rate(stats.get("net_down_bps"))
    return f"{TASKBAR_LABELS['network']}: ↑{up} ↓{down}"


def format_disk_io_segment(stats: Dict[str, Any]) -> str:
    read = format_bytes_rate(stats.get("disk_read_bps"))
    write = format_bytes_rate(stats.get("disk_write_bps"))
    return f"硬盘: 读{read} 写{write}"


def format_disk_temp_segment(stats: Dict[str, Any]) -> str:
    temp = _fmt_int(stats.get("disk_temp"))
    return f"{TASKBAR_LABELS['disk_temp']}: {temp + '°C' if temp is not None else '--°C'}"


def format_disk_usage_segment(stats: Dict[str, Any]) -> str:
    usage = _fmt_int(stats.get("disk_usage"))
    return f"{TASKBAR_LABELS['disk_usage']}: {usage + '%' if usage is not None else '--%'}"


TASKBAR_ITEM_FORMATTERS: Dict[str, Callable[[Dict[str, Any]], str]] = {
    "cpu": format_cpu_segment,
    "gpu": format_gpu_segment,
    "memory": format_memory_segment,
    "network": format_network_segment,
    "disk_io": format_disk_io_segment,
    "disk_temp": format_disk_temp_segment,
    "disk_usage": format_disk_usage_segment,
}


def resolve_enabled_items(options: Optional[Dict[str, Any]]) -> List[str]:
    """按配置顺序返回已启用的显示项 ID（兼容旧版 show_* 选项）。"""
    opts = options or {}
    items_cfg = opts.get("items")
    if isinstance(items_cfg, dict):
        enabled = {key: bool(items_cfg.get(key, False)) for key in preferences.TASKBAR_ITEM_OPTIONS}
    else:
        legacy = {
            "cpu": opts.get("show_cpu", True),
            "gpu": opts.get("show_gpu", True),
            "memory": opts.get("show_memory", True),
        }
        enabled = {key: bool(legacy.get(key, False)) for key in preferences.TASKBAR_ITEM_OPTIONS}
    raw_order = opts.get("order")
    order: List[str] = []
    if isinstance(raw_order, (list, tuple)):
        for key in raw_order:
            if isinstance(key, str) and key in enabled and key not in order:
                order.append(key)
    for key in preferences.TASKBAR_DEFAULT_ORDER:
        if key not in order:
            order.append(key)
    return [key for key in order if enabled.get(key)]


def build_item_texts(stats: Optional[Dict[str, Any]],
                     options: Optional[Dict[str, Any]] = None) -> List[Dict[str, str]]:
    """按显示顺序生成已启用显示项的文本条目 [{key,label,text}]。"""
    stats = stats or {}
    result: List[Dict[str, str]] = []
    for key in resolve_enabled_items(options):
        formatter = TASKBAR_ITEM_FORMATTERS.get(key)
        if formatter is None:
            continue
        label = preferences.TASKBAR_ITEM_OPTIONS.get(key, (TASKBAR_LABELS.get(key, key), ""))[0]
        result.append({"key": key, "label": label, "text": formatter(stats)})
    return result


def format_taskbar_segments(stats: Optional[Dict[str, Any]],
                            options: Optional[Dict[str, Any]] = None) -> List[str]:
    return [item["text"] for item in build_item_texts(stats, options)]


def format_taskbar_text(stats: Optional[Dict[str, Any]],
                        options: Optional[Dict[str, Any]] = None) -> str:
    return TASKBAR_TEXT_SEPARATOR.join(format_taskbar_segments(stats, options))


def compute_icon_state(stats: Optional[Dict[str, Any]],
                       options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """根据所选指标计算图标字母与颜色档位（≤50 蓝 / 51–75 橙 / >75 红）。"""
    stats = stats or {}
    opts = options or {}
    metric = opts.get("icon_metric")
    if not isinstance(metric, str) or metric not in preferences.TASKBAR_ICON_METRICS:
        metric = preferences.TASKBAR_DEFAULT_ICON_METRIC
    label, description, letter = preferences.TASKBAR_ICON_METRICS[metric]
    value: Optional[float] = None
    for key in TASKBAR_ICON_VALUE_KEYS.get(metric, (metric,)):
        raw = stats.get(key)
        if raw is None:
            continue
        try:
            num = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(num):
            value = num
            break
    if value is None:
        level = 0
    elif value <= TASKBAR_ICON_LEVELS[0][0]:
        level = 0
    elif value <= TASKBAR_ICON_LEVELS[1][0]:
        level = 1
    else:
        level = 2
    return {
        "metric": metric,
        "label": label,
        "description": description,
        "letter": letter,
        "value": value,
        "level": level,
        "level_text": TASKBAR_ICON_LEVEL_LABELS[level],
    }


def compute_free_ranges(width: int, occupied: List[Tuple[int, int]],
                        gap: int = TASKBAR_SPACE_GAP) -> List[Tuple[int, int]]:
    """由占用区间（含间隔扩展）计算任务栏空闲区间，按坐标升序。"""
    if width <= 0:
        return []
    ranges = []
    for start, end in occupied:
        try:
            a, b = int(start), int(end)
        except (TypeError, ValueError):
            continue
        if b <= a:
            continue
        a = max(0, a - gap)
        b = min(width, b + gap)
        if b > a:
            ranges.append((a, b))
    ranges.sort()
    merged: List[Tuple[int, int]] = []
    for a, b in ranges:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    free: List[Tuple[int, int]] = []
    cursor = 0
    for a, b in merged:
        if a > cursor:
            free.append((cursor, a))
        cursor = max(cursor, b)
    if cursor < width:
        free.append((cursor, width))
    return free


def plan_taskbar_layout(
    item_texts: List[Dict[str, str]],
    measure_fn: Callable[[str], int],
    available_width: int,
    icon_width: int,
    pad_left: int,
    pad_right: int,
    gap: int,
    separator: str = TASKBAR_TEXT_SEPARATOR,
) -> Dict[str, Any]:
    """按可用宽度自动裁剪显示项（保持配置顺序），放不下时标记隐藏。"""
    icon_width = max(0, int(icon_width))
    pad_left = max(0, int(pad_left))
    pad_right = max(0, int(pad_right))
    gap = max(0, int(gap))
    available_width = max(0, int(available_width))

    def _measure(text: str) -> int:
        try:
            return max(0, int(measure_fn(text)))
        except Exception:  # noqa: BLE001
            return len(text) * 7

    sep_w = _measure(separator) if len(item_texts) > 1 else 0
    total_text = 0
    for idx, item in enumerate(item_texts):
        if idx:
            total_text += sep_w
        total_text += _measure(str(item.get("text", "")))
    min_width = pad_left + icon_width + pad_right
    required_width = min_width + ((gap + total_text) if item_texts else 0)
    base = {
        "available_width": available_width,
        "required_width": required_width,
        "icon_width": icon_width,
        "pad_left": pad_left,
        "pad_right": pad_right,
        "gap": gap,
        "separator_width": sep_w,
        "min_width": min_width,
    }
    if available_width < min_width:
        return {**base, "fits": False, "state": "hidden_space", "reason": "space",
                "visible": [], "dropped": list(item_texts), "width": 0, "text_width": 0}
    if not item_texts:
        return {**base, "fits": True, "state": "ok", "reason": "",
                "visible": [], "dropped": [], "width": min_width, "text_width": 0}
    max_text_width = available_width - min_width - gap
    visible: List[Dict[str, str]] = []
    dropped: List[Dict[str, str]] = []
    used = 0
    for idx, item in enumerate(item_texts):
        width = _measure(str(item.get("text", "")))
        if visible:
            width += sep_w
        if used + width <= max_text_width:
            visible.append(item)
            used += width
        else:
            dropped.append(item)
            dropped.extend(item_texts[idx + 1:])
            break
    if not visible:
        return {**base, "fits": False, "state": "hidden_space", "reason": "space",
                "visible": [], "dropped": list(item_texts), "width": 0, "text_width": 0}
    width = min_width + gap + used
    state = "reduced" if dropped else "ok"
    return {**base, "fits": True, "state": state, "reason": "space" if dropped else "",
            "visible": visible, "dropped": dropped, "width": width, "text_width": used}


def right_click_passthrough_enabled(options: Optional[Dict[str, Any]]) -> bool:
    """右键是否透传给任务栏（默认开启：不拦截右键，直接弹出任务栏自身菜单）。"""
    if not isinstance(options, dict):
        return True
    return bool(options.get("right_click_passthrough", True))


# ---------------------------------------------------------------------------
# 图标绘制（圆角方形渐变 + 字母，风格与项目图标一致）
# ---------------------------------------------------------------------------
def _rounded_square_sdf(px: float, py: float, margin: float, radius: float) -> float:
    qx = abs(px - 0.5) - (0.5 - margin - radius)
    qy = abs(py - 0.5) - (0.5 - margin - radius)
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - radius


def _render_glyph_mask(letter: str, hi: int) -> Optional[bytes]:
    """用 GDI 在 hi×hi 黑色 DIB 上绘制白色粗体字母，返回单通道覆盖率。"""
    if not IS_WIN:
        return None
    hdc = hbmp = None
    try:
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = hi
        bmi.bmiHeader.biHeight = -hi
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        bits = ctypes.c_void_p()
        hdc = _gdi32.CreateCompatibleDC(None)
        hbmp = _gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not hdc or not hbmp or not bits.value:
            return None
        old = _gdi32.SelectObject(hdc, hbmp)
        try:
            rect = W.RECT(0, 0, hi, hi)
            black = _gdi32.CreateSolidBrush(0x00000000)
            _user32.FillRect(hdc, ctypes.byref(rect), black)
            _gdi32.DeleteObject(black)
            _gdi32.SetBkMode(hdc, TRANSPARENT)
            _gdi32.SetTextColor(hdc, 0x00FFFFFF)
            font = _gdi32.CreateFontW(
                -max(8, int(round(hi * 0.64))), 0, 0, 0, FW_BOLD, 0, 0, 0,
                DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                ANTIALIASED_QUALITY, DEFAULT_PITCH | FF_SWISS, "Segoe UI")
            old_font = _gdi32.SelectObject(hdc, font) if font else None
            try:
                _gdi32.GdiFlush()
                _user32.DrawTextW(
                    hdc, str(letter), 1, ctypes.byref(rect),
                    DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX)
            finally:
                if old_font:
                    _gdi32.SelectObject(hdc, old_font)
                if font:
                    _gdi32.DeleteObject(font)
            raw = ctypes.string_at(bits.value, hi * hi * 4)
            coverage = bytearray(hi * hi)
            for i in range(hi * hi):
                coverage[i] = raw[i * 4 + 1]
            return bytes(coverage)
        finally:
            if old:
                _gdi32.SelectObject(hdc, old)
    except Exception:  # noqa: BLE001
        return None
    finally:
        try:
            if hdc:
                _gdi32.DeleteDC(hdc)
            if hbmp:
                _gdi32.DeleteObject(hbmp)
        except Exception:  # noqa: BLE001
            pass


def render_icon_argb(letter: str, level: int, size: int) -> bytes:
    """生成 size×size 图标像素（预乘 alpha 的 BGRA），圆角方形渐变 + 白色字母。"""
    size = max(8, int(size))
    level = max(0, min(2, int(level)))
    c0, c1 = TASKBAR_ICON_GRADIENTS[level]
    ss = 4
    hi = size * ss
    glyph = _render_glyph_mask(letter, hi)
    margin, radius = 0.05, 0.26
    norm = 1.0 / hi
    gradient_span = max(1e-6, (1.0 - 2.0 * margin) * 2.0)
    out = bytearray(size * size * 4)
    idx = 0
    samples = float(ss * ss)
    for y in range(size):
        for x in range(size):
            sr = sg = sb = 0.0
            inside = 0
            for sy in range(ss):
                hy = y * ss + sy
                py = (hy + 0.5) * norm
                row = hy * hi
                for sx in range(ss):
                    hx = x * ss + sx
                    px = (hx + 0.5) * norm
                    if _rounded_square_sdf(px, py, margin, radius) > 0.0:
                        continue
                    inside += 1
                    t = ((px - margin) + (py - margin)) / gradient_span
                    if t < 0.0:
                        t = 0.0
                    elif t > 1.0:
                        t = 1.0
                    r = c0[0] + (c1[0] - c0[0]) * t
                    g = c0[1] + (c1[1] - c0[1]) * t
                    b = c0[2] + (c1[2] - c0[2]) * t
                    if glyph is not None:
                        cov = glyph[row + hx] / 255.0
                        if cov > 0.08:
                            r = r * (1.0 - cov) + 255.0 * cov
                            g = g * (1.0 - cov) + 255.0 * cov
                            b = b * (1.0 - cov) + 255.0 * cov
                    sr += r
                    sg += g
                    sb += b
            if inside:
                a = inside / samples
                r = sr / inside
                g = sg / inside
                b = sb / inside
                out[idx] = int(round(b * a))
                out[idx + 1] = int(round(g * a))
                out[idx + 2] = int(round(r * a))
                out[idx + 3] = int(round(a * 255.0))
            idx += 4
    return bytes(out)


# ---------------------------------------------------------------------------
# Win32 绑定
# ---------------------------------------------------------------------------
def enable_dpi_awareness() -> None:
    """开启 Per-Monitor V2 DPI 感知（必须在创建任何窗口前调用；失败静默忽略）。"""
    global _DPI_SET
    if not IS_WIN or _DPI_SET:
        return
    _DPI_SET = True
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        fn = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if fn is not None:
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = W.BOOL
            if fn(ctypes.c_void_p(-4)):
                return
    except Exception:  # noqa: BLE001
        pass
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        fn = getattr(shcore, "SetProcessDpiAwareness", None)
        if fn is not None:
            fn.argtypes = [ctypes.c_int]
            fn.restype = ctypes.c_long
            fn(2)
            return
    except Exception:  # noqa: BLE001
        pass
    try:
        ctypes.WinDLL("user32", use_last_error=True).SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass


if IS_WIN:
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", W.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", W.HINSTANCE),
            ("hIcon", W.HICON),
            ("hCursor", W.HCURSOR),
            ("hbrBackground", W.HBRUSH),
            ("lpszMenuName", W.LPCWSTR),
            ("lpszClassName", W.LPCWSTR),
        ]

    class PAINTSTRUCT(ctypes.Structure):
        _fields_ = [
            ("hdc", W.HDC),
            ("fErase", W.BOOL),
            ("rcPaint", W.RECT),
            ("fRestore", W.BOOL),
            ("fIncUpdate", W.BOOL),
            ("rgbReserved", ctypes.c_ubyte * 32),
        ]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", W.DWORD),
            ("rcMonitor", W.RECT),
            ("rcWork", W.RECT),
            ("dwFlags", W.DWORD),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", W.DWORD), ("biWidth", W.LONG), ("biHeight", W.LONG),
            ("biPlanes", W.WORD), ("biBitCount", W.WORD), ("biCompression", W.DWORD),
            ("biSizeImage", W.DWORD), ("biXPelsPerMeter", W.LONG),
            ("biYPelsPerMeter", W.LONG), ("biClrUsed", W.DWORD),
            ("biClrImportant", W.DWORD),
        ]

    class _RGBQUAD(ctypes.Structure):
        _fields_ = [("rgbBlue", ctypes.c_ubyte), ("rgbGreen", ctypes.c_ubyte),
                    ("rgbRed", ctypes.c_ubyte), ("rgbReserved", ctypes.c_ubyte)]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", _RGBQUAD * 1)]

    class _BLENDFUNCTION(ctypes.Structure):
        _fields_ = [
            ("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
            ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte),
        ]

    WS_POPUP = 0x80000000
    WS_CHILD = 0x40000000
    WS_CLIPSIBLINGS = 0x04000000
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_LAYERED = 0x00080000
    WS_EX_NOACTIVATE = 0x08000000
    WS_EX_TRANSPARENT = 0x00000020
    LWA_ALPHA = 0x00000002
    LWA_COLORKEY = 0x00000001
    HWND_TOP = 0
    SWP_NOSIZE = 0x0001
    SWP_NOMOVE = 0x0002
    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010
    SWP_SHOWWINDOW = 0x0040
    SWP_HIDEWINDOW = 0x0080
    SW_HIDE = 0
    GWL_STYLE = -16
    GWL_EXSTYLE = -20
    GW_CHILD = 5
    GW_HWNDNEXT = 2
    GW_OWNER = 4
    WM_DESTROY = 0x0002
    WM_PAINT = 0x000F
    WM_ERASEBKGND = 0x0014
    WM_SETTINGCHANGE = 0x001A
    WM_MOUSEACTIVATE = 0x0021
    WM_MOUSEMOVE = 0x0200
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONDOWN = 0x0204
    WM_RBUTTONUP = 0x0205
    MK_RBUTTON = 0x0002
    WM_DISPLAYCHANGE = 0x007E
    WM_NULL = 0x0000
    WM_DPICHANGED = 0x02E0
    WM_THEMECHANGED = 0x031A
    MA_NOACTIVATE = 3
    TRANSPARENT = 1
    DT_SINGLELINE = 0x0020
    DT_VCENTER = 0x0004
    DT_LEFT = 0x0000
    DT_CENTER = 0x0001
    DT_NOPREFIX = 0x0800
    DT_END_ELLIPSIS = 0x8000
    FW_NORMAL = 400
    FW_BOLD = 700
    DEFAULT_CHARSET = 1
    OUT_DEFAULT_PRECIS = 0
    CLIP_DEFAULT_PRECIS = 0
    CLEARTYPE_QUALITY = 5
    ANTIALIASED_QUALITY = 4
    DEFAULT_PITCH = 0
    FF_SWISS = 0x20
    SRCCOPY = 0x00CC0020
    AC_SRC_OVER = 0
    AC_SRC_ALPHA = 1
    IDC_ARROW = 32512
    MONITOR_DEFAULTTONEAREST = 2
    MF_STRING = 0x0000
    MF_SEPARATOR = 0x0800
    TPM_RIGHTBUTTON = 0x0002
    TPM_RETURNCMD = 0x0100

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _msimg32 = ctypes.WinDLL("msimg32", use_last_error=True)

    _kernel32.GetModuleHandleW.argtypes = [W.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = W.HMODULE

    _user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    _user32.RegisterClassW.restype = W.ATOM
    _user32.UnregisterClassW.argtypes = [W.LPCWSTR, W.HINSTANCE]
    _user32.UnregisterClassW.restype = W.BOOL
    _user32.CreateWindowExW.argtypes = [
        W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID,
    ]
    _user32.CreateWindowExW.restype = W.HWND
    _user32.DestroyWindow.argtypes = [W.HWND]
    _user32.DestroyWindow.restype = W.BOOL
    _user32.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    _user32.DefWindowProcW.restype = LRESULT
    _user32.FindWindowW.argtypes = [W.LPCWSTR, W.LPCWSTR]
    _user32.FindWindowW.restype = W.HWND
    _user32.FindWindowExW.argtypes = [W.HWND, W.HWND, W.LPCWSTR, W.LPCWSTR]
    _user32.FindWindowExW.restype = W.HWND
    _user32.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
    _user32.GetWindowRect.restype = W.BOOL
    _user32.GetClientRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
    _user32.GetClientRect.restype = W.BOOL
    _user32.ClientToScreen.argtypes = [W.HWND, ctypes.POINTER(W.POINT)]
    _user32.ClientToScreen.restype = W.BOOL
    _user32.IsWindowVisible.argtypes = [W.HWND]
    _user32.IsWindowVisible.restype = W.BOOL
    _user32.IsWindow.argtypes = [W.HWND]
    _user32.IsWindow.restype = W.BOOL
    _user32.GetParent.argtypes = [W.HWND]
    _user32.GetParent.restype = W.HWND
    _user32.SetParent.argtypes = [W.HWND, W.HWND]
    _user32.SetParent.restype = W.HWND
    _user32.GetWindow.argtypes = [W.HWND, W.UINT]
    _user32.GetWindow.restype = W.HWND
    _user32.GetWindowLongW.argtypes = [W.HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = ctypes.c_long
    _user32.SetWindowLongW.argtypes = [W.HWND, ctypes.c_int, ctypes.c_long]
    _user32.SetWindowLongW.restype = ctypes.c_long
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = W.HWND
    _user32.GetClassNameW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.MonitorFromWindow.argtypes = [W.HWND, W.DWORD]
    _user32.MonitorFromWindow.restype = W.HANDLE
    _user32.GetMonitorInfoW.argtypes = [W.HANDLE, ctypes.POINTER(MONITORINFO)]
    _user32.GetMonitorInfoW.restype = W.BOOL
    _user32.GetDC.argtypes = [W.HWND]
    _user32.GetDC.restype = W.HDC
    _user32.ReleaseDC.argtypes = [W.HWND, W.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.FillRect.argtypes = [W.HDC, ctypes.POINTER(W.RECT), W.HBRUSH]
    _user32.FillRect.restype = ctypes.c_int
    _user32.DrawTextW.argtypes = [
        W.HDC, W.LPCWSTR, ctypes.c_int, ctypes.POINTER(W.RECT), W.UINT,
    ]
    _user32.DrawTextW.restype = ctypes.c_int
    _user32.BeginPaint.argtypes = [W.HWND, ctypes.POINTER(PAINTSTRUCT)]
    _user32.BeginPaint.restype = W.HDC
    _user32.EndPaint.argtypes = [W.HWND, ctypes.POINTER(PAINTSTRUCT)]
    _user32.EndPaint.restype = W.BOOL
    _user32.InvalidateRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT), W.BOOL]
    _user32.InvalidateRect.restype = W.BOOL
    _user32.UpdateWindow.argtypes = [W.HWND]
    _user32.UpdateWindow.restype = W.BOOL
    _user32.ShowWindow.argtypes = [W.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = W.BOOL
    _user32.SetWindowPos.argtypes = [
        W.HWND, W.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.UINT,
    ]
    _user32.SetWindowPos.restype = W.BOOL
    _user32.CreatePopupMenu.argtypes = []
    _user32.CreatePopupMenu.restype = W.HMENU
    _user32.AppendMenuW.argtypes = [W.HMENU, W.UINT, ctypes.c_uint, W.LPCWSTR]
    _user32.AppendMenuW.restype = W.BOOL
    _user32.DestroyMenu.argtypes = [W.HMENU]
    _user32.DestroyMenu.restype = W.BOOL
    _user32.SetForegroundWindow.argtypes = [W.HWND]
    _user32.SetForegroundWindow.restype = W.BOOL
    _user32.BringWindowToTop.argtypes = [W.HWND]
    _user32.BringWindowToTop.restype = W.BOOL
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(W.POINT)]
    _user32.GetCursorPos.restype = W.BOOL
    _user32.TrackPopupMenu.argtypes = [
        W.HMENU, W.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.HWND, W.LPVOID,
    ]
    _user32.TrackPopupMenu.restype = W.UINT
    _user32.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    _user32.PostMessageW.restype = W.BOOL
    _user32.ScreenToClient.argtypes = [W.HWND, ctypes.POINTER(W.POINT)]
    _user32.ScreenToClient.restype = W.BOOL
    _user32.LoadCursorW.argtypes = [W.HINSTANCE, ctypes.c_void_p]
    _user32.LoadCursorW.restype = W.HCURSOR
    try:
        _user32.GetDpiForWindow.argtypes = [W.HWND]
        _user32.GetDpiForWindow.restype = W.UINT
    except AttributeError:
        pass

    _gdi32.CreateCompatibleDC.argtypes = [W.HDC]
    _gdi32.CreateCompatibleDC.restype = W.HDC
    _gdi32.CreateCompatibleBitmap.argtypes = [W.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.CreateCompatibleBitmap.restype = W.HBITMAP
    _gdi32.CreateDIBSection.argtypes = [
        W.HDC, ctypes.POINTER(_BITMAPINFO), W.UINT,
        ctypes.POINTER(ctypes.c_void_p), W.HANDLE, W.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = W.HBITMAP
    _gdi32.SelectObject.argtypes = [W.HDC, W.HGDIOBJ]
    _gdi32.SelectObject.restype = W.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [W.HGDIOBJ]
    _gdi32.DeleteObject.restype = W.BOOL
    _gdi32.DeleteDC.argtypes = [W.HDC]
    _gdi32.DeleteDC.restype = W.BOOL
    _gdi32.GdiFlush.argtypes = []
    _gdi32.GdiFlush.restype = W.BOOL
    _gdi32.CreateSolidBrush.argtypes = [W.COLORREF]
    _gdi32.CreateSolidBrush.restype = W.HBRUSH
    _gdi32.SetBkMode.argtypes = [W.HDC, ctypes.c_int]
    _gdi32.SetBkMode.restype = ctypes.c_int
    _gdi32.SetTextColor.argtypes = [W.HDC, W.COLORREF]
    _gdi32.SetTextColor.restype = W.COLORREF
    _gdi32.BitBlt.argtypes = [
        W.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        W.HDC, ctypes.c_int, ctypes.c_int, W.DWORD,
    ]
    _gdi32.BitBlt.restype = W.BOOL
    _gdi32.CreateFontW.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        W.DWORD, W.DWORD, W.DWORD, W.DWORD, W.DWORD, W.DWORD, W.DWORD, W.DWORD, W.LPCWSTR,
    ]
    _gdi32.CreateFontW.restype = W.HFONT
    _gdi32.GetTextExtentPoint32W.argtypes = [
        W.HDC, W.LPCWSTR, ctypes.c_int, ctypes.POINTER(W.SIZE),
    ]
    _gdi32.GetTextExtentPoint32W.restype = W.BOOL
    _gdi32.GetPixel.argtypes = [W.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.GetPixel.restype = W.DWORD
    _msimg32.AlphaBlend.argtypes = [
        W.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        W.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, _BLENDFUNCTION,
    ]
    _msimg32.AlphaBlend.restype = W.BOOL
    _user32.SetLayeredWindowAttributes.argtypes = [
        W.HWND, W.COLORREF, ctypes.c_ubyte, W.DWORD,
    ]
    _user32.SetLayeredWindowAttributes.restype = W.BOOL

    # UI Automation（仿 AF-Media-Bar 占用区探测：读取任务栏按钮/托盘真实矩形）
    class _UIA_GUID(ctypes.Structure):
        _fields_ = [("Data1", W.DWORD), ("Data2", W.WORD),
                    ("Data3", W.WORD), ("Data4", ctypes.c_ubyte * 8)]

    _CLSID_CUIAUTOMATION = _UIA_GUID(
        0xFF48DBA4, 0x60EF, 0x4201,
        (ctypes.c_ubyte * 8)(0xAA, 0x87, 0x54, 0x10, 0x3E, 0xEF, 0x59, 0x4E))
    _IID_IUIAUTOMATION = _UIA_GUID(
        0x30CBE57D, 0xD9D0, 0x452A,
        (ctypes.c_ubyte * 8)(0xAB, 0x13, 0x7A, 0xC5, 0xAC, 0x48, 0x25, 0xEE))
    _ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    _oleaut32 = ctypes.WinDLL("oleaut32", use_last_error=True)
    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, W.DWORD]
    _ole32.CoInitializeEx.restype = ctypes.c_long
    _ole32.CoUninitialize.argtypes = []
    _ole32.CoUninitialize.restype = None
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_UIA_GUID), ctypes.c_void_p, W.DWORD,
        ctypes.POINTER(_UIA_GUID), ctypes.POINTER(ctypes.c_void_p),
    ]
    _ole32.CoCreateInstance.restype = ctypes.c_long
    _oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
    _oleaut32.SysFreeString.restype = None


# 任务栏外壳窗口类：这些子窗口代表实际图标/托盘区域，始终计入占用；
# 其他占满整条任务栏的透明宿主窗口（如其他任务栏工具的全宽背景层）忽略。
_TASKBAR_SHELL_CLASSES = {
    "ReBarWindow32", "MSTaskSwWClass", "MSTaskListWClass", "TrayNotifyWnd",
    "Start", "TrayClockWClass", "TrayShowDesktopButtonWClass",
}
_TASKBAR_SKIP_CLASSES = {
    "Windows.UI.Composition.DesktopWindowContentBridge",
    "Windows.UI.Input.InputSite.WindowClass", "TrayDummySearchControl",
    "Chrome_WidgetWin_0",
}


def _class_name(hwnd) -> str:
    if not IS_WIN or not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(128)
        _user32.GetClassNameW(hwnd, buf, 128)
        return buf.value
    except Exception:  # noqa: BLE001
        return ""


def _com_call(ptr, index: int, restype, argtypes, *args):
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])
    return fn(ptr, *args)


def _com_release(ptr) -> None:
    if ptr:
        try:
            _com_call(ptr, 2, ctypes.c_ulong, [])
        except Exception:  # noqa: BLE001
            pass


def _uia_taskbar_rects(taskbar_hwnd, own_hwnd, own_class_prefix: str = "") -> List[Tuple[int, int, int, int]]:
    """通过 UI Automation 枚举任务栏后代元素矩形（屏幕坐标），排除本程序监控条与全宽背景层。

    在独立 MTA 线程调用；UIA 单次查询约数百毫秒，不占用主线程消息循环。
    """
    if not IS_WIN or not taskbar_hwnd:
        return []
    coinit = _ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED
    need_uninit = coinit in (0, 1)
    automation = None
    root = None
    condition = None
    array = None
    rects: List[Tuple[int, int, int, int]] = []
    try:
        if coinit not in (0, 1) and (coinit & 0xFFFFFFFF) != 0x80010106:
            return []
        automation = ctypes.c_void_p()
        hr = _ole32.CoCreateInstance(
            ctypes.byref(_CLSID_CUIAUTOMATION), None, 1,
            ctypes.byref(_IID_IUIAUTOMATION), ctypes.byref(automation))
        if hr != 0 or not automation.value:
            return []
        root = ctypes.c_void_p()
        hr = _com_call(automation, 6, ctypes.c_long,
                       [W.HWND, ctypes.POINTER(ctypes.c_void_p)],
                       taskbar_hwnd, ctypes.byref(root))
        if hr != 0 or not root.value:
            return []
        condition = ctypes.c_void_p()
        hr = _com_call(automation, 21, ctypes.c_long,
                       [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(condition))
        if hr != 0 or not condition.value:
            return []
        array = ctypes.c_void_p()
        hr = _com_call(root, 6, ctypes.c_long,
                       [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                       4, condition, ctypes.byref(array))  # TreeScope_Descendants
        if hr != 0 or not array.value:
            return []
        length = ctypes.c_int(0)
        _com_call(array, 3, ctypes.c_long, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(length))
        count = max(0, min(int(length.value), 512))
        tb_rc = W.RECT()
        if not _user32.GetWindowRect(taskbar_hwnd, ctypes.byref(tb_rc)):
            return []
        taskbar_width = max(1, int(tb_rc.right - tb_rc.left))
        for index in range(count):
            element = ctypes.c_void_p()
            try:
                hr = _com_call(array, 4, ctypes.c_long,
                               [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)],
                               index, ctypes.byref(element))
                if hr != 0 or not element.value:
                    continue
                rc = W.RECT()
                hr = _com_call(element, 43, ctypes.c_long, [ctypes.POINTER(W.RECT)],
                               ctypes.byref(rc))
                if hr != 0:
                    continue
                width = int(rc.right - rc.left)
                height = int(rc.bottom - rc.top)
                if width <= 8 or height <= 8:
                    continue
                native = ctypes.c_ssize_t(0)
                _com_call(element, 36, ctypes.c_long,
                          [ctypes.POINTER(ctypes.c_ssize_t)], ctypes.byref(native))
                if own_hwnd and int(native.value) == int(own_hwnd):
                    continue
                cls_ptr = ctypes.c_void_p()
                cls_name = ""
                try:
                    hr = _com_call(element, 30, ctypes.c_long,
                                   [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(cls_ptr))
                    if hr == 0 and cls_ptr.value:
                        cls_name = ctypes.wstring_at(cls_ptr.value)
                finally:
                    if cls_ptr.value:
                        _oleaut32.SysFreeString(cls_ptr)
                if own_class_prefix and cls_name.startswith(own_class_prefix):
                    continue
                if width >= taskbar_width * 0.8:
                    continue  # 任务栏全宽背景/框架元素
                rects.append((int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)))
            finally:
                _com_release(element)
    except Exception:  # noqa: BLE001
        return rects
    finally:
        _com_release(array)
        _com_release(condition)
        _com_release(root)
        _com_release(automation)
        if need_uninit:
            try:
                _ole32.CoUninitialize()
            except Exception:  # noqa: BLE001
                pass
    return rects


class TaskbarMonitor:
    """任务栏监控条控制器：停靠为任务栏子窗口、后台采样遥测、自适应布局与自绘。"""

    def __init__(
        self,
        on_open: Optional[Callable[[], None]] = None,
        on_disable: Optional[Callable[[], None]] = None,
        on_exit: Optional[Callable[[], None]] = None,
        telemetry_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        options_provider: Optional[Callable[[], Dict[str, Any]]] = None,
    ):
        self.on_open = on_open or (lambda: None)
        self.on_disable = on_disable or (lambda: None)
        self.on_exit = on_exit or (lambda: None)
        self._telemetry_provider = telemetry_provider or (lambda: {})
        self._options_provider = options_provider
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._stats: Dict[str, Any] = {}
        self._stats_version = 0
        self._drawn_version = -1
        self._options: Dict[str, Any] = {}
        self._item_texts: List[Dict[str, str]] = []
        self._icon_state: Dict[str, Any] = {}
        self._painted_icon_key: Optional[Tuple[str, int, int]] = None
        self._running = False
        self._hwnd = None
        self._hwnd_input = None
        self._parent_hwnd = None
        self._class_name = f"MXDexTaskbarMonitor_{id(self):x}"
        self._wndproc = WNDPROC(self._wnd_proc) if IS_WIN else None
        self._hfont = None
        self._font_sig = None
        self._font_px = 14
        self._pad_left = 9
        self._pad_right = 12
        self._gap = 7
        self._icon_size = 20
        self._icon_cache: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
        self._bg_color = 0x00202020
        self._text_color = 0x00FFFFFF
        self._text = ""
        self._visible = False
        self._rect = None
        self._force_layout = True
        self._last_dock = 0.0
        self._last_bg = 0.0
        self._last_free_ranges: List[Tuple[int, int]] = []
        self._click_through_hwnds: List[Any] = []
        self._click_through_until = 0.0
        self._uia_stop = threading.Event()
        self._uia_thread: Optional[threading.Thread] = None
        self._uia_lock = threading.Lock()
        self._uia_rects: List[Tuple[int, int, int, int]] = []
        self._uia_hwnd = None
        self._visual_cache: Dict[str, Any] = {"key": None, "at": 0.0, "ranges": []}
        self._layout_info: Dict[str, Any] = self._empty_layout_info("stopped")

    # ------------------------------------------------------------------ 状态查询
    @staticmethod
    def _empty_layout_info(state: str, reason: str = "", available: int = 0,
                           required: int = 0, visible: Optional[List[str]] = None,
                           dropped: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
        dropped = dropped or []
        return {
            "state": state,
            "reason": reason,
            "available_width": int(available),
            "required_width": int(required),
            "visible_items": list(visible or []),
            "dropped_items": [item.get("key", "") for item in dropped],
            "dropped_labels": [item.get("label", item.get("key", "")) for item in dropped],
        }

    def layout_info(self) -> Dict[str, Any]:
        with self._lock:
            info = dict(self._layout_info)
            info["visible_items"] = list(info.get("visible_items") or [])
            info["dropped_items"] = list(info.get("dropped_items") or [])
            info["dropped_labels"] = list(info.get("dropped_labels") or [])
            return info

    def is_running(self) -> bool:
        return bool(self._running and self._hwnd)

    def debug_free_ranges(self) -> List[Tuple[int, int]]:
        return list(self._last_free_ranges)

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> bool:
        if not IS_WIN:
            return False
        if self._running and self._hwnd:
            return True
        if not self._create_window():
            return False
        self._running = True
        self._stop_event.clear()
        self._force_layout = True
        self._last_dock = 0.0
        self._last_bg = 0.0
        self._drawn_version = -1
        self._options = self._current_options()
        self._item_texts = build_item_texts({}, self._options)
        self._update_layout(time.monotonic(), force=True)
        self._thread = threading.Thread(
            target=self._worker_loop, name="taskbar-monitor", daemon=True)
        self._thread.start()
        self._uia_stop.clear()
        self._uia_thread = threading.Thread(
            target=self._uia_loop, name="taskbar-uia-probe", daemon=True)
        self._uia_thread.start()
        return True

    def stop(self) -> None:
        if not IS_WIN:
            return
        self._running = False
        self._restore_click_through()
        try:
            self._stop_event.set()
        except Exception:  # noqa: BLE001
            pass
        self._uia_stop.set()
        uia_thread, self._uia_thread = self._uia_thread, None
        if uia_thread is not None and uia_thread.is_alive():
            uia_thread.join(timeout=0.8)
        with self._uia_lock:
            self._uia_rects = []
            self._uia_hwnd = None
        self._visual_cache = {"key": None, "at": 0.0, "ranges": []}
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
        hwnd, self._hwnd = self._hwnd, None
        hwnd_input, self._hwnd_input = self._hwnd_input, None
        for win in (hwnd_input, hwnd):
            if win:
                try:
                    _user32.ShowWindow(win, SW_HIDE)
                    if _user32.GetParent(win):
                        _user32.SetParent(win, None)
                    _user32.DestroyWindow(win)
                except Exception:  # noqa: BLE001
                    pass
        self._parent_hwnd = None
        if self._class_name:
            try:
                _user32.UnregisterClassW(self._class_name, _kernel32.GetModuleHandleW(None))
            except Exception:  # noqa: BLE001
                pass
        if self._hfont:
            try:
                _gdi32.DeleteObject(self._hfont)
            except Exception:  # noqa: BLE001
                pass
            self._hfont = None
        self._clear_icon_cache()
        self._painted_icon_key = None
        self._visible = False
        self._rect = None
        self._drawn_version = -1
        self._force_layout = True
        with self._lock:
            self._layout_info = self._empty_layout_info("stopped")

    def refresh_options(self) -> None:
        """显示项/顺序/字体/图标变化后立即重算布局并重绘。"""
        self._force_layout = True

    def _uia_loop(self) -> None:
        """后台串行探测任务栏 UI Automation 占用矩形（约每 4 秒刷新一次）。"""
        while not self._uia_stop.is_set():
            try:
                taskbar = _user32.FindWindowW("Shell_TrayWnd", None)
                own = self._hwnd
                if taskbar and own:
                    rects = _uia_taskbar_rects(taskbar, own, "MXDexTaskbarMonitor")
                    with self._uia_lock:
                        changed = rects != self._uia_rects or taskbar != self._uia_hwnd
                        self._uia_rects = rects
                        self._uia_hwnd = taskbar
                    if changed:
                        self._force_layout = True
            except Exception as exc:  # noqa: BLE001
                self._log_error("uia", exc)
            if self._uia_stop.wait(4.0):
                break

    # ------------------------------------------------------------------ 后台遥测
    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                telemetry = {}
                try:
                    telemetry = self._telemetry_provider() or {}
                except Exception:  # noqa: BLE001
                    telemetry = {}
                stats = hardware.taskbar_stats(dict(telemetry), max_age=TASKBAR_REFRESH_INTERVAL * 0.9)
                with self._lock:
                    self._stats = dict(stats)
                    self._stats_version += 1
            except Exception as exc:  # noqa: BLE001
                self._log_error("worker", exc)
            if self._stop_event.wait(TASKBAR_REFRESH_INTERVAL):
                break

    def _current_options(self) -> Dict[str, Any]:
        if self._options_provider is not None:
            try:
                opts = self._options_provider()
                if isinstance(opts, dict):
                    return opts
            except Exception:  # noqa: BLE001
                pass
        try:
            return preferences.taskbar_monitor()
        except Exception:  # noqa: BLE001
            return {"enabled": True, "items": dict(preferences.TASKBAR_DEFAULT_ITEMS)}

    # ------------------------------------------------------------------ 错误记录
    @staticmethod
    def _log_error(where: str, exc: BaseException) -> None:
        try:
            log = Path(__file__).resolve().parents[2] / "runtime" / "taskbar_error.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{where}] {exc!r}\n")
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 窗口过程
    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_PAINT:
                self._paint(hwnd)
                return 0
            if msg == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
            if msg in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self.on_open()
                return 0
            if msg == WM_RBUTTONDOWN:
                return 0
            if msg == WM_RBUTTONUP:
                if right_click_passthrough_enabled(self._current_options()):
                    self._forward_right_click_to_taskbar(hwnd)
                else:
                    self._show_menu(hwnd)
                return 0
            if msg in (WM_SETTINGCHANGE, WM_DISPLAYCHANGE, WM_THEMECHANGED):
                self._force_layout = True
                self._last_dock = 0.0
                self._last_bg = 0.0
                return 0
            if msg == WM_DPICHANGED:
                self._font_sig = None
                self._force_layout = True
                self._last_dock = 0.0
                return 0
            if msg == WM_DESTROY:
                return 0
        except Exception as exc:  # noqa: BLE001
            self._log_error("wndproc", exc)
            return 0
        if not IS_WIN:
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _set_click_through(self, hwnd, enabled: bool) -> None:
        """切换窗口鼠标穿透（WS_EX_TRANSPARENT）。"""
        if not hwnd:
            return
        try:
            if not _user32.IsWindow(hwnd):
                return
            ex_style = int(_user32.GetWindowLongW(hwnd, GWL_EXSTYLE)) & 0xFFFFFFFF
            if enabled:
                new_style = ex_style | WS_EX_TRANSPARENT
            else:
                new_style = ex_style & ~WS_EX_TRANSPARENT
            if new_style != ex_style:
                _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
        except Exception as exc:  # noqa: BLE001
            self._log_error("click-through", exc)

    def _restore_click_through(self) -> None:
        with self._lock:
            hwnds = list(self._click_through_hwnds)
            self._click_through_hwnds = []
            self._click_through_until = 0.0
        for hwnd in hwnds:
            self._set_click_through(hwnd, False)

    def _forward_right_click_to_taskbar(self, hwnd) -> None:
        """关闭右键菜单（透传）：不弹出监控菜单，把右键消息转发给任务栏自身。"""
        try:
            taskbar = _user32.GetParent(hwnd) or _user32.FindWindowW("Shell_TrayWnd", None)
            if not taskbar:
                return
            pt = W.POINT()
            if not _user32.GetCursorPos(ctypes.byref(pt)):
                return
            _user32.ScreenToClient(taskbar, ctypes.byref(pt))
            lparam = (((int(pt.y) & 0xFFFF) << 16) | (int(pt.x) & 0xFFFF))
            # 短暂让监控条（视觉窗口 + 输入盾）鼠标穿透，确保任务栏命中检测命中自身
            targets: List[Any] = []
            for win in (hwnd, self._hwnd_input, self._hwnd):
                if win and win not in targets:
                    targets.append(win)
            for win in targets:
                self._set_click_through(win, True)
            with self._lock:
                self._click_through_hwnds = targets
                self._click_through_until = time.monotonic() + _PASSTHROUGH_RESTORE_DELAY
            _user32.PostMessageW(taskbar, WM_MOUSEMOVE, 0, lparam)
            _user32.PostMessageW(taskbar, WM_RBUTTONDOWN, MK_RBUTTON, lparam)
            _user32.PostMessageW(taskbar, WM_RBUTTONUP, 0, lparam)
        except Exception as exc:  # noqa: BLE001
            self._log_error("passthrough", exc)
            self._restore_click_through()

    def _show_menu(self, hwnd) -> None:
        menu = _user32.CreatePopupMenu()
        cmd = 0
        try:
            _user32.AppendMenuW(menu, MF_STRING, _MENU_OPEN, "打开控制面板")
            _user32.AppendMenuW(menu, MF_STRING, _MENU_DISABLE, "隐藏任务栏监控")
            _user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            _user32.AppendMenuW(menu, MF_STRING, _MENU_EXIT, "退出程序")
            _user32.SetForegroundWindow(hwnd)
            _user32.BringWindowToTop(hwnd)
            pt = W.POINT()
            _user32.GetCursorPos(ctypes.byref(pt))
            cmd = _user32.TrackPopupMenu(
                menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, pt.x, pt.y, 0, hwnd, None)
            _user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            _user32.DestroyMenu(menu)
        try:
            if cmd == _MENU_OPEN:
                self.on_open()
            elif cmd == _MENU_DISABLE:
                self.on_disable()
            elif cmd == _MENU_EXIT:
                self.on_exit()
        except Exception as exc:  # noqa: BLE001
            self._log_error("menu-action", exc)

    # ------------------------------------------------------------------ 创建与停靠
    def _create_window(self) -> bool:
        hinst = _kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.style = 0
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.hCursor = _user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
        wc.lpszClassName = self._class_name
        if not _user32.RegisterClassW(ctypes.byref(wc)):
            last_error = ctypes.get_last_error()
            if last_error != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                self._log_error("RegisterClassW", OSError(last_error, "RegisterClassW failed"))
                return False
        # 使用 WS_EX_LAYERED 子窗口：Win11 任务栏图标由 XAML/DirectComposition 绘制，
        # 普通 GDI 子窗口会被其盖住；分层子窗口与 AF-Media-Bar 一样由 DWM 合成在最上层
        ex_style = WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED
        hwnd = _user32.CreateWindowExW(
            ex_style, self._class_name, "MXDex 任务栏监控", WS_POPUP,
            0, 0, 0, 0, None, None, hinst, None)
        if not hwnd:
            self._log_error("CreateWindowExW", OSError(ctypes.get_last_error(), "CreateWindowExW failed"))
            try:
                _user32.UnregisterClassW(self._class_name, hinst)
            except Exception:  # noqa: BLE001
                pass
            return False
        self._hwnd = hwnd
        # 输入盾：透明背景（色键）会让背景像素鼠标穿透，另建一个几乎不可见（alpha=1）
        # 的分层兄弟窗口覆盖整条监控区域，用于接收整个矩形的左键/右键输入
        shield = _user32.CreateWindowExW(
            ex_style, self._class_name, "MXDex 任务栏监控输入", WS_POPUP,
            0, 0, 0, 0, None, None, hinst, None)
        self._hwnd_input = shield or None
        if not shield:
            self._log_error("CreateWindowExW(shield)",
                            OSError(ctypes.get_last_error(), "CreateWindowExW failed"))
        self._parent_hwnd = None
        self._font_sig = None
        self._bg_color = self._theme_background()
        self._update_text_color(self._bg_color)
        # 底色使用色键透明：背景像素填 _bg_color 并被色键隐藏，仅文字/图标可见
        self._apply_layered_key(hwnd)
        if self._hwnd_input:
            try:
                _user32.SetLayeredWindowAttributes(self._hwnd_input, 0, 1, LWA_ALPHA)
            except Exception as exc:  # noqa: BLE001
                self._log_error("shield-alpha", exc)
        return True

    def _apply_layered_key(self, hwnd=None) -> None:
        """将 _bg_color 设为色键，使绘制背景透明、与任务栏融为一体。"""
        hwnd = hwnd or self._hwnd
        if not hwnd or not IS_WIN or hwnd == self._hwnd_input:
            return
        try:
            if _user32.IsWindow(hwnd):
                _user32.SetLayeredWindowAttributes(hwnd, self._bg_color, 255, LWA_COLORKEY)
        except Exception as exc:  # noqa: BLE001
            self._log_error("colorkey", exc)

    def _ensure_docked(self, taskbar) -> bool:
        hwnd = self._hwnd
        if not hwnd or not taskbar or not _user32.IsWindow(hwnd):
            return False
        inp = self._hwnd_input
        inp_valid = bool(inp and _user32.IsWindow(inp))
        if (self._parent_hwnd == taskbar and _user32.GetParent(hwnd) == taskbar
                and (not inp_valid or _user32.GetParent(inp) == taskbar)):
            return True
        for win, is_input in ((hwnd, False), (inp, True)):
            if not win or not _user32.IsWindow(win):
                if not is_input:
                    return False
                continue
            style = int(_user32.GetWindowLongW(win, GWL_STYLE)) & 0xFFFFFFFF
            style = (style & ~WS_POPUP) | WS_CHILD | WS_CLIPSIBLINGS
            _user32.SetWindowLongW(win, GWL_STYLE, style)
            ex_style = int(_user32.GetWindowLongW(win, GWL_EXSTYLE)) & 0xFFFFFFFF
            ex_style = (ex_style & ~WS_EX_TOPMOST) | WS_EX_NOACTIVATE | WS_EX_LAYERED
            _user32.SetWindowLongW(win, GWL_EXSTYLE, ex_style)
            _user32.SetParent(win, taskbar)
            if is_input:
                try:
                    _user32.SetLayeredWindowAttributes(win, 0, 1, LWA_ALPHA)
                except Exception as exc:  # noqa: BLE001
                    self._log_error("shield-alpha", exc)
            else:
                self._apply_layered_key(win)
        self._parent_hwnd = taskbar
        self._rect = None
        self._visible = False
        return True

    def _dpi(self, hwnd) -> int:
        try:
            if hwnd and hasattr(_user32, "GetDpiForWindow"):
                dpi = int(_user32.GetDpiForWindow(hwnd))
                if dpi > 0:
                    return dpi
        except Exception:  # noqa: BLE001
            pass
        return 96

    def _ensure_font(self, taskbar, options: Dict[str, Any]) -> bool:
        family = str(options.get("font_family") or "Microsoft YaHei UI")
        try:
            size = int(options.get("font_size", 14))
        except (TypeError, ValueError):
            size = 14
        size = max(preferences.TASKBAR_FONT_SIZE_MIN, min(preferences.TASKBAR_FONT_SIZE_MAX, size))
        bold = bool(options.get("font_bold"))
        italic = bool(options.get("font_italic"))
        dpi = self._dpi(taskbar or self._hwnd)
        scale = max(0.75, dpi / 96.0)
        px = max(8, int(round(size * scale)))
        sig = (family, size, bold, italic, dpi)
        if sig == self._font_sig and self._hfont:
            return False
        weight = FW_BOLD if bold else FW_NORMAL
        italic_flag = 1 if italic else 0
        hfont = _gdi32.CreateFontW(
            -px, 0, 0, 0, weight, italic_flag, 0, 0,
            DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY,
            DEFAULT_PITCH | FF_SWISS, family)
        if self._hfont:
            try:
                _gdi32.DeleteObject(self._hfont)
            except Exception:  # noqa: BLE001
                pass
        self._hfont = hfont or None
        self._font_sig = sig
        self._font_px = px
        self._pad_left = max(6, int(round(px * 0.62)))
        self._pad_right = max(6, int(round(px * 0.62)))
        self._gap = max(4, int(round(px * 0.5)))
        self._clear_icon_cache()
        self._painted_icon_key = None
        return True

    def _measure_width(self, text: str) -> int:
        if not text:
            return 0
        dc = _user32.GetDC(None)
        if not dc:
            return len(text) * max(6, self._font_px // 2)
        old = None
        try:
            if self._hfont:
                old = _gdi32.SelectObject(dc, self._hfont)
            size = W.SIZE()
            if _gdi32.GetTextExtentPoint32W(dc, text, len(text), ctypes.byref(size)):
                return int(size.cx)
        finally:
            if old:
                _gdi32.SelectObject(dc, old)
            _user32.ReleaseDC(None, dc)
        return len(text) * max(6, self._font_px // 2)

    @staticmethod
    def _theme_background() -> int:
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                light = int(winreg.QueryValueEx(key, "SystemUsesLightTheme")[0])
                return 0x00F2F2F2 if light else 0x00202020
        except Exception:  # noqa: BLE001
            return 0x00202020

    def _update_text_color(self, color: int) -> None:
        r, g, b = color & 0xFF, (color >> 8) & 0xFF, (color >> 16) & 0xFF
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        self._text_color = 0x00FFFFFF if lum < 150 else 0x001B1B1B

    # ------------------------------------------------------------------ 图标
    def _clear_icon_cache(self) -> None:
        cache, self._icon_cache = self._icon_cache, {}
        for entry in cache.values():
            try:
                if entry.get("old"):
                    _gdi32.SelectObject(entry["hdc"], entry["old"])
                if entry.get("hdc"):
                    _gdi32.DeleteDC(entry["hdc"])
                if entry.get("hbitmap"):
                    _gdi32.DeleteObject(entry["hbitmap"])
            except Exception:  # noqa: BLE001
                pass

    def _get_icon_dib(self, letter: str, level: int, size: int) -> Optional[Dict[str, Any]]:
        size = max(8, min(96, int(size)))
        key = (letter, int(level), size)
        entry = self._icon_cache.get(key)
        if entry is not None:
            return entry
        pixels = render_icon_argb(letter, level, size)
        if not pixels:
            return None
        try:
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = size
            bmi.bmiHeader.biHeight = -size
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0
            bits = ctypes.c_void_p()
            hdc = _gdi32.CreateCompatibleDC(None)
            hbmp = _gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
            if not hdc or not hbmp or not bits.value:
                if hbmp:
                    _gdi32.DeleteObject(hbmp)
                if hdc:
                    _gdi32.DeleteDC(hdc)
                return None
            ctypes.memmove(bits.value, pixels, len(pixels))
            old = _gdi32.SelectObject(hdc, hbmp)
            entry = {"hdc": hdc, "hbitmap": hbmp, "old": old, "size": size}
            if len(self._icon_cache) >= 24:
                self._clear_icon_cache()
                self._painted_icon_key = None
            self._icon_cache[key] = entry
            return entry
        except Exception as exc:  # noqa: BLE001
            self._log_error("icon-dib", exc)
            return None

    # ------------------------------------------------------------------ 绘制
    def _sample_background(self, taskbar_rect) -> Optional[int]:
        hdc = _user32.GetDC(None)
        if not hdc:
            return None
        try:
            left, top, right, bottom = taskbar_rect
            width, height = right - left, bottom - top
            if width < 20 or height < 8:
                return None
            points = [
                (left + max(4, width // 200), bottom - max(3, height // 12)),
                (left + max(14, width // 100), top + max(2, height // 12)),
                (left + width // 2, top + max(2, height // 12)),
                (right - max(8, width // 300), top + max(2, height // 12)),
                (right - max(8, width // 300), bottom - max(3, height // 12)),
            ]
            colors: List[int] = []
            for x, y in points:
                c = int(_gdi32.GetPixel(hdc, int(x), int(y)))
                if c != 0xFFFFFFFF:
                    colors.append(c & 0xFFFFFF)
            if not colors:
                return None
            colors.sort(key=lambda c: (c & 0xFF) + ((c >> 8) & 0xFF) + ((c >> 16) & 0xFF))
            return colors[len(colors) // 2]
        except Exception:  # noqa: BLE001
            return None
        finally:
            _user32.ReleaseDC(None, hdc)

    def _paint(self, hwnd) -> None:
        ps = PAINTSTRUCT()
        hdc = _user32.BeginPaint(hwnd, ctypes.byref(ps))
        if not hdc:
            return
        if hwnd == self._hwnd_input:
            try:
                rc = W.RECT()
                _user32.GetClientRect(hwnd, ctypes.byref(rc))
                brush = _gdi32.CreateSolidBrush(self._bg_color)
                _user32.FillRect(hdc, ctypes.byref(rc), brush)
                _gdi32.DeleteObject(brush)
            finally:
                _user32.EndPaint(hwnd, ctypes.byref(ps))
            return
        try:
            rc = W.RECT()
            _user32.GetClientRect(hwnd, ctypes.byref(rc))
            width, height = max(1, int(rc.right)), max(1, int(rc.bottom))
            mem_dc = _gdi32.CreateCompatibleDC(hdc)
            bmp = _gdi32.CreateCompatibleBitmap(hdc, width, height)
            old_bmp = _gdi32.SelectObject(mem_dc, bmp) if bmp else None
            brush = _gdi32.CreateSolidBrush(self._bg_color)
            _user32.FillRect(mem_dc, ctypes.byref(rc), brush)
            _gdi32.DeleteObject(brush)
            _gdi32.SetBkMode(mem_dc, TRANSPARENT)
            _gdi32.SetTextColor(mem_dc, self._text_color)
            icon_size = max(8, min(self._icon_size, max(8, height - 4)))
            icon_entry = None
            if self._icon_state:
                icon_entry = self._get_icon_dib(
                    str(self._icon_state.get("letter", "C")),
                    int(self._icon_state.get("level", 0)), icon_size)
            if icon_entry is not None:
                blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
                _msimg32.AlphaBlend(
                    mem_dc, self._pad_left, max(0, (height - icon_size) // 2),
                    icon_size, icon_size, icon_entry["hdc"], 0, 0, icon_size, icon_size, blend)
            old_font = None
            if self._hfont:
                old_font = _gdi32.SelectObject(mem_dc, self._hfont)
            if self._text:
                left = self._pad_left + icon_size + self._gap
                right = width - self._pad_right
                if right <= left:
                    right = width - 2
                trect = W.RECT(left, 0, max(left + 1, right), height)
                _user32.DrawTextW(
                    mem_dc, self._text, len(self._text), ctypes.byref(trect),
                    DT_SINGLELINE | DT_VCENTER | DT_LEFT | DT_NOPREFIX | DT_END_ELLIPSIS)
            if old_font:
                _gdi32.SelectObject(mem_dc, old_font)
            if bmp:
                _gdi32.BitBlt(hdc, 0, 0, width, height, mem_dc, 0, 0, SRCCOPY)
                if old_bmp:
                    _gdi32.SelectObject(mem_dc, old_bmp)
                _gdi32.DeleteObject(bmp)
            _gdi32.DeleteDC(mem_dc)
        finally:
            _user32.EndPaint(hwnd, ctypes.byref(ps))

    # ------------------------------------------------------------------ 任务栏空闲区域
    @staticmethod
    def _get_rect(hwnd):
        rc = W.RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            return None
        return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))

    @staticmethod
    def _monitor_info(hwnd):
        monitor = _user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not monitor:
            return None
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not _user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None
        return info

    def _foreground_fullscreen(self, monitor_rect) -> bool:
        try:
            fg = _user32.GetForegroundWindow()
            if not fg or fg in (self._hwnd, self._hwnd_input):
                return False
            name = _class_name(fg)
            if name in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                        "ApplicationManager_DesktopShellWindow"):
                return False
            if _user32.GetWindow(fg, GW_OWNER):
                return False
            rc = self._get_rect(fg)
            if not rc:
                return False
            ml, mt, mr, mb = monitor_rect
            return (rc[0] <= ml + 1 and rc[1] <= mt + 1
                    and rc[2] >= mr - 1 and rc[3] >= mb - 1
                    and bool(_user32.IsWindowVisible(fg)))
        except Exception:  # noqa: BLE001
            return False

    def _occupied_ranges(self, taskbar, origin_x: int, taskbar_w: int,
                         taskbar_screen: Tuple[int, int, int, int]) -> List[Tuple[int, int]]:
        """枚举任务栏直接子窗口，返回客户区坐标下的占用区间。"""
        occupied: List[Tuple[int, int]] = []
        screen_l, screen_t, screen_r, screen_b = taskbar_screen
        child = _user32.GetWindow(taskbar, GW_CHILD)
        guard = 0
        while child and guard < 256:
            guard += 1
            next_child = _user32.GetWindow(child, GW_HWNDNEXT)
            try:
                if child == self._hwnd:
                    child = next_child
                    continue
                name = _class_name(child)
                if (not name or name in _TASKBAR_SKIP_CLASSES
                        or name.startswith("MXDexTaskbarMonitor")):
                    child = next_child
                    continue
                known = name in _TASKBAR_SHELL_CLASSES
                visible = bool(_user32.IsWindowVisible(child))
                if not visible and not known:
                    child = next_child
                    continue
                rc = self._get_rect(child)
                if not rc:
                    child = next_child
                    continue
                left, top, right, bottom = rc
                if right <= left or bottom <= top:
                    child = next_child
                    continue
                if right <= screen_l or left >= screen_r or bottom <= screen_t or top >= screen_b:
                    child = next_child
                    continue
                if (left < screen_l - 8 or right > screen_r + 8
                        or top < screen_t - 8 or bottom > screen_b + 8):
                    child = next_child
                    continue
                width = right - left
                height = bottom - top
                if not known and width >= taskbar_w * 0.8 and height >= (screen_b - screen_t) * 0.8:
                    # 全宽透明宿主/背景层（如其他任务栏工具的背景窗口），忽略
                    child = next_child
                    continue
                x1 = max(0, left - origin_x)
                x2 = min(taskbar_w, right - origin_x)
                if x2 > x1:
                    occupied.append((x1, x2))
            except Exception:  # noqa: BLE001
                pass
            child = next_child
        return occupied

    def _capture_taskbar(self, x: int, y: int, width: int, height: int) -> Optional[bytes]:
        """屏幕抓取任务栏区域（32 位 BGRA 顶向下），用于识别真实可见图标/托盘占用。"""
        if width <= 0 or height <= 0:
            return None
        screen_dc = mem_dc = None
        hbmp = None
        old = None
        try:
            screen_dc = _user32.GetDC(None)
            if not screen_dc:
                return None
            mem_dc = _gdi32.CreateCompatibleDC(screen_dc)
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = width
            bmi.bmiHeader.biHeight = -height
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0
            bits = ctypes.c_void_p()
            hbmp = _gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), 0,
                                           ctypes.byref(bits), None, 0)
            if not mem_dc or not hbmp or not bits.value:
                return None
            old = _gdi32.SelectObject(mem_dc, hbmp)
            if not _gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc, x, y, SRCCOPY):
                return None
            return ctypes.string_at(bits.value, width * height * 4)
        except Exception:  # noqa: BLE001
            return None
        finally:
            try:
                if mem_dc and old:
                    _gdi32.SelectObject(mem_dc, old)
                if hbmp:
                    _gdi32.DeleteObject(hbmp)
                if mem_dc:
                    _gdi32.DeleteDC(mem_dc)
                if screen_dc:
                    _user32.ReleaseDC(None, screen_dc)
            except Exception:  # noqa: BLE001
                pass

    def _visual_occupied_ranges(self, now: float, force: bool,
                                taskbar_screen: Tuple[int, int, int, int]) -> List[Tuple[int, int]]:
        """抓取任务栏屏幕像素，按“与背景色差异”识别真实可见图标/托盘/其他工具占用区间。

        由于 Win11 任务栏图标由 XAML 合成绘制（ReBarWindow32 矩形不含全部按钮），
        像素占用是 Shell 子窗口矩形的重要补充；本窗口可见时掩码自身列。
        """
        x, y, right, bottom = taskbar_screen
        width, height = right - x, bottom - y
        if width < 60 or height < 12:
            return []
        own_key = tuple(self._rect) if (self._visible and self._rect) else None
        key = (x, y, width, height, own_key)
        cache = self._visual_cache
        if (not force and cache.get("key") == key
                and now - float(cache.get("at") or 0.0) < 0.7):
            return list(cache.get("ranges") or [])
        raw = self._capture_taskbar(x, y, width, height)
        if raw is None:
            return list(cache.get("ranges") or [])
        # 背景色取任务栏上下边缘像素中位数（避开中间图标区与圆角）
        samples_b: List[int] = []
        samples_g: List[int] = []
        samples_r: List[int] = []
        for sy in (1, 2, max(2, height - 3), max(1, height - 2)):
            if sy >= height:
                continue
            base_row = sy * width
            for sx in range(0, width, max(8, width // 160)):
                offset = (base_row + sx) * 4
                samples_b.append(raw[offset])
                samples_g.append(raw[offset + 1])
                samples_r.append(raw[offset + 2])
        if not samples_b:
            return []
        samples_b.sort()
        samples_g.sort()
        samples_r.sort()
        mid = len(samples_b) // 2
        bg_b, bg_g, bg_r = samples_b[mid], samples_g[mid], samples_r[mid]
        threshold = 55
        y_start = max(3, height // 8)
        y_end = max(y_start + 1, height - y_start)
        y_rows = list(range(y_start, y_end, 2))
        content = bytearray(width)
        own_l = own_r = -1
        if own_key is not None:
            own_l, own_r = int(own_key[0]), int(own_key[2])
        for col in range(width):
            if own_l <= col < own_r:
                continue
            for row in y_rows:
                offset = (row * width + col) * 4
                db = raw[offset] - bg_b
                dg = raw[offset + 1] - bg_g
                dr = raw[offset + 2] - bg_r
                if (db > threshold or db < -threshold
                        or dg > threshold or dg < -threshold
                        or dr > threshold or dr < -threshold):
                    content[col] = 1
                    break
        pad = max(10, int(round(self._font_px * 0.85)))
        ranges: List[Tuple[int, int]] = []
        col = 0
        while col < width:
            if not content[col]:
                col += 1
                continue
            start = col
            while col < width and content[col]:
                col += 1
            a = max(0, start - pad)
            b = min(width, col + pad)
            if ranges and a <= ranges[-1][1]:
                ranges[-1] = (ranges[-1][0], max(ranges[-1][1], b))
            else:
                ranges.append((a, b))
        self._visual_cache = {"key": key, "at": now, "ranges": ranges}
        return list(ranges)

    def _uia_occupied_ranges(self, taskbar, origin_x: int, taskbar_w: int,
                             taskbar_screen: Tuple[int, int, int, int]) -> List[Tuple[int, int]]:
        with self._uia_lock:
            if self._uia_hwnd != taskbar or not self._uia_rects:
                return []
            rects = list(self._uia_rects)
        screen_t, screen_b = taskbar_screen[1], taskbar_screen[3]
        result: List[Tuple[int, int]] = []
        for left, top, right, bottom in rects:
            if bottom <= screen_t or top >= screen_b:
                continue
            x1 = max(0, int(left) - origin_x)
            x2 = min(taskbar_w, int(right) - origin_x)
            if x2 > x1:
                result.append((x1, x2))
        return result

    def _hide_window(self, state: str, reason: str, available: int = 0, required: int = 0,
                     dropped: Optional[List[Dict[str, str]]] = None) -> None:
        if self._visible:
            for win in (self._hwnd, self._hwnd_input):
                if win:
                    try:
                        _user32.ShowWindow(win, SW_HIDE)
                    except Exception:  # noqa: BLE001
                        pass
        self._visible = False
        self._rect = None
        with self._lock:
            self._layout_info = self._empty_layout_info(
                state, reason=reason, available=available, required=required, dropped=dropped)

    def _update_layout(self, now: float, force: bool = False) -> None:
        hwnd = self._hwnd
        if not hwnd or not self._running:
            return
        if not _user32.IsWindow(hwnd):
            # 任务栏（Explorer）重建后旧子窗口可能被销毁：重新创建并等待停靠
            self._hwnd = None
            self._hwnd_input = None
            self._parent_hwnd = None
            if not self._create_window():
                return
            hwnd = self._hwnd
            force = True
        taskbar = _user32.FindWindowW("Shell_TrayWnd", None)
        if not taskbar or not _user32.IsWindowVisible(taskbar):
            self._hide_window("hidden_other", "taskbar_hidden")
            return
        if not self._ensure_docked(taskbar):
            self._hide_window("hidden_other", "dock_failed")
            return
        client = W.RECT()
        if not _user32.GetClientRect(taskbar, ctypes.byref(client)):
            self._hide_window("hidden_other", "taskbar_rect")
            return
        taskbar_w, taskbar_h = int(client.right), int(client.bottom)
        if taskbar_w < 60 or taskbar_h < 12 or taskbar_w < taskbar_h * 2:
            self._hide_window("hidden_other", "vertical_or_small_taskbar")
            return
        origin = W.POINT(0, 0)
        _user32.ClientToScreen(taskbar, ctypes.byref(origin))
        origin_x, origin_y = int(origin.x), int(origin.y)
        taskbar_screen = (origin_x, origin_y, origin_x + taskbar_w, origin_y + taskbar_h)
        info = self._monitor_info(taskbar)
        if info:
            mon = info.rcMonitor
            visible_h = max(0, min(taskbar_screen[3], int(mon.bottom))
                            - max(taskbar_screen[1], int(mon.top)))
            if visible_h < max(12, taskbar_h // 2):
                self._hide_window("hidden_other", "taskbar_autohide")
                return
            if self._foreground_fullscreen((int(mon.left), int(mon.top),
                                            int(mon.right), int(mon.bottom))):
                self._hide_window("hidden_other", "fullscreen")
                return

        options = self._options or self._current_options()
        self._options = options
        self._ensure_font(taskbar, options)
        icon_size = max(12, min(int(round(self._font_px * 1.43)), max(12, taskbar_h - 8)))
        self._icon_size = icon_size

        occupied = self._occupied_ranges(taskbar, origin_x, taskbar_w, taskbar_screen)
        occupied += self._visual_occupied_ranges(now, force, taskbar_screen)
        occupied += self._uia_occupied_ranges(taskbar, origin_x, taskbar_w, taskbar_screen)
        free = compute_free_ranges(taskbar_w, occupied, TASKBAR_SPACE_GAP)
        self._last_free_ranges = free
        target = free[-1] if free else None  # 贴靠托盘右侧（最右空闲区间）
        stats = self._stats or {}
        icon_state = compute_icon_state(stats, options)
        self._icon_state = icon_state

        # 背景色采样（任务栏配色/主题变化）
        bg_changed = False
        if force or now - self._last_bg >= TASKBAR_BG_RECHECK or self._last_bg == 0.0:
            self._last_bg = now
            sampled = self._sample_background(taskbar_screen)
            if sampled is not None and sampled != self._bg_color:
                self._bg_color = sampled
                self._update_text_color(sampled)
                self._apply_layered_key(hwnd)
                bg_changed = True

        if target is None:
            plan = plan_taskbar_layout(
                self._item_texts, self._measure_width, 0, icon_size,
                self._pad_left, self._pad_right, self._gap)
            self._hide_window("hidden_space", "no_free_space", 0, plan["required_width"],
                              dropped=plan["dropped"])
            return
        range_start, range_end = target
        available = max(0, range_end - range_start)
        plan = plan_taskbar_layout(
            self._item_texts, self._measure_width, available, icon_size,
            self._pad_left, self._pad_right, self._gap)
        if not plan["fits"]:
            self._hide_window("hidden_space", plan["reason"] or "space",
                              available, plan["required_width"], dropped=plan["dropped"])
            return

        width = int(plan["width"])
        height = taskbar_h
        x = max(range_start, range_end - width)
        new_rect = (x, 0, x + width, height)
        visible_items = [item["key"] for item in plan["visible"]]
        dropped_items = plan["dropped"]
        with self._lock:
            self._layout_info = self._empty_layout_info(
                plan["state"], reason=plan["reason"], available=available,
                required=plan["required_width"], visible=visible_items,
                dropped=dropped_items)
        text = TASKBAR_TEXT_SEPARATOR.join(item["text"] for item in plan["visible"])
        text_changed = text != self._text
        self._text = text
        icon_changed = self._ensure_icon_entry(icon_state, icon_size)

        if new_rect != self._rect or not self._visible:
            self._rect = new_rect
            self._visible = True
            inp = self._hwnd_input
            if inp and _user32.IsWindow(inp):
                # 输入盾先置顶，再让视觉窗口置顶，形成「视觉在上、输入盾在下」的顺序
                _user32.SetWindowPos(
                    inp, HWND_TOP, x, 0, width, height,
                    SWP_NOACTIVATE | SWP_SHOWWINDOW)
                _user32.InvalidateRect(inp, None, True)
                _user32.UpdateWindow(inp)
            _user32.SetWindowPos(
                hwnd, HWND_TOP, x, 0, width, height,
                SWP_NOACTIVATE | SWP_SHOWWINDOW)
            _user32.InvalidateRect(hwnd, None, True)
            _user32.UpdateWindow(hwnd)
        elif force or bg_changed or text_changed or icon_changed:
            _user32.InvalidateRect(hwnd, None, True)
            _user32.UpdateWindow(hwnd)
            if bg_changed and self._hwnd_input and _user32.IsWindow(self._hwnd_input):
                _user32.InvalidateRect(self._hwnd_input, None, True)
                _user32.UpdateWindow(self._hwnd_input)

    def _ensure_icon_entry(self, state: Dict[str, Any], icon_size: int) -> bool:
        """确保当前图标 DIB 已生成；返回图标是否发生变化。"""
        key = (str(state.get("letter", "C")), int(state.get("level", 0)),
               max(8, min(96, int(icon_size))))
        if key == self._painted_icon_key and self._icon_cache.get(key) is not None:
            return False
        self._painted_icon_key = key
        self._get_icon_dib(*key)
        return True

    # ------------------------------------------------------------------ 主线程驱动
    def tick(self) -> None:
        """由主线程消息泵定期调用：检查新遥测/配置并更新停靠与绘制。"""
        now = time.monotonic()
        if self._click_through_hwnds and now >= self._click_through_until:
            self._restore_click_through()
        if not self._running or not self._hwnd:
            return
        with self._lock:
            version = self._stats_version
            stats = dict(self._stats)
        force = bool(self._force_layout)
        if version != self._drawn_version or force:
            self._options = self._current_options()
            self._item_texts = build_item_texts(stats, self._options)
            self._drawn_version = version
            self._force_layout = False
            self._update_layout(now, force=True)
            self._last_dock = now
            return
        if now - self._last_dock >= TASKBAR_LAYOUT_RECHECK:
            self._last_dock = now
            self._update_layout(now, force=False)
