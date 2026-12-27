"""整机 RGB 动态灯效共享时钟与逐灯渲染。

所有支持主机渲染的 RGB 适配器都使用同一个单调时钟起点与同一套
周期/相位公式，因此「整机同步」时各设备（内存、主板、显卡、鼠标）
的呼吸/彩虹/波浪/音乐律动保持同相位，不再各自按内置时钟闪烁。
"""
from __future__ import annotations

import colorsys
import ctypes
import math
import sys
import time
from typing import Iterable, List, Tuple

from . import constants as C

ANIMATION_EPOCH = time.monotonic()


def begin_high_resolution_timer() -> bool:
    """提高 Windows 定时器精度，保证逐帧刷新间隔稳定。"""
    if sys.platform != "win32":
        return False
    try:
        return ctypes.windll.winmm.timeBeginPeriod(1) == 0
    except Exception:  # noqa: BLE001
        return False


def end_high_resolution_timer(raised: bool) -> None:
    if not raised or sys.platform != "win32":
        return
    try:
        ctypes.windll.winmm.timeEndPeriod(1)
    except Exception:  # noqa: BLE001
        pass


def animation_elapsed() -> float:
    """返回自本进程动画纪元起经过的秒数（所有设备共用）。"""
    return time.monotonic() - ANIMATION_EPOCH


def software_animated_modes() -> Tuple[C.RGBMode, ...]:
    return (C.RGBMode.BREATHING, C.RGBMode.RAINBOW, C.RGBMode.WAVE,
            C.RGBMode.MUSIC, C.RGBMode.CUSTOM)


def is_software_animated(mode) -> bool:
    try:
        m = C.RGBMode(getattr(mode, "value", mode))
    except Exception:  # noqa: BLE001
        return False
    return m in software_animated_modes()


def scale_color(rgb: Iterable[int], factor: float) -> Tuple[int, int, int]:
    return tuple(max(0, min(255, int(round(c * factor)))) for c in rgb)


def _wave_palette(wave_colors, fallback: Tuple[int, int, int]) -> List[Tuple[int, int, int]]:
    """解析波浪模式颜色顺序；无效/为空时退回单色 [fallback]。"""
    palette: List[Tuple[int, int, int]] = []
    if isinstance(wave_colors, str):
        items: Iterable = [p for p in wave_colors.replace(";", ",").replace(" ", ",").split(",") if p]
    elif isinstance(wave_colors, (list, tuple)):
        items = wave_colors
    else:
        items = []
    for item in items:
        try:
            if isinstance(item, str):
                text = item.strip().lstrip("#")
                if len(text) != 6:
                    continue
                color = tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
            elif isinstance(item, (list, tuple)) and len(item) >= 3:
                color = tuple(max(0, min(255, int(c))) for c in item[:3])
            else:
                continue
            palette.append(color)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
    palette = palette[:C.RGB_WAVE_COLORS_MAX]
    return palette or [tuple(int(c) for c in fallback)]


def _parse_rgb_items(items, limit: int) -> List[Tuple[int, int, int]]:
    palette: List[Tuple[int, int, int]] = []
    for item in list(items)[:limit]:
        try:
            if isinstance(item, str):
                text = item.strip().lstrip("#")
                if len(text) != 6:
                    continue
                color = tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
            elif isinstance(item, (list, tuple)) and len(item) >= 3:
                color = tuple(max(0, min(255, int(c))) for c in item[:3])
            else:
                continue
            palette.append(color)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
    return palette


def render_colors(mode, rgb: Iterable[int], brightness: int, led_count: int,
                  elapsed: float, speed: int = 5,
                  direction: str = "forward",
                  wave_colors=None, led_colors=None) -> List[Tuple[int, int, int]]:
    """按共享时钟渲染一帧逐灯颜色（RGB 顺序）。"""
    m = C.RGBMode(getattr(mode, "value", mode))
    base = tuple(int(c) for c in rgb)
    count = max(1, int(led_count))
    bright = max(0, min(100, int(brightness))) / 100.0
    spd = max(1, min(10, int(speed)))
    reverse = str(direction).lower() == "reverse"

    if m == C.RGBMode.BREATHING:
        period = max(0.8, 5.0 - 0.4 * (spd - 1))
        phase = 0.5 + 0.5 * math.sin(2 * math.pi * elapsed / period)
        color = scale_color(base, phase * bright)
        return [color] * count

    if m == C.RGBMode.RAINBOW:
        period = max(1.4, 6.0 - 0.45 * (spd - 1))
        sign = -1.0 if reverse else 1.0
        base_hue = (elapsed / period) * 360.0 * sign
        colors = []
        for i in range(count):
            hue = (base_hue + sign * (i * 360.0 / count)) % 360.0
            r, g, b = colorsys.hsv_to_rgb(hue / 360.0, 1.0, 1.0)
            colors.append((int(round(r * 255 * bright)),
                           int(round(g * 255 * bright)),
                           int(round(b * 255 * bright))))
        return colors

    if m == C.RGBMode.WAVE:
        period = max(1.0, 4.0 - 0.25 * (spd - 1))
        sign = -1.0 if reverse else 1.0
        phase = sign * (elapsed / period) * 2 * math.pi
        palette = _wave_palette(wave_colors, base)
        colors = []
        if len(palette) <= 1:
            one = palette[0]
            for i in range(count):
                wave = 0.5 + 0.5 * math.sin(phase - i * (2 * math.pi / count))
                colors.append(scale_color(one, (0.15 + 0.85 * wave) * bright))
            return colors
        # 多色波浪：按用户排列顺序在灯带上循环渐变，并沿方向随时间流动
        k = len(palette)
        flow = (elapsed / period) * sign
        for i in range(count):
            u = i / count
            t = (u + flow) % 1.0
            pos = t * k
            idx = int(math.floor(pos)) % k
            frac = pos - math.floor(pos)
            frac = frac * frac * (3.0 - 2.0 * frac)
            c0 = palette[idx]
            c1 = palette[(idx + 1) % k]
            mixed = tuple(c0[j] + (c1[j] - c0[j]) * frac for j in range(3))
            wave = 0.5 + 0.5 * math.sin(phase - i * (2 * math.pi / count))
            factor = (0.15 + 0.85 * wave) * bright
            colors.append(tuple(max(0, min(255, int(round(c * factor)))) for c in mixed))
        return colors

    if m == C.RGBMode.CUSTOM:
        # 逐灯自定义：每颗灯珠使用对应颜色（不足循环、亮度统一缩放），可选反向排列
        palette = _parse_rgb_items(list(led_colors) if isinstance(led_colors, (list, tuple)) else [],
                                   C.RGB_LED_COLORS_MAX) or [base]
        if reverse:
            palette = list(reversed(palette))
        colors = []
        for i in range(count):
            colors.append(scale_color(palette[i % len(palette)], bright))
        return colors

    if m == C.RGBMode.MUSIC:
        # 跟随实时采集的音频节拍：最暗~最亮之间随所选频段能量/鼓点脉冲变化
        from . import audio_capture
        snap = audio_capture.get_reactor().snapshot()
        settings = snap.get("settings") or C.RGB_MUSIC_DEFAULTS
        min_b = max(0, min(100, int(settings.get("min_brightness", 0))))
        max_b = max(0, min(100, int(settings.get("max_brightness", 100))))
        if min_b > max_b:
            min_b, max_b = max_b, min_b
        level = max(0.0, min(1.0, float(snap.get("level", 0.0))))
        val = (min_b + (max_b - min_b) * level) / 100.0
        color_mode = str(settings.get("color_mode", "single") or "single").lower()
        if color_mode == "rainbow":
            period = max(1.4, 6.0 - 0.45 * (spd - 1))
            sign = -1.0 if reverse else 1.0
            base_hue = (elapsed / period) * 360.0 * sign
            colors = []
            for i in range(count):
                hue = (base_hue + sign * (i * 360.0 / count)) % 360.0
                r, g, b = colorsys.hsv_to_rgb(hue / 360.0, 1.0, 1.0)
                colors.append((int(round(r * 255 * val)),
                               int(round(g * 255 * val)),
                               int(round(b * 255 * val))))
            return colors
        color = scale_color(base, val)
        return [color] * count

    color = scale_color(base, bright)
    return [color] * count
