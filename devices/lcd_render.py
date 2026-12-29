"""水冷显示屏帧渲染引擎（纯标准库核心 + 可选 Pillow / ffmpeg 增强）。

- 内置内容：off / clock / system_info / system_monitor / text / rainbow / gauge
- 媒体内容：image / gif / video（优先 Pillow 解码图片与 GIF，视频由 ffmpeg 解码为原始帧流）
- 输出：按屏幕协议编码后的 RGB565（可切换大小端/BGR）或 JPEG 载荷
- 线序旋转：按设备 Profile 的 rotate_base ± 用户旋转角度进行硬件预旋转
"""
from __future__ import annotations

import io
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import constants as C

# 首次依赖向导自动安装/手动填写的 Pillow 本地路径（存在时优先于系统环境）
try:
    from . import preferences as _preferences
    _saved_pillow = _preferences.dependency_path("pillow")
except Exception:  # noqa: BLE001
    _saved_pillow = ""
if _saved_pillow:
    try:
        _saved_pillow_path = Path(_saved_pillow)
        if _saved_pillow_path.is_dir() and str(_saved_pillow_path) not in sys.path:
            sys.path.insert(0, str(_saved_pillow_path))
    except Exception:  # noqa: BLE001
        pass

try:  # 可选增强依赖：本机已安装则使用，缺失时退化到纯标准库渲染
    from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFont  # type: ignore
    HAS_PIL = True
except Exception:  # noqa: BLE001
    Image = ImageChops = ImageDraw = ImageEnhance = ImageFont = None  # type: ignore
    HAS_PIL = False

try:
    import numpy as _np  # type: ignore
    HAS_NUMPY = True
except Exception:  # noqa: BLE001
    _np = None
    HAS_NUMPY = False

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
FFMPEG_CANDIDATES = (
    r"C:\Program Files\TRCCCAP\ffmpeg.exe",
    r"C:\ffmpeg\bin\ffmpeg.exe",
    r"D:\ffmpeg\bin\ffmpeg.exe",
)

_FONT_MONO = r"C:\Windows\Fonts\consolab.ttf"
_FONT_MONO_REG = r"C:\Windows\Fonts\consola.ttf"
_FONT_MONO_ITALIC = r"C:\Windows\Fonts\consolai.ttf"
_FONT_MONO_ITALIC_B = r"C:\Windows\Fonts\consolaz.ttf"
_FONT_CJK = r"C:\Windows\Fonts\msyhbd.ttc"
_FONT_CJK_REG = r"C:\Windows\Fonts\msyh.ttc"
_FONT_DIR = Path(r"C:\Windows\Fonts")
# 文本字体：family -> (常规, 粗体, 斜体, 粗斜体) 字体文件名
_FONT_FAMILY_FILES: Dict[str, Tuple[str, str, str, str]] = {
    "consolas": ("consola.ttf", "consolab.ttf", "consolai.ttf", "consolaz.ttf"),
    "microsoft yahei": ("msyh.ttc", "msyhbd.ttc", "msyh.ttc", "msyhbd.ttc"),
    "dengxian": ("Deng.ttf", "Dengb.ttf", "Deng.ttf", "Dengb.ttf"),
    "simhei": ("simhei.ttf", "simhei.ttf", "simhei.ttf", "simhei.ttf"),
    "simsun": ("simsun.ttc", "simsun.ttc", "simsun.ttc", "simsun.ttc"),
    "kaiti": ("simkai.ttf", "simkai.ttf", "simkai.ttf", "simkai.ttf"),
    "segoe ui": ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf"),
    "arial": ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
    "verdana": ("verdana.ttf", "verdanab.ttf", "verdanai.ttf", "verdanaz.ttf"),
    "times new roman": ("times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf"),
}
_FONT_CJK_FAMILIES = {"microsoft yahei", "dengxian", "simhei", "simsun", "kaiti"}

_FONT_CACHE: Dict[Tuple[str, int, int, bool], Any] = {}
_FONT_META: Dict[int, Dict[str, Any]] = {}
_MISSING = object()
_SYNTH_ITALIC_SKEW = 0.20
_BG_CACHE: Dict[Tuple[int, int], Any] = {}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def parse_color(value: Any, default: Tuple[int, int, int] = (0, 229, 255)) -> Tuple[int, int, int]:
    if isinstance(value, (tuple, list)) and len(value) >= 3:
        return int(value[0]), int(value[1]), int(value[2])
    text = str(value or "").strip().lstrip("#")
    if len(text) == 6:
        try:
            return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
        except ValueError:
            pass
    return default


def hsv_to_rgb(h: float, s: float = 1.0, v: float = 1.0) -> Tuple[int, int, int]:
    h = float(h) % 360.0
    c = v * s
    x = c * (1 - abs((h / 60.0) % 2 - 1))
    m = v - c
    if h < 60:
        r, g, b = c, x, 0
    elif h < 120:
        r, g, b = x, c, 0
    elif h < 180:
        r, g, b = 0, c, x
    elif h < 240:
        r, g, b = 0, x, c
    elif h < 300:
        r, g, b = x, 0, c
    else:
        r, g, b = c, 0, x
    return int((r + m) * 255), int((g + m) * 255), int((b + m) * 255)


def is_rainbow_theme(value: Any) -> bool:
    return str(value or "").strip().lower() == "rainbow"


def is_follow_rgb_theme(value: Any) -> bool:
    return str(value or "").strip().lower() in ("follow_rgb", "follow", "rgb")


def rainbow_color(now: float, offset: float = 0.0) -> Tuple[int, int, int]:
    """彩虹主题色：按时间循环的纯色（约 6 秒一圈）。"""
    return hsv_to_rgb((float(now) * 60.0 + float(offset)) % 360.0, 1.0, 1.0)


def is_rainbow_resolved(target: Dict[str, Any], stats: Optional[Dict[str, Any]] = None) -> bool:
    """判断主题色最终是否呈现彩虹（显式 rainbow，或 follow_rgb 跟随到彩虹 RGB 灯效）。"""
    value = target.get("theme_color")
    if is_rainbow_theme(value):
        return True
    if is_follow_rgb_theme(value) and isinstance(stats, dict):
        raw = str(stats.get("rgb_color") or "").strip().lower()
        return raw == "rainbow"
    return False


def resolve_theme(target: Dict[str, Any], now: Optional[float] = None,
                  stats: Optional[Dict[str, Any]] = None) -> Tuple[int, int, int]:
    """解析主题色；支持 rainbow（彩虹循环）与 follow_rgb（跟随 RGB 灯光颜色/彩虹灯效）。"""
    value = target.get("theme_color")
    if is_follow_rgb_theme(value):
        raw = str((stats or {}).get("rgb_color") or "").strip() if isinstance(stats, dict) else ""
        if raw.lower() == "rainbow":
            return rainbow_color(time.time() if now is None else now)
        return parse_color(raw) if raw else parse_color(None)
    if is_rainbow_theme(value):
        return rainbow_color(time.time() if now is None else now)
    return parse_color(value)


# 主题色为彩虹时，这些内容采用与「彩虹」内容一致的横向滚动渐变着色
_RAINBOW_TINT_CONTENTS = ("clock", "system_info", "system_monitor", "text", "gauge")


def _base_theme(target: Dict[str, Any], now: float,
                stats: Optional[Dict[str, Any]] = None) -> Tuple[int, int, int]:
    """渲染用主题色：彩虹模式下前景先用白色绘制，最后统一叠加横向彩虹渐变。"""
    if is_rainbow_resolved(target, stats):
        return (255, 255, 255)
    return resolve_theme(target, now, stats)


def find_ffmpeg() -> Optional[str]:
    try:
        from . import preferences
        configured = preferences.dependency_path("ffmpeg")
    except Exception:  # noqa: BLE001
        configured = ""
    if configured and Path(configured).is_file():
        return configured
    env = os.environ.get("MXDEX_FFMPEG")
    if env and Path(env).is_file():
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    for cand in FFMPEG_CANDIDATES:
        if Path(cand).is_file():
            return cand
    return None


def _resolve_font(family: str = "", bold: bool = True, italic: bool = False,
                  cjk: bool = False) -> Tuple[str, int]:
    """解析字体设置到 (字体文件路径, TTC face 索引)；支持任意已安装系统字体。"""
    key = str(family or "").strip().lower()
    entry = _FONT_FAMILY_FILES.get(key)
    if entry is not None and cjk and key not in _FONT_CJK_FAMILIES:
        entry = None  # 所选字体不含中文字形时回退默认中文字体，避免渲染成方块
    if entry is not None:
        order = (1 if bold else 0) + (2 if italic else 0)
        for idx in (order, 0):
            cand = _FONT_DIR / entry[idx]
            if cand.is_file():
                return str(cand), 0
    if key and key not in _FONT_FAMILY_FILES:
        try:
            from . import lcd_fonts
            hit = lcd_fonts.resolve_font(family, bold, italic)
        except Exception:  # noqa: BLE001
            hit = None
        if hit:
            path, face_index = hit
            if Path(path).is_file():
                if not cjk or lcd_fonts.font_supports_cjk(path, face_index):
                    return path, int(face_index)
                fb = _FONT_CJK if bold else _FONT_CJK_REG
                if not Path(fb).is_file():
                    fb = _FONT_CJK_REG
                return fb, 0
    if cjk:
        path = _FONT_CJK if bold else _FONT_CJK_REG
        if not Path(path).is_file():
            path = _FONT_CJK_REG
        return path, 0
    if italic and bold:
        path = _FONT_MONO_ITALIC_B
    elif italic:
        path = _FONT_MONO_ITALIC
    elif bold:
        path = _FONT_MONO
    else:
        path = _FONT_MONO_REG
    if not Path(path).is_file():
        path = _FONT_MONO_REG
    return path, 0


def _font_file(family: str = "", bold: bool = True, italic: bool = False,
               cjk: bool = False) -> str:
    return _resolve_font(family, bold, italic, cjk)[0]


def _font(size: int, bold: bool = True, mono: bool = True, cjk: bool = False,
          family: str = "", italic: bool = False) -> Any:
    if not HAS_PIL:
        return None
    size = max(6, int(size))
    path, face_index = _resolve_font(family, bold, italic, cjk)
    if not Path(path).is_file():
        return ImageFont.load_default()
    actual_italic = False
    if italic:
        try:
            from . import lcd_fonts
            _actual_bold, actual_italic = lcd_fonts.font_style(path, face_index)
        except Exception:  # noqa: BLE001
            actual_italic = True
    synthetic_italic = bool(italic) and not bool(actual_italic)
    key = (path, face_index, size, synthetic_italic)
    font = _FONT_CACHE.get(key)
    if font is None:
        try:
            font = ImageFont.truetype(path, size, index=face_index)
        except Exception:  # noqa: BLE001
            font = ImageFont.load_default()
        _FONT_CACHE[key] = font
    if id(font) not in _FONT_META:
        _FONT_META[id(font)] = {
            "path": path, "index": int(face_index), "size": size,
            "bold": bool(bold), "italic": bool(italic),
            "synthetic_italic": bool(synthetic_italic),
        }
    return font


def _is_cjk_char(ch: str) -> bool:
    o = ord(ch)
    return (0x2E80 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF
            or 0xFE30 <= o <= 0xFE4F or 0xFF00 <= o <= 0xFFEF)


def _fallback_font_for_char(primary: Any, ch: str) -> Any:
    """主字体缺字时按字符类型选择回退字体（符号用默认等宽/中文用微软雅黑）。"""
    meta = _FONT_META.get(id(primary))
    if not meta:
        return None
    try:
        from . import lcd_fonts
    except Exception:  # noqa: BLE001
        return None
    size = int(meta.get("size", 14))
    bold = bool(meta.get("bold", True))
    italic = bool(meta.get("italic", False))
    cp = ord(ch)
    candidates = []
    if _is_cjk_char(ch):
        candidates.append(("", bold, italic, True))
    candidates.append(("", bold, italic, False))
    seen = {(str(meta.get("path")), int(meta.get("index", 0)))}
    for fam, b, i, cjk in candidates:
        try:
            path, idx = _resolve_font(fam, b, i, cjk)
        except Exception:  # noqa: BLE001
            continue
        if (path, idx) in seen:
            continue
        seen.add((path, idx))
        try:
            if lcd_fonts.font_supports_char(path, idx, cp):
                font = _font(size, b, True, cjk, fam, i)
                if font is not None:
                    return font
        except Exception:  # noqa: BLE001
            continue
    return None


def _text_segments(text: str, font: Any) -> List[Tuple[str, Any]]:
    """把文本拆分为 (片段, 字体) 列表：主字体缺字的字符使用回退字体。"""
    text = str(text or "")
    if not text or not HAS_PIL:
        return [(text, font)]
    meta = _FONT_META.get(id(font))
    if not meta:
        return [(text, font)]
    try:
        from . import lcd_fonts
    except Exception:  # noqa: BLE001
        return [(text, font)]
    supported: Dict[str, bool] = {}
    need_fallback = False
    for ch in set(text):
        if ch in " \t\r\n":
            supported[ch] = True
            continue
        try:
            ok = lcd_fonts.font_supports_char(meta["path"], int(meta["index"]), ord(ch))
        except Exception:  # noqa: BLE001
            ok = True
        supported[ch] = ok
        if not ok:
            need_fallback = True
    if not need_fallback:
        return [(text, font)]
    segs: List[Tuple[str, Any]] = []
    cur = ""
    cur_font = font
    fb_cache: Dict[str, Any] = {}
    for ch in text:
        use_font = font
        if not supported.get(ch, True):
            fb = fb_cache.get(ch, _MISSING)
            if fb is _MISSING:
                fb = _fallback_font_for_char(font, ch) or font
                fb_cache[ch] = fb
            use_font = fb
        if cur and use_font is cur_font:
            cur += ch
        else:
            if cur:
                segs.append((cur, cur_font))
            cur = ch
            cur_font = use_font
    if cur:
        segs.append((cur, cur_font))
    return segs or [(text, font)]


def _raw_text_len(draw: Any, text: str, font: Any) -> float:
    try:
        return float(draw.textlength(text, font=font))
    except Exception:  # noqa: BLE001
        bbox = draw.textbbox((0, 0), text, font=font)
        return float(bbox[2] - bbox[0])


def _text_len(draw: Any, text: str, font: Any) -> float:
    segs = _text_segments(text, font)
    if len(segs) == 1:
        return _raw_text_len(draw, segs[0][0], segs[0][1])
    return sum(_raw_text_len(draw, seg, seg_font) for seg, seg_font in segs)


def _fill_rgba(fill: Any) -> Tuple[int, int, int, int]:
    if isinstance(fill, (tuple, list)) and len(fill) >= 3:
        if len(fill) >= 4:
            return int(fill[0]), int(fill[1]), int(fill[2]), int(fill[3])
        return int(fill[0]), int(fill[1]), int(fill[2]), 255
    return 255, 255, 255, 255


def _is_synthetic_italic(font: Any) -> bool:
    meta = _FONT_META.get(id(font))
    return bool(meta and meta.get("synthetic_italic"))


def _draw_synthetic_italic(draw: Any, baseline_x: float, baseline_y: float,
                           text: str, fill: Any, font: Any) -> None:
    """为缺少斜体字形的字体合成倾斜绘制（对齐预览的浏览器斜体效果）。"""
    if not HAS_PIL or not str(text or "").strip():
        return
    target = getattr(draw, "_image", None) or getattr(draw, "im", None)
    if target is None:
        draw.text((baseline_x, baseline_y), text, fill=fill, font=font, anchor="ls")
        return
    color = _fill_rgba(fill)
    try:
        bbox = draw.textbbox((0, 0), text, font=font, anchor="ls")
    except Exception:  # noqa: BLE001
        draw.text((baseline_x, baseline_y), text, fill=fill, font=font, anchor="ls")
        return
    left, top, right, bottom = bbox
    width = max(1.0, float(right - left))
    height = max(1.0, float(bottom - top))
    k = _SYNTH_ITALIC_SKEW
    pad_x = int(math.ceil(k * height)) + 4
    pad_y = 4
    w_in = max(1, int(math.ceil(width)) + 2 * pad_x)
    h_in = max(1, int(math.ceil(height)) + 2 * pad_y)
    temp = Image.new("RGBA", (w_in, h_in), (0, 0, 0, 0))
    try:
        ImageDraw.Draw(temp).text((pad_x - float(left), pad_y - float(top)),
                                  text, font=font, fill=color, anchor="ls")
    except Exception:  # noqa: BLE001
        return
    base_y_in = float(pad_y - top)
    w_out = w_in + int(math.ceil(k * height)) + 2
    try:
        sheared = temp.transform(
            (w_out, h_in), Image.AFFINE,
            (1.0, k, -k * base_y_in, 0.0, 1.0, 0.0),
            resample=Image.BICUBIC)
    except Exception:  # noqa: BLE001
        return
    dest_x = int(round(float(baseline_x) - (pad_x - float(left))))
    dest_y = int(round(float(baseline_y) - base_y_in))
    crop_x = max(0, -dest_x)
    crop_y = max(0, -dest_y)
    if crop_x or crop_y:
        sheared = sheared.crop((crop_x, crop_y, sheared.width, sheared.height))
        dest_x += crop_x
        dest_y += crop_y
    if dest_x >= target.width or dest_y >= target.height:
        return
    if sheared.width + dest_x > target.width:
        sheared = sheared.crop((0, 0, max(1, target.width - dest_x), sheared.height))
    if sheared.height + dest_y > target.height:
        sheared = sheared.crop((0, 0, sheared.width, max(1, target.height - dest_y)))
    if target.mode == "RGBA":
        try:
            target.alpha_composite(sheared, (dest_x, dest_y))
        except Exception:  # noqa: BLE001
            target.paste(sheared, (dest_x, dest_y), sheared.getchannel("A"))
    else:
        target.paste(sheared.convert("RGB"), (dest_x, dest_y), sheared.getchannel("A"))


def _draw_text(draw: Any, xy: Tuple[float, float], text: str, fill: Any = None,
               font: Any = None, anchor: Optional[str] = None, **kwargs: Any) -> None:
    """兼容 ImageDraw.text 的绘制入口：缺字逐段回退字体，斜体缺字形时合成倾斜。"""
    if font is None or anchor is None:
        draw.text(xy, text, fill=fill, font=font, anchor=anchor, **kwargs)
        return
    segs = _text_segments(text, font)
    if len(segs) <= 1 and not _is_synthetic_italic(font):
        draw.text(xy, text, fill=fill, font=font, anchor=anchor, **kwargs)
        return
    x, y = float(xy[0]), float(xy[1])
    widths = [_raw_text_len(draw, seg, seg_font) for seg, seg_font in segs]
    total = sum(widths)
    h_a = anchor[0] if anchor else "l"
    v_a = anchor[1] if len(anchor) > 1 else "s"
    if h_a == "m":
        start_x = x - total / 2.0
    elif h_a == "r":
        start_x = x - total
    else:
        start_x = x
    baseline_off = 0.0
    if v_a != "s":
        try:
            _left, top, _right, bottom = draw.textbbox((0, 0), str(text), font=font, anchor="ls")
            if v_a == "m":
                baseline_off = -(float(top) + float(bottom)) / 2.0
            elif v_a == "t":
                baseline_off = -float(top)
            elif v_a == "b":
                baseline_off = -float(bottom)
        except Exception:  # noqa: BLE001
            baseline_off = 0.0
    base_y = y + baseline_off
    cx = start_x
    for (seg, seg_font), width in zip(segs, widths):
        if _is_synthetic_italic(seg_font):
            _draw_synthetic_italic(draw, cx, base_y, seg, fill, seg_font)
        else:
            draw.text((cx, base_y), seg, fill=fill, font=seg_font, anchor="ls", **kwargs)
        cx += width


def _fit_font(draw: Any, text: str, max_w: float, start: int, *, bold: bool = True,
              mono: bool = True, cjk: bool = False, family: str = "", italic: bool = False,
              min_size: int = 8) -> Any:
    return _fit_font_sized(draw, text, max_w, start, bold=bold, mono=mono,
                           cjk=cjk, family=family, italic=italic, min_size=min_size)[0]


def _fit_font_sized(draw: Any, text: str, max_w: float, start: int, *, bold: bool = True,
                    mono: bool = True, cjk: bool = False, family: str = "",
                    italic: bool = False, min_size: int = 8) -> Tuple[Any, int]:
    size = max(min_size, int(start))
    while size > min_size:
        font = _font(size, bold, mono, cjk, family, italic)
        if _text_len(draw, text, font) <= max_w:
            return font, size
        size -= 2
    return _font(min_size, bold, mono, cjk, family, italic), min_size


def _text_anchor(target: Dict[str, Any], w: float) -> Tuple[float, str]:
    align = str(target.get("text_align") or "center")
    if align == "left":
        return max(6.0, w * 0.08), "lm"
    if align == "right":
        return w - max(6.0, w * 0.08), "rm"
    return w / 2, "mm"


def _font_scale(target: Dict[str, Any]) -> float:
    try:
        v = float(target.get("font_scale", C.LCD_FONT_SCALE_DEFAULT) or 100)
    except (TypeError, ValueError):
        v = 100.0
    return max(C.LCD_FONT_SCALE_MIN, min(C.LCD_FONT_SCALE_MAX, v)) / 100.0


def _font_settings(target: Dict[str, Any]) -> Tuple[str, bool, bool]:
    """文字字体设置：(字体族, 是否允许加粗, 是否斜体)。"""
    return (str(target.get("font_family") or ""),
            bool(target.get("font_bold", True)),
            bool(target.get("font_italic", False)))


def _line_style(target: Dict[str, Any], key: str,
                base_bold: bool = True) -> Tuple[str, bool, bool, float]:
    """单行字体设置：(字体族, 是否加粗, 是否斜体, 字号倍率)；未覆盖项沿用全局设置。"""
    gfam, gbold, gitalic = _font_settings(target)
    items = target.get("font_items")
    entry = items.get(key) if isinstance(items, dict) else None
    if not isinstance(entry, dict):
        entry = {}
    fam = str(entry.get("font_family") or "").strip()
    family = fam or gfam
    if "font_bold" in entry:
        bold = bool(entry.get("font_bold"))
    else:
        bold = bool(base_bold) and gbold
    italic = bool(entry.get("font_italic")) if "font_italic" in entry else gitalic
    try:
        size = float(entry.get("font_size", 100))
    except (TypeError, ValueError):
        size = 100.0
    pct = max(C.LCD_FONT_LINE_SIZE_MIN, min(C.LCD_FONT_LINE_SIZE_MAX, size)) / 100.0
    return family, bold, italic, pct


def _has_cjk(text: str) -> bool:
    """是否包含中日韩文字（° 等符号不算，避免误触发中文字体回退）。"""
    for ch in str(text or ""):
        o = ord(ch)
        if (0x2E80 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF
                or 0xFE30 <= o <= 0xFE4F or 0xFF00 <= o <= 0xFFEF):
            return True
    return False


def _background(w: int, h: int) -> Any:
    if not HAS_PIL:
        return None
    key = (w, h)
    img = _BG_CACHE.get(key)
    if img is None:
        img = Image.new("RGB", (w, h), (7, 10, 18))
        draw = ImageDraw.Draw(img)
        for y in range(h):
            k = 1.0 - (y / max(1, h - 1))
            shade = (
                int(7 + 5 * k),
                int(10 + 7 * k),
                int(18 + 12 * k),
            )
            draw.line([(0, y), (w, y)], fill=shade)
        if len(_BG_CACHE) > 16:
            _BG_CACHE.clear()
        _BG_CACHE[key] = img
    return img.copy()


def _dim_color(rgb: Tuple[int, int, int], factor: float) -> Tuple[int, int, int]:
    return (max(0, min(255, int(rgb[0] * factor))),
            max(0, min(255, int(rgb[1] * factor))),
            max(0, min(255, int(rgb[2] * factor))))


def _parse_stats(stats: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    stats = dict(stats or {})

    def num(key: str, default: Optional[float] = None) -> Optional[float]:
        v = stats.get(key)
        if v is None:
            return default
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    cpu_temp = num("cpu_temp")
    gpu_temp = num("gpu_temp")
    cpu_use = num("cpu_usage", num("cpu_percent", 0.0)) or 0.0
    gpu_use = num("gpu_usage", num("gpu_percent", 0.0)) or 0.0
    mem_pct = num("mem_percent", 0.0) or 0.0
    mem_used = num("mem_used_gb", 0.0) or 0.0
    mem_total = num("mem_total_gb", 0.0) or 0.0
    fan = num("fan_rpm")
    fan_rpms: Dict[str, float] = {}
    raw_fan_map = stats.get("fan_rpms")
    if isinstance(raw_fan_map, dict):
        for key, val in raw_fan_map.items():
            try:
                fan_rpms[str(key)] = float(val)
            except (TypeError, ValueError):
                continue
    gpu_devices: List[Dict[str, Any]] = []
    raw_gpus = stats.get("gpu_devices")
    if isinstance(raw_gpus, list):
        for idx, item in enumerate(raw_gpus):
            if not isinstance(item, dict):
                continue
            def gnum(key: str) -> Optional[float]:
                val = item.get(key)
                if val is None:
                    return None
                try:
                    return float(val)
                except (TypeError, ValueError):
                    return None
            dev_idx = item.get("index", idx)
            try:
                dev_idx = int(dev_idx)
            except (TypeError, ValueError):
                dev_idx = idx
            gpu_devices.append({
                "id": str(item.get("id") or f"gpu:{dev_idx}"),
                "index": dev_idx,
                "name": str(item.get("name") or f"GPU {dev_idx + 1}"),
                "temp": gnum("temp"),
                "usage": gnum("usage"),
                "mem_used": gnum("mem_used"),
                "mem_total": gnum("mem_total"),
                "mem_percent": gnum("mem_percent"),
                "fan": gnum("fan"),
                "clock": gnum("clock"),
                "mem_clock": gnum("mem_clock"),
            })
    if not gpu_devices:
        gpu_devices.append({
            "id": "gpu:0", "index": 0, "name": "GPU 1",
            "temp": gpu_temp, "usage": gpu_use,
            "mem_used": num("gpu_mem_used"), "mem_total": num("gpu_mem_total"),
            "mem_percent": None, "fan": num("gpu_fan"),
            "clock": num("gpu_clock"), "mem_clock": num("gpu_mem_clock"),
        })
    mem_modules: List[Dict[str, Any]] = []
    raw_mods = stats.get("mem_modules")
    if isinstance(raw_mods, list):
        for idx, item in enumerate(raw_mods):
            if not isinstance(item, dict):
                continue
            mtemp = item.get("temp")
            try:
                mtemp = float(mtemp) if mtemp is not None else None
            except (TypeError, ValueError):
                mtemp = None
            midx = item.get("index", idx + 1)
            try:
                midx = int(midx)
            except (TypeError, ValueError):
                midx = idx + 1
            mem_modules.append({
                "id": str(item.get("id") or f"mem:{idx}"),
                "index": midx,
                "address": str(item.get("address") or ""),
                "temp": mtemp,
            })
    mem_temp = num("mem_temp")
    if mem_temp is None and mem_modules:
        temps = [m["temp"] for m in mem_modules if m.get("temp") is not None]
        if temps:
            mem_temp = round(sum(temps) / len(temps), 1)
    return {
        "cpu_temp": cpu_temp, "gpu_temp": gpu_temp,
        "cpu_usage": max(0.0, min(100.0, cpu_use)),
        "gpu_usage": max(0.0, min(100.0, gpu_use)),
        "mem_percent": max(0.0, min(100.0, mem_pct)),
        "mem_used_gb": mem_used, "mem_total_gb": mem_total,
        "fan_rpm": fan,
        "fan_rpms": fan_rpms,
        "gpu_devices": gpu_devices,
        "gpu_mem_used": num("gpu_mem_used") or 0.0,
        "gpu_mem_total": num("gpu_mem_total") or 0.0,
        "mem_temp": mem_temp,
        "mem_modules": mem_modules,
    }


def _fmt_temp(v: Optional[float], unit: str = "°C") -> str:
    if v is None:
        return "--" + unit
    return f"{v:.0f}{unit}"


def _fan_rpm_for(s: Dict[str, Any], fan_device: str = "") -> Optional[float]:
    if fan_device:
        rpm = (s.get("fan_rpms") or {}).get(str(fan_device))
        return float(rpm) if rpm is not None else None
    return s.get("fan_rpm")


def _gpu_for(s: Dict[str, Any], device_id: str = "") -> Optional[Dict[str, Any]]:
    devs = s.get("gpu_devices") or []
    token = str(device_id or "").strip().lower()
    if token and token not in ("avg", "all", "auto"):
        numtoken = token
        if token.startswith("gpu:"):
            numtoken = token[4:]
        elif token.startswith("gpu"):
            numtoken = token[3:]
        for i, dev in enumerate(devs):
            if str(dev.get("id", "")).lower() == token:
                return dev
            if str(dev.get("index")) == numtoken or str(i) == numtoken:
                return dev
    return devs[0] if devs else None


def _gpu_tag(dev: Optional[Dict[str, Any]]) -> str:
    try:
        idx = int(dev.get("index", 0)) if dev else 0
    except (TypeError, ValueError):
        idx = 0
    return f"GPU {idx + 1}" if idx > 0 else "GPU"


def _mem_module_for(s: Dict[str, Any], device_id: str = "") -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
    token = str(device_id or "").strip().lower()
    mods = s.get("mem_modules") or []
    if token and token not in ("avg", "all", "auto"):
        for i, mod in enumerate(mods):
            if (str(mod.get("id", "")).lower() == token
                    or str(mod.get("index")) == token or str(i) == token):
                return mod, i
    return None, None


def _monitor_metric_for(source: str, s: Dict[str, Any], manual: float = 50.0,
                        fan_device: str = "", device_id: str = "") -> Dict[str, Any]:
    """统一监控指标描述：label/value/sub/pct/text/group（用于系统信息、系统监控与仪表）。

    device_id 可为 GPU 选择（gpu:N）、内存颗粒选择（mem:N）或风扇控制器设备 ID。
    """
    source = str(source or "").strip().lower()
    fan_device = str(device_id or fan_device or "").strip()
    if source == "cpu":
        usage = s["cpu_usage"]
        temp = _fmt_temp(s["cpu_temp"])
        return {"label": "CPU", "value": f"{usage:.0f}%", "sub": temp, "pct": usage,
                "text": f"CPU {temp}  {usage:.0f}%", "group": "cpu"}
    if source == "gpu":
        dev = _gpu_for(s, device_id)
        usage = dev.get("usage") if dev and dev.get("usage") is not None else s["gpu_usage"]
        temp_raw = dev.get("temp") if dev and dev.get("temp") is not None else s["gpu_temp"]
        tag = _gpu_tag(dev)
        temp = _fmt_temp(temp_raw)
        return {"label": tag, "value": f"{usage:.0f}%", "sub": temp, "pct": usage,
                "text": f"{tag} {temp}  {usage:.0f}%", "group": "gpu"}
    if source == "ram":
        pct = s["mem_percent"]
        used_txt = (f"{s['mem_used_gb']:.1f}/{s['mem_total_gb']:.1f}G"
                    if s["mem_total_gb"] else "")
        mod, idx = _mem_module_for(s, device_id)
        label = "RAM"
        temp_raw = s.get("mem_temp")
        if mod is not None:
            temp_raw = mod.get("temp")
            try:
                mi = int(mod.get("index", (idx or 0) + 1))
            except (TypeError, ValueError):
                mi = (idx or 0) + 1
            label = f"RAM {mi}"
        if temp_raw is not None:
            temp_txt = _fmt_temp(temp_raw)
            sub = (f"{used_txt} · {temp_txt}" if used_txt else temp_txt)
            text = (f"{label} {pct:.0f}%"
                    + (f"  {used_txt}" if used_txt else "")
                    + f"  {temp_txt}")
            return {"label": label, "value": f"{pct:.0f}%", "sub": sub, "pct": pct,
                    "text": text, "group": "ram"}
        text = f"RAM {pct:.0f}%" + (f"  {used_txt}" if used_txt else "")
        return {"label": "RAM", "value": f"{pct:.0f}%", "sub": used_txt, "pct": pct,
                "text": text, "group": "ram"}
    if source == "fan":
        rpm = _fan_rpm_for(s, fan_device)
        shown = f"{int(rpm)}" if rpm is not None else "--"
        pct_val = 0.0 if rpm is None else max(
            0.0, min(100.0, float(rpm) * 100.0 / max(1.0, float(C.FAN_RPM_MAX))))
        value = f"{shown} RPM"
        return {"label": "FAN", "value": value, "sub": "", "pct": pct_val,
                "text": f"FAN {shown} RPM", "group": "fan"}
    if source == "cpu_temp":
        v = s["cpu_temp"]
        shown = _fmt_temp(v)
        return {"label": "CPU TEMP", "value": shown, "sub": "",
                "pct": max(0.0, min(100.0, float(v or 0.0))),
                "text": f"CPU TEMP {shown}", "group": "cpu"}
    if source == "gpu_temp":
        dev = _gpu_for(s, device_id)
        v = dev.get("temp") if dev and dev.get("temp") is not None else s["gpu_temp"]
        tag = _gpu_tag(dev)
        label = f"{tag} TEMP" if tag != "GPU" else "GPU TEMP"
        shown = _fmt_temp(v)
        return {"label": label, "value": shown, "sub": "",
                "pct": max(0.0, min(100.0, float(v or 0.0))),
                "text": f"{label} {shown}", "group": "gpu"}
    if source == "cpu_usage":
        v = s["cpu_usage"]
        val = f"{v:.0f}%"
        return {"label": "CPU LOAD", "value": val, "sub": "", "pct": v,
                "text": f"CPU LOAD {val}", "group": "cpu"}
    if source == "gpu_usage":
        dev = _gpu_for(s, device_id)
        v = dev.get("usage") if dev and dev.get("usage") is not None else s["gpu_usage"]
        tag = _gpu_tag(dev)
        label = f"{tag} LOAD" if tag != "GPU" else "GPU LOAD"
        val = f"{v:.0f}%"
        return {"label": label, "value": val, "sub": "", "pct": v,
                "text": f"{label} {val}", "group": "gpu"}
    if source == "ram_usage":
        v = s["mem_percent"]
        sub = (f"{s['mem_used_gb']:.1f}/{s['mem_total_gb']:.1f}G"
               if s["mem_total_gb"] else "")
        val = f"{v:.0f}%"
        return {"label": "RAM USED", "value": val, "sub": sub, "pct": v,
                "text": f"RAM USED {val}", "group": "ram"}
    if source in ("ram_temp", "mem_temp"):
        mod, idx = _mem_module_for(s, device_id)
        if mod is not None:
            v = mod.get("temp")
            label = f"RAM {int(mod.get('index', (idx or 0) + 1))} TEMP"
            shown = _fmt_temp(v)
            return {"label": label, "value": shown, "sub": "",
                    "pct": max(0.0, min(100.0, float(v or 0.0))),
                    "text": f"{label} {shown}", "group": "ram"}
        v = s.get("mem_temp")
        shown = _fmt_temp(v)
        return {"label": "RAM TEMP", "value": shown, "sub": "",
                "pct": max(0.0, min(100.0, float(v or 0.0))),
                "text": f"RAM TEMP {shown}", "group": "ram"}
    if source == "fan_rpm":
        rpm = _fan_rpm_for(s, fan_device)
        v = float(rpm) if rpm is not None else 0.0
        val = f"{v:.0f} RPM"
        return {"label": "FAN RPM", "value": val, "sub": "",
                "pct": max(0.0, min(100.0, v * 100.0 / max(1.0, float(C.FAN_RPM_MAX)))),
                "text": f"FAN RPM {val}", "group": "fan"}
    v = max(0.0, min(100.0, float(manual or 0.0)))
    val = f"{v:.0f}%"
    return {"label": "LOAD", "value": val, "sub": "", "pct": v,
            "text": f"LOAD {val}", "group": "cpu"}


def _monitor_source_for(sources: Any, item: str) -> str:
    src = item
    if isinstance(sources, dict):
        raw = str(sources.get(item) or "").strip().lower()
        if raw in C.LCD_MONITOR_SOURCE_KEYS:
            src = raw
    return src


def _gauge_metric_for(source: str, manual: float, s: Dict[str, Any],
                      fan_device: str = "", device_id: str = "") -> Tuple[float, float, str, str]:
    source = str(source or "manual").strip().lower()
    effective = str(device_id or fan_device or "").strip()
    if source == "cpu_temp":
        v = s["cpu_temp"] if s["cpu_temp"] is not None else 0.0
        return v, 100.0, "CPU TEMP", _fmt_temp(s["cpu_temp"])
    if source == "gpu_temp":
        dev = _gpu_for(s, effective)
        raw = dev.get("temp") if dev and dev.get("temp") is not None else s["gpu_temp"]
        v = float(raw) if raw is not None else 0.0
        tag = _gpu_tag(dev)
        label = f"{tag} TEMP" if tag != "GPU" else "GPU TEMP"
        return v, 100.0, label, _fmt_temp(raw)
    if source == "cpu_usage":
        v = s["cpu_usage"]
        return v, 100.0, "CPU LOAD", f"{v:.0f}%"
    if source == "gpu_usage":
        dev = _gpu_for(s, effective)
        raw = dev.get("usage") if dev and dev.get("usage") is not None else s["gpu_usage"]
        v = float(raw) if raw is not None else 0.0
        tag = _gpu_tag(dev)
        label = f"{tag} LOAD" if tag != "GPU" else "GPU LOAD"
        return v, 100.0, label, f"{v:.0f}%"
    if source == "ram_usage":
        v = s["mem_percent"]
        return v, 100.0, "RAM USED", f"{v:.0f}%"
    if source in ("ram_temp", "mem_temp"):
        mod, idx = _mem_module_for(s, effective)
        if mod is not None:
            raw = mod.get("temp")
            v = float(raw) if raw is not None else 0.0
            label = f"RAM {int(mod.get('index', (idx or 0) + 1))} TEMP"
            return v, 100.0, label, _fmt_temp(raw)
        raw = s.get("mem_temp")
        v = float(raw) if raw is not None else 0.0
        return v, 100.0, "RAM TEMP", _fmt_temp(raw)
    if source == "fan_rpm":
        if effective:
            rpm = (s.get("fan_rpms") or {}).get(str(effective))
            v = float(rpm) if rpm is not None else 0.0
        else:
            v = s["fan_rpm"] if s["fan_rpm"] is not None else 0.0
        return v, float(C.FAN_RPM_MAX), "FAN RPM", f"{v:.0f} RPM"
    v = float(manual or 0)
    return v, 100.0, "LOAD", f"{v:.0f}%"


def gauge_metrics(target: Dict[str, Any], stats: Optional[Dict[str, Any]]) -> List[Tuple[float, float, str, str]]:
    """返回全部仪表的 (当前值, 满量程, 标签, 显示文本) 列表（支持 1..4 个同时显示）。"""
    s = _parse_stats(stats)
    try:
        count = int(target.get("gauge_count", 1) or 1)
    except (TypeError, ValueError):
        count = 1
    count = max(1, min(C.LCD_GAUGE_MAX_COUNT, count))
    sources = target.get("gauge_sources")
    if not isinstance(sources, (list, tuple)) or not sources:
        sources = [str(target.get("gauge_source", "manual") or "manual")] * count
    sources = [str(x) for x in sources][:count]
    while len(sources) < count:
        sources.append(sources[-1] if sources else "manual")
    values = target.get("gauge_values")
    if not isinstance(values, (list, tuple)) or not values:
        values = [target.get("gauge", 50)] * count
    values = list(values)[:count]
    while len(values) < count:
        values.append(values[-1] if values else 50)
    fan_ids = target.get("gauge_fan_ids")
    if not isinstance(fan_ids, (list, tuple)) or not fan_ids:
        fan_ids = [""] * count
    fan_ids = [str(x or "") for x in fan_ids][:count]
    while len(fan_ids) < count:
        fan_ids.append("")
    devices = target.get("gauge_devices")
    if not isinstance(devices, (list, tuple)) or not devices:
        devices = [""] * count
    devices = [str(x or "") for x in devices][:count]
    while len(devices) < count:
        devices.append("")
    return [_gauge_metric_for(src, val, s, fan_ids[i], devices[i])
            for i, (src, val) in enumerate(zip(sources, values))]


def gauge_metric(target: Dict[str, Any], stats: Optional[Dict[str, Any]]) -> Tuple[float, float, str, str]:
    """返回第一个仪表的 (当前值, 满量程, 标签, 显示文本)（兼容旧接口）。"""
    return gauge_metrics(target, stats)[0]


_WEEKDAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")


def expand_text_vars(template: str, stats: Optional[Dict[str, Any]] = None,
                     now: Optional[float] = None) -> str:
    """展开文本模板中的遥测变量占位符（如 ``{cpu_temp}``、``{fan_rpm}``）。"""
    now = time.time() if now is None else now
    s = _parse_stats(stats)
    lt = time.localtime(now)
    values = {
        "cpu_temp": _fmt_temp(s["cpu_temp"]),
        "gpu_temp": _fmt_temp(s["gpu_temp"]),
        "cpu_usage": f"{s['cpu_usage']:.0f}%",
        "gpu_usage": f"{s['gpu_usage']:.0f}%",
        "mem_percent": f"{s['mem_percent']:.0f}%",
        "mem_used": f"{s['mem_used_gb']:.1f}G" if s["mem_used_gb"] else "--",
        "mem_total": f"{s['mem_total_gb']:.1f}G" if s["mem_total_gb"] else "--",
        "fan_rpm": f"{int(s['fan_rpm'])}" if s["fan_rpm"] is not None else "--",
        "mem_temp": _fmt_temp(s.get("mem_temp")),
        "ram_temp": _fmt_temp(s.get("mem_temp")),
        "gpu_mem_used": f"{s['gpu_mem_used']:.1f}G" if s["gpu_mem_used"] else "--",
        "gpu_mem_total": f"{s['gpu_mem_total']:.1f}G" if s["gpu_mem_total"] else "--",
        "time": time.strftime("%H:%M:%S", lt),
        "date": time.strftime("%Y-%m-%d", lt),
        "weekday": _WEEKDAYS[lt.tm_wday],
    }
    return re.sub(r"\{([a-zA-Z_]+)\}",
                  lambda m: values.get(m.group(1).lower(), m.group(0)),
                  str(template or ""))


# ---------------------------------------------------------------------------
# 媒体管理（图片 / GIF / 视频）
# ---------------------------------------------------------------------------
def _cover_resize(img: Any, w: int, h: int) -> Any:
    iw, ih = img.size
    if iw == w and ih == h:
        return img
    if iw <= 0 or ih <= 0:
        return Image.new("RGB", (w, h), (0, 0, 0))
    scale = max(w / iw, h / ih)
    nw, nh = max(w, int(math.ceil(iw * scale))), max(h, int(math.ceil(ih * scale)))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS if hasattr(Image, "Resampling")
                         else Image.LANCZOS)
    left = max(0, (nw - w) // 2)
    top = max(0, (nh - h) // 2)
    return resized.crop((left, top, left + w, top + h))


def _contain_resize(img: Any, w: int, h: int) -> Any:
    iw, ih = img.size
    if iw <= 0 or ih <= 0:
        return Image.new("RGB", (w, h), (0, 0, 0))
    if iw == w and ih == h:
        return img
    scale = min(w / iw, h / ih)
    nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS if hasattr(Image, "Resampling")
                         else Image.LANCZOS)
    canvas = Image.new("RGB", (w, h), (0, 0, 0))
    canvas.paste(resized, ((w - nw) // 2, (h - nh) // 2))
    return canvas


def _resize_media(img: Any, w: int, h: int, fit: str = "cover") -> Any:
    if str(fit or "cover").lower() == "contain":
        return _contain_resize(img, w, h)
    return _cover_resize(img, w, h)


class _FFmpegVideo:
    """ffmpeg 解码原始 RGB24 帧流；循环播放。"""

    def __init__(self, path: str, w: int, h: int, fps: int, fit: str = "cover") -> None:
        self.path, self.w, self.h = path, int(w), int(h)
        self.fps = max(1, min(30, int(fps)))
        self.fit = "contain" if str(fit or "cover").lower() == "contain" else "cover"
        self.proc: Optional[subprocess.Popen] = None

    def _start(self) -> None:
        exe = find_ffmpeg()
        if not exe:
            raise RuntimeError("播放视频/GIF 需要 ffmpeg，请安装 ffmpeg 并加入 PATH")
        if self.fit == "contain":
            vf = (f"scale={self.w}:{self.h}:force_original_aspect_ratio=decrease,"
                  f"pad={self.w}:{self.h}:(ow-iw)/2:(oh-ih)/2:color=black,format=rgb24")
        else:
            vf = (f"scale={self.w}:{self.h}:force_original_aspect_ratio=increase,"
                  f"crop={self.w}:{self.h},format=rgb24")
        cmd = [
            exe, "-hide_banner", "-loglevel", "error",
            "-stream_loop", "-1", "-i", self.path,
            "-an", "-vf", vf, "-r", str(self.fps),
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ]
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )

    def _read_exact(self, size: int) -> bytes:
        assert self.proc and self.proc.stdout
        chunks = bytearray()
        while len(chunks) < size:
            block = self.proc.stdout.read(size - len(chunks))
            if not block:
                break
            chunks += block
        return bytes(chunks)

    def next_frame(self) -> Any:
        size = self.w * self.h * 3
        for _ in range(3):
            if self.proc is None or self.proc.poll() is not None:
                self.close()
                self._start()
            data = self._read_exact(size)
            if len(data) == size:
                if HAS_PIL:
                    return Image.frombytes("RGB", (self.w, self.h), data)
                return data
            self.close()
        raise RuntimeError("ffmpeg 解码失败或无可用视频帧")

    def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except Exception:  # noqa: BLE001
                pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:  # noqa: BLE001
                pass


class MediaManager:
    """按设备维度的媒体缓存与解码器（仅在工作线程内使用）。"""

    def __init__(self) -> None:
        self._key: Optional[Tuple[Any, ...]] = None
        self._kind: Optional[str] = None
        self._image: Any = None
        self._frames: List[Any] = []
        self._durations: List[int] = []
        self._total_ms: int = 0
        self._video: Optional[_FFmpegVideo] = None
        self._last_frame: Any = None
        self._error: str = ""
        self._error_key: Optional[Tuple[Any, ...]] = None

    def _reset(self) -> None:
        if self._video is not None:
            self._video.close()
            self._video = None
        self._image = None
        self._frames = []
        self._durations = []
        self._total_ms = 0

    def close(self) -> None:
        self._reset()
        self._key = None

    def _ffmpeg_still(self, path: str, w: int, h: int, fit: str = "cover") -> Any:
        exe = find_ffmpeg()
        if not exe:
            raise RuntimeError("图片解码需要 Pillow 或 ffmpeg")
        if str(fit or "cover").lower() == "contain":
            vf = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                  f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,format=rgb24")
        else:
            vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,"
                  f"crop={w}:{h},format=rgb24")
        proc = subprocess.run(
            [exe, "-hide_banner", "-loglevel", "error", "-i", path,
             "-frames:v", "1", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=10,
        )
        if proc.returncode != 0 or len(proc.stdout) < w * h * 3:
            raise RuntimeError(f"图片解码失败: {path}")
        data = proc.stdout[:w * h * 3]
        if HAS_PIL:
            return Image.frombytes("RGB", (w, h), data)
        return data

    def _load_image(self, path: str, w: int, h: int, fit: str = "cover") -> None:
        if HAS_PIL:
            with Image.open(path) as im:
                im.seek(0)
                rgb = im.convert("RGB")
                self._image = _resize_media(rgb, w, h, fit)
            return
        self._image = self._ffmpeg_still(path, w, h, fit)

    def _load_gif(self, path: str, w: int, h: int, fit: str = "cover") -> None:
        if not HAS_PIL:
            # 无 Pillow 时交给 ffmpeg 按固定帧率播放
            self._video = _FFmpegVideo(path, w, h, 10, fit)
            self._kind = "gif-video"
            return
        frames: List[Any] = []
        durations: List[int] = []
        with Image.open(path) as im:
            n = int(getattr(im, "n_frames", 1))
            step = max(1, int(math.ceil(n / 240)))
            for index in range(0, n, step):
                im.seek(index)
                rgba = im.convert("RGBA")
                bg = Image.new("RGBA", im.size, (0, 0, 0, 255))
                rgb = Image.alpha_composite(bg, rgba).convert("RGB")
                frames.append(_resize_media(rgb, w, h, fit))
                duration = int(im.info.get("duration", 100) or 100)
                durations.append(max(20, duration) * step)
        if not frames:
            raise RuntimeError(f"GIF 没有可播放帧: {path}")
        self._frames = frames
        self._durations = durations
        self._total_ms = max(20, sum(durations))

    def render(self, content: str, path: str, w: int, h: int, fps: int, now: float,
               fit: str = "cover") -> Any:
        path = str(path or "").strip()
        if not path:
            raise FileNotFoundError("尚未选择素材文件")
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"素材文件不存在: {path}")
        kind = "video" if content == "video" else ("gif" if content == "gif" else "image")
        fit = "contain" if str(fit or "cover").lower() == "contain" else "cover"
        key = (kind, str(p.resolve()), p.stat().st_mtime, w, h, int(fps), fit)
        if key != self._key:
            self._reset()
            self._key = key
            self._kind = kind
            self._last_frame = None
            if kind == "image":
                self._load_image(str(p), w, h, fit)
            elif kind == "gif":
                self._load_gif(str(p), w, h, fit)
            else:
                self._video = _FFmpegVideo(str(p), w, h, fps, fit)
        if self._video is not None:
            frame = self._video.next_frame()
            self._last_frame = frame
            return frame
        if self._kind == "gif":
            elapsed = int((now * 1000.0) % max(1, self._total_ms))
            acc = 0
            chosen = self._frames[-1]
            for frame, duration in zip(self._frames, self._durations):
                acc += duration
                if elapsed < acc:
                    chosen = frame
                    break
            self._last_frame = chosen
            return chosen
        if self._last_frame is not None:
            return self._last_frame
        return self._image


# ---------------------------------------------------------------------------
# Pillow 渲染
# ---------------------------------------------------------------------------
def _draw_border(draw: Any, w: int, h: int, color: Tuple[int, int, int]) -> None:
    margin = max(6, int(min(w, h) * 0.028))
    radius = max(6, int(min(w, h) * 0.045))
    width = max(2, int(min(w, h) * 0.010))
    draw.rounded_rectangle([margin, margin, w - margin - 1, h - margin - 1],
                           radius=radius, outline=color, width=width)


def _render_clock_pil(target: Dict[str, Any], stats: Dict[str, Any], now: float) -> Any:
    w, h = _target_dims(target)
    img = _background(w, h)
    d = ImageDraw.Draw(img)
    theme = _base_theme(target, now, stats)
    _draw_border(d, w, h, theme)
    items = target.get("clock_items")
    if not isinstance(items, (list, tuple)):
        items = C.LCD_CLOCK_DEFAULT_ITEMS
    items = [str(x).strip().lower() for x in items]
    lt = time.localtime(now)
    time_text = time.strftime("%H:%M:%S", lt)
    date_text = time.strftime("%Y-%m-%d", lt)
    weekday_text = _WEEKDAYS[lt.tm_wday]
    custom_raw = expand_text_vars(str(target.get("text") or "").strip(), stats, now).strip()
    tx, anchor = _text_anchor(target, w)
    scale = _font_scale(target)
    item_count = (sum(1 for k in ("time", "date", "weekday") if k in items)
                  + (1 if ("custom" in items and custom_raw) else 0))
    rows: List[Tuple[List[str], float, Any, Tuple[int, int, int]]] = []
    if "time" in items:
        base = int(h * (0.30 if item_count <= 2 else 0.24))
        family, bold, italic, pct = _line_style(target, "clock_time", True)
        font, size = _fit_font_sized(d, time_text, w * 0.80, max(8, int(base * scale * pct)),
                                     bold=bold, mono=True, family=family, italic=italic)
        rows.append(([time_text], size * 1.15, font, theme))
    if "date" in items:
        base = int(h * 0.105)
        family, bold, italic, pct = _line_style(target, "clock_date", False)
        font, size = _fit_font_sized(d, date_text, w * 0.58, max(8, int(base * scale * pct)),
                                     bold=bold, mono=True, family=family, italic=italic)
        rows.append(([date_text], size * 1.5, font, _dim_color(theme, 0.85)))
    if "weekday" in items:
        base = max(9, int(h * 0.05))
        family, bold, italic, pct = _line_style(target, "clock_weekday", False)
        font, size = _fit_font_sized(d, weekday_text, w * 0.60, max(8, int(base * scale * pct)),
                                     bold=bold, mono=True, family=family, italic=italic)
        rows.append(([weekday_text], size * 1.5, font, _dim_color(theme, 0.55)))
    if "custom" in items and custom_raw:
        family, bold, italic, pct = _line_style(target, "clock_custom", True)
        cjk = _has_cjk(custom_raw)
        longest = max(custom_raw.splitlines() or [custom_raw], key=len)
        base = max(10, int(h * 0.085))
        font, size = _fit_font_sized(d, longest, w * 0.84, max(8, int(base * scale * pct)),
                                     bold=bold, mono=True, cjk=cjk, family=family, italic=italic)
        lines = _wrap_text_pil(d, custom_raw, font, w * 0.84)[:4]
        rows.append((lines, size * 1.28, font, theme))
    if not rows:
        return img
    gap = h * 0.035 * scale if len(rows) > 1 else 0.0
    total_h = sum(line_h * len(lines) for lines, line_h, _, _ in rows) + gap * (len(rows) - 1)
    avail = h * 0.82
    if total_h > avail and total_h > 0:
        factor = avail / total_h
        rows = [(lines, line_h * factor, font, color) for lines, line_h, font, color in rows]
        gap *= factor
        total_h = avail
    y = (h - total_h) / 2
    for lines, line_h, font, color in rows:
        for line in lines:
            _draw_text(d, (tx, y + line_h / 2), line, fill=color, font=font, anchor=anchor)
            y += line_h
        y += gap
    return img


def _wrap_text_pil(draw: Any, text: str, font: Any, max_w: float) -> List[str]:
    lines: List[str] = []
    for raw_line in str(text or "").splitlines() or [""]:
        if not raw_line.strip():
            lines.append("")
            continue
        cur = ""
        for ch in raw_line:
            trial = cur + ch
            if cur and _text_len(draw, trial, font) > max_w:
                lines.append(cur)
                cur = ch
            else:
                cur = trial
        lines.append(cur)
    return lines[:12] or ["MXDEX"]


def _render_text_pil(target: Dict[str, Any], stats: Dict[str, Any], now: float) -> Any:
    w, h = _target_dims(target)
    img = _background(w, h)
    d = ImageDraw.Draw(img)
    theme = _base_theme(target, now, stats)
    _draw_border(d, w, h, theme)
    raw = expand_text_vars(str(target.get("text") or "MXDex"), stats, now)
    scale = _font_scale(target)
    base_px = max(10, int(h * 0.22))
    template_lines = raw.splitlines() or [raw]
    if len(template_lines) > 12:
        template_lines = template_lines[:12]
    styles: List[Tuple[str, str, bool, bool, bool, int]] = []
    for idx, tline in enumerate(template_lines, 1):
        family, bold, italic, pct = _line_style(target, f"text_line_{idx}", True)
        styles.append((tline, family, bold, italic, _has_cjk(tline),
                       max(9, int(base_px * scale * pct))))

    def build(shrink: float) -> Tuple[List[Tuple[str, Any, int]], float]:
        built: List[Tuple[str, Any, int]] = []
        total_h = 0.0
        for tline, family, bold, italic, cjk, start in styles:
            size = max(9, int(start * shrink))
            font = _font(size, bold, False, cjk, family, italic)
            wrapped = _wrap_text_pil(d, tline, font, w * 0.84)
            step = max(10, int(size * 1.28))
            for ln in wrapped:
                built.append((ln, font, step))
                total_h += step
        return built, total_h

    shrink = 1.0
    built, total = build(shrink)
    while shrink > 0.3 and (total > h * 0.78 or len(built) > 12):
        shrink -= 0.05
        built, total = build(shrink)
    built = built[:12]
    total = sum(step for _, _, step in built)
    align = str(target.get("text_align") or "center")
    if align == "left":
        tx, anchor = max(6.0, w * 0.08), "lm"
    elif align == "right":
        tx, anchor = w - max(6.0, w * 0.08), "rm"
    else:
        tx, anchor = w / 2, "mm"
    y = (h - total) / 2
    for line, font, step in built:
        _draw_text(d, (tx, y + step / 2), line, fill=theme, font=font, anchor=anchor)
        y += step
    return img


def _system_info_lines(target: Dict[str, Any], stats: Dict[str, Any], now: float,
                       theme: Tuple[int, int, int]) -> List[Tuple[str, Tuple[int, int, int], str]]:
    """按 info_items 生成系统信息显示行（支持标题/CPU/GPU/内存/风扇/自定义文本）。"""
    s = _parse_stats(stats)
    items = target.get("info_items")
    if not isinstance(items, (list, tuple)):
        items = C.LCD_INFO_DEFAULT_ITEMS
    items = [str(x).strip().lower() for x in items]
    lines: List[Tuple[str, Tuple[int, int, int], str]] = []
    title = expand_text_vars(str(target.get("info_title") or "MXDEX SYSTEM"), stats, now).strip()
    custom = expand_text_vars(str(target.get("text") or "").strip(), stats, now).strip()
    sources = target.get("info_sources")
    devices = target.get("info_devices")
    if not isinstance(devices, dict):
        devices = {}
    for item in items:
        if item == "title":
            if title:
                lines.append((title, _dim_color(theme, 0.85), "info_title"))
        elif item in C.LCD_MONITOR_ITEM_KEYS:
            src = _monitor_source_for(sources, item)
            metric = _monitor_metric_for(src, s, device_id=str(devices.get(item) or ""))
            lines.append((metric["text"], theme, f"info_{item}"))
        elif item == "custom":
            if custom:
                lines.append((custom.upper()[:22], theme, "info_custom"))
    return lines


def _render_system_info_pil(target: Dict[str, Any], stats: Dict[str, Any], now: float) -> Any:
    w, h = _target_dims(target)
    img = _background(w, h)
    d = ImageDraw.Draw(img)
    theme = _base_theme(target, now, stats)
    _draw_border(d, w, h, theme)
    lines = _system_info_lines(target, stats, now, theme)
    if not lines:
        return img
    scale = _font_scale(target)
    base = max(8, int(int(h * 0.105) * scale))
    step_base = max(1, int(int(h * 0.155) * scale))
    max_w = w * 0.86
    prepared: List[Tuple[str, Tuple[int, int, int], Any, int]] = []
    total = 0.0
    for text, color, key in lines:
        family, bold, italic, pct = _line_style(target, key, True)
        font, _fsize = _fit_font_sized(d, text, max_w, max(8, int(base * pct)),
                                       bold=bold, mono=True, cjk=_has_cjk(text),
                                       family=family, italic=italic)
        step = max(1, int(step_base * pct))
        prepared.append((text, color, font, step))
        total += step
    if len(prepared) > 1 and total > h * 0.78:
        factor = (h * 0.78) / total
        prepared = [(text, color, font, max(1, int(step * factor)))
                    for text, color, font, step in prepared]
        total = sum(step for _, _, _, step in prepared)
    y = h / 2 - total / 2
    align = str(target.get("text_align") or "center")
    if align == "left":
        tx, anchor = max(6.0, w * 0.08), "lm"
    elif align == "right":
        tx, anchor = w - max(6.0, w * 0.08), "rm"
    else:
        tx, anchor = w / 2, "mm"
    for text, color, font, step in prepared:
        _draw_text(d, (tx, y + step / 2), text, fill=color, font=font, anchor=anchor)
        y += step
    return img


def _render_system_monitor_pil(target: Dict[str, Any], stats: Dict[str, Any], now: float) -> Any:
    w, h = _target_dims(target)
    img = _background(w, h)
    d = ImageDraw.Draw(img)
    theme = _base_theme(target, now, stats)
    rainbow = is_rainbow_resolved(target, stats)
    scale = _font_scale(target)
    s = _parse_stats(stats)
    _draw_border(d, w, h, _dim_color(theme, 0.75))
    items = target.get("monitor_items")
    if not isinstance(items, (list, tuple)):
        items = C.LCD_MONITOR_DEFAULT_ITEMS
    items = [str(x).strip().lower() for x in items]
    show_title = "title" in items
    show_time = "time" in items
    show_fan = "fan" in items
    margin_x = max(10, int(w * 0.065))
    top = max(10, int(h * 0.07))
    bottom = h - max(8, int(h * 0.055))
    base_title_size = max(8, int(max(10, int(min(w, h) * 0.050)) * scale))
    header_h = 0.0
    if show_title or show_time:
        title_text = expand_text_vars(
            str(target.get("monitor_title") or "SYSTEM MONITOR"), stats, now).strip()
        head_px = 0
        font_title = None
        font_time = None
        if show_title and title_text:
            tfam, tbold, tital, tpct = _line_style(target, "mon_title", True)
            tpx = max(8, int(base_title_size * tpct))
            font_title = _font(tpx, tbold, True, cjk=_has_cjk(title_text),
                               family=tfam, italic=tital)
            head_px = max(head_px, tpx)
        if show_time:
            sfam, sbold, sital, spct = _line_style(target, "mon_time", True)
            spx = max(8, int(base_title_size * spct))
            font_time = _font(spx, sbold, True, family=sfam, italic=sital)
            head_px = max(head_px, spx)
        header_h = head_px + max(6, int(h * 0.028 * scale))
        if font_title is not None:
            _draw_text(d, (margin_x, top), title_text, fill=_dim_color(theme, 0.9),
                   font=font_title, anchor="lt")
        if font_time is not None:
            _draw_text(d, (w - margin_x, top), time.strftime("%H:%M:%S", time.localtime(now)),
                   fill=theme, font=font_time, anchor="rt")
    fan_fam, fan_bold, fan_ital, fan_pct = _line_style(target, "mon_fan", False)
    sources = target.get("monitor_sources")
    devices = target.get("monitor_devices")
    if not isinstance(devices, dict):
        devices = {}
    fan_src = _monitor_source_for(sources, "fan")
    fan_metric = _monitor_metric_for(fan_src, s, device_id=str(devices.get("fan") or ""))
    metric_items = [it for it in items if it in C.LCD_MONITOR_ITEM_KEYS]
    fan_is_footer = bool(show_fan and metric_items and metric_items[-1] == "fan")
    footer_h = max(14, int(h * 0.075 * scale * fan_pct)) if fan_is_footer else 0.0
    custom_raw = expand_text_vars(str(target.get("text") or "").strip(), stats, now).strip()
    custom_lines: List[str] = []
    custom_font = None
    custom_step = 0.0
    if "custom" in items and custom_raw:
        cfam, cbold, cital, cpct = _line_style(target, "mon_custom", True)
        cjk = _has_cjk(custom_raw)
        longest = max(custom_raw.splitlines() or [custom_raw], key=len)
        custom_font, custom_size = _fit_font_sized(
            d, longest, w * 0.84, max(8, int(max(9, int(h * 0.06)) * scale * cpct)),
            bold=cbold, mono=True, cjk=cjk, family=cfam, italic=cital)
        custom_lines = _wrap_text_pil(d, custom_raw, custom_font, w * 0.84)[:2]
        custom_step = max(10, int(custom_size * 1.32))
    custom_h = custom_step * len(custom_lines)
    custom_gap = max(4, int(h * 0.01 * scale)) if custom_lines else 0
    rows: List[Tuple[str, str, str, float, Tuple[int, int, int], str]] = []
    for it in metric_items:
        if it == "fan" and fan_is_footer:
            continue
        src = _monitor_source_for(sources, it)
        metric = _monitor_metric_for(src, s, device_id=str(devices.get(it) or ""))
        color = theme
        if metric["group"] == "gpu":
            color = theme if rainbow else (245, 158, 11)
        elif metric["group"] == "ram":
            color = theme if rainbow else (52, 211, 153)
        rows.append((metric["label"], metric["value"], metric["sub"], metric["pct"],
                     color, f"mon_{it}"))
    rows_top = top + header_h
    rows_bottom = bottom - footer_h - (custom_h + custom_gap if custom_lines else 0)
    if rows:
        rows_h = max(20.0, rows_bottom - rows_top)
        row_h = rows_h / len(rows)
        narrow = h > w
        if narrow:
            base_label = max(10, min(int(row_h * 0.26), int(w * 0.085)))
            base_value = max(10, min(int(row_h * 0.30), int(w * 0.115)))
            base_sub = max(9, min(int(row_h * 0.17), int(w * 0.055)))
        else:
            base_label = max(10, int(row_h * 0.34))
            base_value = max(10, int(row_h * 0.38))
            base_sub = max(9, int(row_h * 0.26))
        for idx, (label, value, sub, pct, color, row_key) in enumerate(rows):
            rfam, rbold, rital, rpct = _line_style(target, row_key, True)
            _sfam, sbold, _sital, _ = _line_style(target, row_key, False)
            label_size = max(8, min(int(base_label * scale * rpct), max(8, int(row_h * 0.55))))
            value_size = max(8, min(int(base_value * scale * rpct), max(8, int(row_h * 0.65))))
            sub_size = max(8, min(int(base_sub * scale * rpct), max(8, int(row_h * 0.40))))
            font_label = _font(label_size, rbold, True, family=rfam, italic=rital)
            font_value = _font(value_size, rbold, True, family=rfam, italic=rital)
            font_sub = _font(sub_size, sbold, True, family=rfam, italic=rital)
            ry = rows_top + idx * row_h
            if narrow:
                _draw_text(d, (margin_x, ry + row_h * 0.03), label, fill=_dim_color(color, 0.95),
                       font=font_label, anchor="lt")
                _draw_text(d, (w - margin_x, ry + row_h * 0.01), value, fill=color,
                       font=font_value, anchor="rt")
                if sub:
                    _draw_text(d, (margin_x, ry + row_h * 0.34), sub, fill=_dim_color(theme, 0.72),
                           font=font_sub, anchor="lt")
                bar_y = ry + row_h * 0.66
                bar_h = max(6, int(row_h * 0.11))
            else:
                text_y = ry + row_h * 0.06
                _draw_text(d, (margin_x, text_y), label, fill=_dim_color(color, 0.95),
                       font=font_label, anchor="lt")
                _draw_text(d, (w - margin_x, text_y), value, fill=color,
                       font=font_value, anchor="rt")
                if sub:
                    _draw_text(d, (w - margin_x - _text_len(d, value, font_value) - 8,
                            text_y + row_h * 0.10),
                           sub, fill=_dim_color(theme, 0.70), font=font_sub, anchor="rt")
                bar_y = ry + row_h * 0.60
                bar_h = max(5, int(row_h * 0.17))
            bar_x0, bar_x1 = margin_x, w - margin_x
            radius = bar_h // 2
            d.rounded_rectangle([bar_x0, bar_y, bar_x1, bar_y + bar_h], radius=radius,
                                fill=(24, 34, 52))
            fill_w = max(0, int((bar_x1 - bar_x0) * max(0.0, min(100.0, pct)) / 100.0))
            if fill_w > 0:
                d.rounded_rectangle([bar_x0, bar_y, bar_x0 + max(bar_h, fill_w), bar_y + bar_h],
                                    radius=radius, fill=color)
    if custom_lines:
        tx, anchor = _text_anchor(target, w)
        base_y = rows_bottom + custom_gap
        for idx, line in enumerate(custom_lines):
            _draw_text(d, (tx, base_y + custom_step * (idx + 0.5)), line, fill=theme,
                   font=custom_font, anchor=anchor)
    if fan_is_footer:
        _draw_text(d, (w / 2, bottom - footer_h * 0.45), fan_metric["text"],
               fill=_dim_color(theme, 0.75),
               font=_font(max(9, int(footer_h * 0.45)), fan_bold, True,
                          family=fan_fam, italic=fan_ital),
               anchor="mm")
    return img


def _render_gauge_pil(target: Dict[str, Any], stats: Dict[str, Any], now: float) -> Any:
    w, h = _target_dims(target)
    img = _background(w, h)
    d = ImageDraw.Draw(img)
    theme = _base_theme(target, now, stats)
    scale = _font_scale(target)
    _draw_border(d, w, h, theme)
    metrics = gauge_metrics(target, stats)
    n = len(metrics)
    if n == 1:
        value, maximum, label, display = metrics[0]
        gfam, gbold, gital, gpct = _line_style(target, "gauge_1", True)
        ratio = max(0.0, min(1.0, value / maximum if maximum else 0.0))
        cx, cy = w / 2, h * 0.47
        radius = min(w, h) * 0.30
        ring_w = max(6, int(min(w, h) * 0.055))
        box = [cx - radius, cy - radius, cx + radius, cy + radius]
        d.arc(box, start=0, end=360, fill=(26, 37, 56), width=ring_w)
        if ratio > 0:
            d.arc(box, start=-90, end=-90 + 360 * ratio, fill=theme, width=ring_w)
        font_val = _fit_font(d, display, radius * 1.55,
                             max(8, int(int(min(w, h) * 0.20) * scale * gpct)), bold=gbold,
                             mono=True, family=gfam, italic=gital)
        _draw_text(d, (cx, cy - h * 0.005), display, fill=theme, font=font_val, anchor="mm")
        font_label = _fit_font(d, label, w * 0.6,
                               max(8, int(int(min(w, h) * 0.075) * scale * gpct)), bold=gbold,
                               mono=True, family=gfam, italic=gital)
        _draw_text(d, (w / 2, h * 0.82), label, fill=_dim_color(theme, 0.8), font=font_label, anchor="mm")
        return img
    if w >= h:
        if n == 2:
            cols, rows = 2, 1
        elif n == 4:
            cols, rows = 2, 2
        elif w / max(1, h) >= 1.6:
            cols, rows = 3, 1
        else:
            cols, rows = 2, 2
    else:
        cols, rows = (2, 2) if n == 4 else (1, n)
    margin = max(4, int(min(w, h) * 0.035))
    cell_w = (w - 2 * margin) / cols
    cell_h = (h - 2 * margin) / rows
    for idx, (value, maximum, label, display) in enumerate(metrics):
        gfam, gbold, gital, gpct = _line_style(target, f"gauge_{idx + 1}", True)
        row_i, col_i = divmod(idx, cols)
        cx = margin + (col_i + 0.5) * cell_w
        cell_top = margin + row_i * cell_h
        cy = cell_top + cell_h * 0.42
        radius = min(cell_w * 0.34, cell_h * 0.30)
        ring_w = max(3, int(min(cell_w, cell_h) * 0.055))
        ratio = max(0.0, min(1.0, value / maximum if maximum else 0.0))
        box = [cx - radius, cy - radius, cx + radius, cy + radius]
        d.arc(box, start=0, end=360, fill=(26, 37, 56), width=ring_w)
        if ratio > 0:
            d.arc(box, start=-90, end=-90 + 360 * ratio, fill=theme, width=ring_w)
        font_val = _fit_font(d, display, radius * 1.55,
                             max(8, int(int(min(cell_w, cell_h) * 0.22) * scale * gpct)),
                             bold=gbold, mono=True, family=gfam, italic=gital)
        _draw_text(d, (cx, cy), display, fill=theme, font=font_val, anchor="mm")
        font_label = _fit_font(d, label, cell_w * 0.86,
                               max(8, int(int(cell_h * 0.13) * scale * gpct)),
                               bold=gbold, mono=True, family=gfam, italic=gital)
        _draw_text(d, (cx, cell_top + cell_h * 0.9), label, fill=_dim_color(theme, 0.8),
               font=font_label, anchor="mm")
    return img


def _rainbow_gradient(w: int, h: int, now: float, fps: Any = 10) -> Any:
    """横向滚动的彩虹渐变（与「彩虹」内容同款样式）。"""
    speed = max(1, min(10, int(fps or 10)))
    shift = float(int(float(now) * 20.0 * speed))
    row = bytearray()
    for x in range(w):
        r, g, b = hsv_to_rgb(((x * 360.0 / max(1, w)) + shift) % 360.0, 1.0, 1.0)
        row += bytes((r, g, b))
    line = Image.frombytes("RGB", (w, 1), bytes(row))
    return line.resize((w, h), Image.Resampling.NEAREST if hasattr(Image, "Resampling")
                       else Image.NEAREST)


def _render_rainbow_pil(target: Dict[str, Any], stats: Dict[str, Any], now: float) -> Any:
    w, h = _target_dims(target)
    return _rainbow_gradient(w, h, now, target.get("fps", 10))


def apply_rainbow_theme(img: Any, target: Dict[str, Any], now: float) -> Any:
    """把彩虹主题应用到画面：保留前景亮度，按 x 位置铺横向滚动彩虹渐变。"""
    if not (HAS_PIL and isinstance(img, Image.Image)):
        return img
    w, h = img.size
    grad = _rainbow_gradient(w, h, now, target.get("fps", 10))
    gray = img.convert("L").convert("RGB")
    return ImageChops.multiply(grad, gray)


def _render_error_pil(target: Dict[str, Any], message: str) -> Any:
    w, h = _target_dims(target)
    img = _background(w, h)
    d = ImageDraw.Draw(img)
    theme = resolve_theme(target)
    _draw_border(d, w, h, (239, 68, 68))
    font = _fit_font(d, "MEDIA ERROR", w * 0.8, int(h * 0.14), bold=True, mono=True)
    _draw_text(d, (w / 2, h * 0.38), "MEDIA ERROR", fill=(248, 113, 113), font=font, anchor="mm")
    lines = _wrap_text_pil(d, message, _font(max(10, int(h * 0.06)), False, False, True), w * 0.84)[:3]
    font2 = _font(max(9, int(h * 0.058)), False, False, True)
    for i, line in enumerate(lines):
        _draw_text(d, (w / 2, h * 0.58 + i * h * 0.085), line, fill=_dim_color(theme, 0.8),
               font=font2, anchor="mm")
    return img


def _target_dims(target: Dict[str, Any]) -> Tuple[int, int]:
    size = target.get("_render_size")
    if isinstance(size, (tuple, list)) and len(size) == 2:
        return int(size[0]), int(size[1])
    key = target.get("resolution", "warframe_320")
    return tuple(C.LCD_RESOLUTIONS.get(key, (320, 320)))  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# 纯标准库降级渲染（无 Pillow 时仍保证基础内容与测试可用）
# ---------------------------------------------------------------------------
FONT_5X7 = {
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00010", "00100", "01000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11100", "10010", "10001", "10001", "10001", "10010", "11100"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01110"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "10010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
    ":": ["00000", "00100", "00100", "00000", "00100", "00100", "00000"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    "%": ["11001", "11010", "00100", "01000", "10011", "00110", "00000"],
    "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000"],
    "·": ["00000", "00000", "00000", "00100", "00000", "00000", "00000"],
    " ": ["00000"] * 7,
}


class PureCanvas:
    """无第三方依赖的 RGB888 画布。"""

    def __init__(self, w: int, h: int, bg: Tuple[int, int, int] = (7, 10, 18)) -> None:
        self.w, self.h = w, h
        self.buf = bytearray(bytes(bg) * (w * h))

    def fill(self, rgb: Tuple[int, int, int]) -> None:
        self.buf = bytearray(bytes(rgb) * (self.w * self.h))

    def rect(self, x0: int, y0: int, x1: int, y1: int, rgb: Tuple[int, int, int]) -> None:
        x0, x1 = max(0, int(x0)), min(self.w, int(x1))
        y0, y1 = max(0, int(y0)), min(self.h, int(y1))
        if x1 <= x0 or y1 <= y0:
            return
        row = bytes(rgb) * (x1 - x0)
        for y in range(y0, y1):
            off = (y * self.w + x0) * 3
            self.buf[off:off + len(row)] = row

    def frame(self, rgb: Tuple[int, int, int], m: Optional[int] = None, t: Optional[int] = None) -> None:
        m = m or max(6, int(min(self.w, self.h) * 0.03))
        t = t or max(2, int(min(self.w, self.h) * 0.012))
        self.rect(m, m, self.w - m, m + t, rgb)
        self.rect(m, self.h - m - t, self.w - m, self.h - m, rgb)
        self.rect(m, m, m + t, self.h - m, rgb)
        self.rect(self.w - m - t, m, self.w - m, self.h - m, rgb)

    def text(self, text: str, cx: int, cy: int, rgb: Tuple[int, int, int],
             scale: int = 2, center: bool = True) -> None:
        text = str(text).upper()
        scale = max(1, int(scale))
        gw = 6 * scale
        total_w = len(text) * gw
        x = cx - total_w // 2 if center else cx
        y = cy - (7 * scale) // 2
        for ch in text:
            glyph = FONT_5X7.get(ch, FONT_5X7[" "])
            for gy, bits in enumerate(glyph):
                for gx, bit in enumerate(bits):
                    if bit == "1":
                        self.rect(x + gx * scale, y + gy * scale,
                                  x + (gx + 1) * scale, y + (gy + 1) * scale, rgb)

    def to_pil(self) -> Any:
        if not HAS_PIL:
            return None
        return Image.frombytes("RGB", (self.w, self.h), bytes(self.buf))


def _pure_render(target: Dict[str, Any], stats: Dict[str, Any], now: float) -> PureCanvas:
    w, h = _target_dims(target)
    theme = resolve_theme(target, now, stats)
    content = str(target.get("content", "clock"))
    cv = PureCanvas(w, h)
    if content == "off":
        cv.fill((0, 0, 0))
        return cv
    if content == "rainbow":
        for x in range(w):
            r, g, b = hsv_to_rgb(((x * 360.0 / max(1, w)) + now * 90) % 360.0)
            cv.rect(x, 0, x + 1, h, (r, g, b))
        return cv
    cv.frame(_dim_color(theme, 0.85))
    s = _parse_stats(stats)
    if content == "clock":
        lt = time.localtime(now)
        cv.text(time.strftime("%H:%M:%S", lt), w // 2, int(h * 0.45), theme,
                max(1, int(min(w, h) * 0.28 / (8 * 6))))
        cv.text(time.strftime("%Y-%m-%d", lt), w // 2, int(h * 0.70), theme,
                max(1, int(min(w, h) * 0.08 / (10 * 6) + 0.5)))
    elif content == "system_monitor":
        lines = [
            ("CPU", f"{s['cpu_usage']:.0f}% {_fmt_temp(s['cpu_temp'], 'C')}"),
            ("GPU", f"{s['gpu_usage']:.0f}% {_fmt_temp(s['gpu_temp'], 'C')}"),
            ("RAM", f"{s['mem_percent']:.0f}%"),
        ]
        row_h = int(h * 0.72 / 3)
        for i, (label, val) in enumerate(lines):
            y = int(h * 0.14) + i * row_h + row_h // 2
            cv.text(label, int(w * 0.10), y, theme, 2, center=False)
            cv.text(val.replace("°", ""), w - int(w * 0.10) - len(val) * 12, y, theme, 2, center=False)
    elif content == "gauge":
        value, maximum, label, display = gauge_metric(target, stats)
        cv.text(display.replace("°", ""), w // 2, int(h * 0.44), theme,
                max(1, int(min(w, h) * 0.18 / (max(1, len(display)) * 6))))
        cv.text(label, w // 2, int(h * 0.74), _dim_color(theme, 0.8), 2)
    elif content == "system_info":
        lines = ["MXDEX SYSTEM", f"CPU {_fmt_temp(s['cpu_temp'], 'C')}",
                 f"FAN {int(s['fan_rpm']) if s['fan_rpm'] is not None else '--'} RPM"]
        for i, line in enumerate(lines):
            cv.text(line.replace("°", ""), w // 2, int(h * (0.30 + i * 0.17)), theme, 2)
    else:
        raw = str(target.get("text") or "MXDex").upper()
        lines = [raw[i:i + 16] for i in range(0, min(len(raw), 48), 16)] or ["MXDEX"]
        scale = max(1, min(5, w // (max(1, max(len(x) for x in lines)) * 6 + 4)))
        for i, line in enumerate(lines):
            cv.text(line, w // 2, int(h * (0.5 + (i - (len(lines) - 1) / 2) * 0.16)),
                    theme, scale)
    if content == "text" and not HAS_PIL:
        pass
    if content == "image":
        raise RuntimeError("图片渲染需要 Pillow 或 ffmpeg")
    return cv


def _apply_media_overlay(target: Dict[str, Any], stats: Dict[str, Any], now: float, img: Any) -> Any:
    """在图片/GIF/视频画面上叠加自定义文本（支持变量与多行）。"""
    items = target.get("media_items")
    if not isinstance(items, (list, tuple)):
        items = C.LCD_MEDIA_DEFAULT_ITEMS
    if "overlay" not in [str(x).strip().lower() for x in items]:
        return img
    if not HAS_PIL or not isinstance(img, Image.Image):
        return img
    raw = expand_text_vars(str(target.get("text") or "").strip(), stats, now).strip()
    if not raw:
        return img
    w, h = img.size
    theme = resolve_theme(target, now, stats)
    draw = ImageDraw.Draw(img)
    scale = _font_scale(target)
    base_px = max(10, int(h * 0.075))
    template_lines = raw.splitlines() or [raw]
    overlay_styles: List[Tuple[str, str, bool, bool, bool, int]] = []
    for idx, tline in enumerate(template_lines[:12], 1):
        fam, bold, ital, pct = _line_style(target, f"media_line_{idx}", True)
        overlay_styles.append((tline, fam, bold, ital, _has_cjk(tline),
                               max(9, int(base_px * scale * pct))))

    def build(shrink: float) -> Tuple[List[Tuple[str, Any, int]], float]:
        built: List[Tuple[str, Any, int]] = []
        for tline, fam, bold, ital, cjk, start in overlay_styles:
            size = max(9, int(start * shrink))
            font = _font(size, bold, False, cjk, fam, ital)
            wrapped = _wrap_text_pil(draw, tline, font, w * 0.86)
            step = max(10, int(size * 1.3))
            for ln in wrapped:
                built.append((ln, font, step))
        built = built[:3]
        return built, float(sum(step for _, _, step in built))

    built, block_h = build(1.0)
    shrink = 1.0
    while shrink > 0.3 and block_h > h * 0.34:
        shrink -= 0.05
        built, block_h = build(shrink)
    pad_y = max(4, int(h * 0.02))
    top = max(0, h - pad_y - block_h)
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    ld.rectangle([0, max(0, top - pad_y), w, h], fill=(0, 0, 0, int(255 * 0.45)))
    align = str(target.get("text_align") or "center")
    if align == "left":
        tx, anchor = max(6.0, w * 0.07), "lm"
    elif align == "right":
        tx, anchor = w - max(6.0, w * 0.07), "rm"
    else:
        tx, anchor = w / 2, "mm"
    y = float(top)
    for line, font, step in built:
        _draw_text(ld, (tx, y + step / 2), line, fill=theme + (255,), font=font, anchor=anchor)
        y += step
    return Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")


# ---------------------------------------------------------------------------
# 对外渲染 API
# ---------------------------------------------------------------------------
def render_logical(target: Dict[str, Any], stats: Optional[Dict[str, Any]] = None,
                   media: Optional[MediaManager] = None, now: Optional[float] = None) -> Any:
    """渲染逻辑画面（原生分辨率，未旋转）：返回 PIL.Image 或 PureCanvas。"""
    now = time.time() if now is None else now
    content = str(target.get("content", "clock"))
    stats = stats or {}
    if not HAS_PIL:
        if content in ("image", "gif", "video"):
            if media is None:
                raise RuntimeError("媒体播放需要 Pillow 或 ffmpeg")
            w, h = _target_dims(target)
            fps = int(target.get("fps", 10) or 10)
            fit = str(target.get("media_fit", "cover") or "cover")
            return media.render(content, str(target.get("media_path", "")), w, h, fps, now, fit=fit)
        return _pure_render(target, stats, now)
    if content == "off":
        w, h = _target_dims(target)
        return Image.new("RGB", (w, h), (0, 0, 0))
    if content in ("image", "gif", "video"):
        if media is None:
            raise RuntimeError("缺少媒体管理器")
        w, h = _target_dims(target)
        fps = int(target.get("fps", 10) or 10)
        fit = str(target.get("media_fit", "cover") or "cover")
        img = media.render(content, str(target.get("media_path", "")), w, h, fps, now, fit=fit)
        return _apply_media_overlay(target, stats, now, img)
    if content == "rainbow":
        return _render_rainbow_pil(target, stats, now)
    if content == "clock":
        img = _render_clock_pil(target, stats, now)
    elif content == "gauge":
        img = _render_gauge_pil(target, stats, now)
    elif content == "system_monitor":
        img = _render_system_monitor_pil(target, stats, now)
    elif content == "system_info":
        img = _render_system_info_pil(target, stats, now)
    else:
        img = _render_text_pil(target, stats, now)
    if content in _RAINBOW_TINT_CONTENTS and is_rainbow_resolved(target, stats):
        img = apply_rainbow_theme(img, target, now)
    return img


def rotate_clockwise(img: Any, angle: int) -> Any:
    angle = int(angle) % 360
    if not angle:
        return img
    if HAS_PIL and isinstance(img, Image.Image):
        if angle == 90:
            return img.transpose(Image.Transpose.ROTATE_270)
        if angle == 180:
            return img.transpose(Image.Transpose.ROTATE_180)
        if angle == 270:
            return img.transpose(Image.Transpose.ROTATE_90)
        return img.rotate(-angle, expand=True, resample=Image.BICUBIC)
    if isinstance(img, PureCanvas):
        src = img.buf
        w, h = img.w, img.h
        dst = PureCanvas(w, h)
        dst.w, dst.h = (h, w) if angle in (90, 270) else (w, h)
        dst.buf = bytearray(dst.w * dst.h * 3)
        for y in range(h):
            for x in range(w):
                so = (y * w + x) * 3
                if angle == 90:
                    dx, dy = h - 1 - y, x
                elif angle == 180:
                    dx, dy = w - 1 - x, h - 1 - y
                else:
                    dx, dy = y, w - 1 - x
                do = (dy * dst.w + dx) * 3
                dst.buf[do:do + 3] = src[so:so + 3]
        return dst
    if angle == 90:
        return img.transpose(Image.Transpose.ROTATE_270)
    if angle == 180:
        return img.transpose(Image.Transpose.ROTATE_180)
    return img.transpose(Image.Transpose.ROTATE_90)


def apply_brightness(img: Any, brightness: int) -> Any:
    b = max(0, min(100, int(brightness if brightness is not None else 100))) / 100.0
    if b >= 0.999:
        return img
    if HAS_PIL and isinstance(img, Image.Image):
        if b <= 0.001:
            return Image.new("RGB", img.size, (0, 0, 0))
        return ImageEnhance.Brightness(img).enhance(b)
    if isinstance(img, PureCanvas):
        lut = bytes(int(i * b) for i in range(256))
        img.buf = bytearray(bytes(lut[v] for v in img.buf))
        return img
    return img


def encode_rgb565(img: Any, big_endian: bool = False, invert: bool = False) -> bytes:
    """把 RGB 图像编码为 RGB565 原始字节。"""
    w, h = img.size if HAS_PIL and isinstance(img, Image.Image) else (img.w, img.h)
    if HAS_PIL and isinstance(img, Image.Image):
        rgb = img.tobytes()
    else:
        rgb = bytes(img.buf)
    if HAS_NUMPY:
        arr = _np.frombuffer(rgb, dtype=_np.uint8).reshape((h, w, 3)).astype(_np.uint16)
        r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
        if invert:
            r, b = b, r
        val = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
        return val.astype(">u2" if big_endian else "<u2").tobytes()
    out = bytearray()
    pack_fmt = ">H" if big_endian else "<H"
    from struct import pack
    for i in range(0, len(rgb), 3):
        r, g, b = rgb[i], rgb[i + 1], rgb[i + 2]
        if invert:
            r, b = b, r
        out += pack(pack_fmt, ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3))
    return bytes(out)


def encode_jpeg(img: Any, quality: int = 85) -> bytes:
    if HAS_PIL and isinstance(img, Image.Image):
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=int(quality))
        return buf.getvalue()
    # 无 Pillow 时尝试用 ffmpeg 转码单帧
    exe = find_ffmpeg()
    w, h = img.w, img.h
    rgb = bytes(img.buf)
    if not exe:
        raise RuntimeError("JPEG 编码需要 Pillow 或 ffmpeg")
    proc = subprocess.run(
        [exe, "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{w}x{h}", "-i", "pipe:0", "-frames:v", "1", "-f", "image2pipe",
         "-vcodec", "mjpeg", "-q:v", "3", "pipe:1"],
        input=rgb, capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=10,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("JPEG 编码失败")
    return proc.stdout


MAX_JPEG_FRAME_BYTES = 450_000


def encode_wire(logical: Any, profile: Any, user_rotation: int = 0, brightness: int = 100,
                invert: bool = False, quality: int = 85) -> Tuple[bytes, int]:
    """逻辑画面 → 亮度缩放 → 硬件线序旋转 → 协议编码。

    返回 (载荷字节, 实际旋转角度)。
    """
    angle = int(profile.wire_angle(user_rotation)) if profile is not None else (
        (360 - int(user_rotation)) % 360 if int(user_rotation or 0) % 360 else 0)
    img = apply_brightness(logical, brightness)
    img = rotate_clockwise(img, angle)
    if profile is not None and getattr(profile, "jpeg", False):
        data = encode_jpeg(img, quality)
        if len(data) > MAX_JPEG_FRAME_BYTES:
            # 部分 Bulk 固件会丢弃 >=450KB 的 JPEG，逐步降质直到可被接收
            for q in (75, 65, 55, 45, 35, 25, 15):
                data = encode_jpeg(img, q)
                if len(data) <= MAX_JPEG_FRAME_BYTES:
                    break
        return data, angle
    big_endian = bool(getattr(profile, "big_endian", False)) if profile is not None else False
    return encode_rgb565(img, big_endian=big_endian, invert=bool(invert)), angle


def render_error_frame(target: Dict[str, Any], message: str) -> Tuple[bytes, int]:
    """渲染一张错误提示画面（用于媒体加载失败等），返回编码后的载荷。"""
    w, h = _target_dims(target)
    if HAS_PIL:
        img = _render_error_pil(target, message)
    else:
        cv = PureCanvas(w, h)
        cv.frame((239, 68, 68))
        cv.text("MEDIA ERROR", w // 2, int(h * 0.40), (248, 113, 113), 2)
        cv.text(str(message)[:20].upper(), w // 2, int(h * 0.62), (248, 113, 113), 1)
        img = cv
    img = apply_brightness(img, int(target.get("brightness", 100) or 100))
    return encode_rgb565(img, big_endian=False), 0


def render_frame(target: Dict[str, Any], telemetry: Optional[Dict[str, Any]] = None,
                 media: Optional[MediaManager] = None, now: Optional[float] = None,
                 profile: Any = None) -> bytes:
    """兼容旧接口：直接返回线序编码后的原始像素载荷（RGB565 字节）。"""
    if profile is None:
        # 根据 resolution / pixel_order 构造一个最简 profile
        from .lcd_transport import LcdProfile
        w, h = _target_dims(target)
        big_endian = target.get("pixel_order", "rgb565_le") == "rgb565_be"
        profile = LcdProfile(w, h, big_endian=big_endian)
    logical = render_logical(target, telemetry, media, now=now)
    payload, _ = encode_wire(logical, profile, user_rotation=0,
                             brightness=int(target.get("brightness", 100) or 100),
                             invert=bool(target.get("invert_rgb565", False)))
    return payload
