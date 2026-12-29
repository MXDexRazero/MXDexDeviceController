"""系统字体解析（按名称查找 TTF/TTC/OTF 文件）与 Windows 字体选择对话框。"""
from __future__ import annotations

import ctypes
import os
import re
import struct
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

IS_WIN = os.name == "nt"
_FONTS_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
_FONT_EXTENSIONS = (".ttf", ".ttc", ".otf", ".otc")

# family(lower) -> {(bold, italic): (path, face_index)}
_FAMILY_INDEX: Optional[Dict[str, Dict[Tuple[bool, bool], Tuple[str, int]]]] = None
_CJK_CACHE: Dict[Tuple[str, int], bool] = {}
_CHAR_CACHE: Dict[Tuple[str, int, int], bool] = {}
_STYLE_CACHE: Dict[Tuple[str, int], Tuple[bool, bool]] = {}

_STYLE_EXTRA_WORDS = {
    "light", "semilight", "semibold", "demibold", "black", "heavy", "thin",
    "medium", "extralight", "extrabold", "ultralight", "ultrablack", "book",
    "condensed", "extcond", "extended", "expanded", "narrow", "demi",
    "cond", "extracondensed", "semicondensed",
}
_STYLE_EXTRA_CJK = ("细", "中", "半粗", "特粗", "极粗", "扁", "窄", "扩展")


def _parse_name_table(data: bytes) -> Dict[int, List[str]]:
    """解析 OpenType name 表，返回 nameID -> 名称列表（含本地化名称）。"""
    out: Dict[int, List[str]] = {}
    if len(data) < 6:
        return out
    try:
        _fmt, count, str_off = struct.unpack(">HHH", data[:6])
    except struct.error:
        return out
    for i in range(min(count, 512)):
        rec = data[6 + i * 12:18 + i * 12]
        if len(rec) < 12:
            break
        pid, _eid, _lid, nid, ln, off = struct.unpack(">HHHHHH", rec)
        if nid not in (1, 2, 4, 16, 17) or not ln:
            continue
        raw = data[str_off + off:str_off + off + ln]
        if not raw:
            continue
        text = ""
        if pid in (0, 3):
            try:
                text = raw.decode("utf-16-be", errors="ignore")
            except Exception:  # noqa: BLE001
                text = ""
        elif pid == 1:
            try:
                text = raw.decode("mac_roman", errors="ignore")
            except Exception:  # noqa: BLE001
                text = ""
        text = text.strip("\x00").strip()
        if text and text not in out.setdefault(nid, []):
            out[nid].append(text)
    return out


def _style_flags(subfamilies: List[str]) -> Tuple[bool, bool, bool]:
    """(bold, italic, is_extra_style)"""
    low = " ".join(str(s or "").lower() for s in subfamilies)
    words = set(re.findall(r"[a-z]+", low))
    bold = "bold" in words or "粗体" in low or "粗" in low
    italic = ("italic" in words or "oblique" in words
              or "斜体" in low or "倾斜" in low)
    extra = bool(words & _STYLE_EXTRA_WORDS) or any(tok in low for tok in _STYLE_EXTRA_CJK)
    # 标准字形之外的字重/字形（Semibold/Light 等）应作为独立字体名，而不是覆盖常规字形
    if extra and not bold:
        bold = False
    return bold, italic, extra


def _parse_font_file(path: str) -> List[Dict[str, Any]]:
    """读取字体文件（含 TTC 各 face）的族名与字形信息。"""
    faces: List[Dict[str, Any]] = []
    p = Path(path)
    try:
        size = p.stat().st_size
    except OSError:
        return faces
    try:
        with p.open("rb") as fh:
            head = fh.read(12)
            if len(head) < 12:
                return faces
            if head[:4] == b"ttcf":
                num_fonts = struct.unpack(">I", head[8:12])[0]
                num_fonts = max(0, min(64, int(num_fonts)))
                raw_offs = fh.read(4 * num_fonts)
                if len(raw_offs) < 4 * num_fonts:
                    return faces
                face_offsets = list(struct.unpack(">%dI" % num_fonts, raw_offs))
            else:
                face_offsets = [0]
            for face_index, face_off in enumerate(face_offsets):
                if face_off >= size:
                    continue
                fh.seek(face_off)
                sfnt_hdr = fh.read(12)
                if len(sfnt_hdr) < 12:
                    continue
                num_tables = struct.unpack(">H", sfnt_hdr[4:6])[0]
                if not num_tables or num_tables > 512:
                    continue
                recs = fh.read(16 * num_tables)
                name_loc = None
                for i in range(num_tables):
                    rec = recs[i * 16:(i + 1) * 16]
                    if len(rec) < 16:
                        break
                    if rec[:4] == b"name":
                        _tag, _chk, off, ln = struct.unpack(">4sIII", rec)
                        name_loc = (off, ln)
                        break
                if not name_loc:
                    continue
                fh.seek(name_loc[0])
                names = _parse_name_table(fh.read(min(name_loc[1], 1 << 20)))
                if not names:
                    continue
                fam1 = names.get(1, [])
                fam16 = names.get(16, [])
                subfamily = names.get(17) or names.get(2) or []
                bold, italic, extra = _style_flags(subfamily)
                families: List[str] = []
                if extra:
                    candidates = fam1 or fam16
                else:
                    candidates = fam1 + fam16
                for fam in candidates:
                    fam = str(fam or "").strip()
                    if fam and fam not in families:
                        families.append(fam)
                if families:
                    faces.append({
                        "index": face_index,
                        "families": families,
                        "bold": bold,
                        "italic": italic,
                        "extra": extra,
                    })
    except (OSError, struct.error, ValueError):
        return faces
    return faces


def _registry_entries() -> List[Tuple[str, Path]]:
    entries: List[Tuple[str, Path]] = []
    if not IS_WIN:
        return entries
    try:
        import winreg  # type: ignore
    except Exception:  # noqa: BLE001
        return entries
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = winreg.OpenKey(
                root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts")
        except OSError:
            continue
        try:
            count = winreg.QueryInfoKey(key)[1]
            for i in range(count):
                try:
                    name, value, _ = winreg.EnumValue(key, i)
                except OSError:
                    break
                raw = str(value or "").strip()
                if not raw:
                    continue
                cand = Path(raw)
                if not cand.is_absolute():
                    cand = _FONTS_DIR / raw
                if cand.suffix.lower() not in _FONT_EXTENSIONS:
                    continue
                if not cand.is_file():
                    continue
                entries.append((str(name or ""), cand))
        finally:
            try:
                winreg.CloseKey(key)
            except OSError:
                pass
    return entries


def _fallback_aliases(registry_name: str) -> Tuple[List[str], bool, bool]:
    base = re.sub(r"\s*\((?:TrueType|OpenType|All res|VGA res)\)\s*$",
                  "", str(registry_name or ""), flags=re.IGNORECASE).strip()
    aliases = [x.strip() for x in base.split("&") if x.strip()]
    bold = False
    italic = False
    cleaned: List[str] = []
    for alias in aliases:
        low = alias.lower()
        words = set(re.findall(r"[a-z]+", low))
        if "bold" in words and "semibold" not in words:
            bold = True
        if "italic" in words or "oblique" in words:
            italic = True
        extra = bool(words & _STYLE_EXTRA_WORDS)
        if not extra:
            trimmed = re.sub(r"\s+(?:Bold\s+Italic|Bold|Italic|Regular)\s*$", "",
                             alias, flags=re.IGNORECASE).strip()
            if trimmed:
                cleaned.append(trimmed)
    return cleaned or aliases, bold, italic


def _build_index() -> Dict[str, Dict[Tuple[bool, bool], Tuple[str, int]]]:
    global _FAMILY_INDEX
    if _FAMILY_INDEX is not None:
        return _FAMILY_INDEX
    index: Dict[str, Dict[Tuple[bool, bool], Tuple[str, int]]] = {}
    entries = _registry_entries()
    processed: Dict[str, List[Dict[str, Any]]] = {}
    for reg_name, path in entries:
        pstr = str(path)
        if pstr not in processed:
            processed[pstr] = _parse_font_file(pstr)
        faces = processed[pstr]
        if not faces:
            aliases, bold, italic = _fallback_aliases(reg_name)
            faces = [{"index": 0, "families": aliases, "bold": bold,
                      "italic": italic, "extra": False}]
        for face in faces:
            variant = (bool(face.get("bold")), bool(face.get("italic")))
            for fam in face.get("families") or []:
                key = str(fam or "").strip().lower()
                if not key:
                    continue
                bucket = index.setdefault(key, {})
                bucket.setdefault(variant, (pstr, int(face.get("index", 0))))
    _FAMILY_INDEX = index
    return index


def resolve_font(family: str, bold: bool = False,
                 italic: bool = False) -> Optional[Tuple[str, int]]:
    """按字体族名称解析字体文件路径与 face 索引（支持任意已安装系统字体）。"""
    key = str(family or "").strip().lower()
    if not key:
        return None
    index = _build_index()
    bucket = index.get(key)
    if not bucket:
        return None
    ordered = [
        (bool(bold), bool(italic)),
        (bool(bold), False),
        (False, bool(italic)),
        (False, False),
    ]
    for variant in ordered:
        hit = bucket.get(variant)
        if hit:
            return hit
    for hit in bucket.values():
        return hit
    return None


def font_style(path: str, face_index: int = 0) -> Tuple[bool, bool]:
    """返回字体文件指定 face 的 (bold, italic) 样式标记。"""
    key = (str(path), int(face_index))
    cached = _STYLE_CACHE.get(key)
    if cached is not None:
        return cached
    result = (False, False)
    try:
        faces = _parse_font_file(path)
        chosen = None
        for face in faces:
            if int(face.get("index", 0)) == int(face_index):
                chosen = face
                break
        if chosen is None and faces:
            chosen = faces[0]
        if chosen is not None:
            result = (bool(chosen.get("bold")), bool(chosen.get("italic")))
    except Exception:  # noqa: BLE001
        result = (False, False)
    _STYLE_CACHE[key] = result
    return result


def _find_tables(fh: Any, face_offset: int) -> Dict[bytes, Tuple[int, int]]:
    fh.seek(face_offset)
    sfnt_hdr = fh.read(12)
    if len(sfnt_hdr) < 12:
        return {}
    num_tables = struct.unpack(">H", sfnt_hdr[4:6])[0]
    if not num_tables or num_tables > 512:
        return {}
    recs = fh.read(16 * num_tables)
    tables: Dict[bytes, Tuple[int, int]] = {}
    for i in range(num_tables):
        rec = recs[i * 16:(i + 1) * 16]
        if len(rec) < 16:
            break
        tag, _chk, off, ln = struct.unpack(">4sIII", rec)
        tables[tag] = (off, ln)
    return tables


def _face_offset(path: str, face_index: int) -> int:
    with open(path, "rb") as fh:
        head = fh.read(12)
        if len(head) >= 12 and head[:4] == b"ttcf":
            num_fonts = struct.unpack(">I", head[8:12])[0]
            raw = fh.read(4 * max(0, min(64, int(num_fonts))))
            offs = struct.unpack(">%dI" % (len(raw) // 4), raw) if raw else ()
            if 0 <= face_index < len(offs):
                return int(offs[face_index])
            return 0
    return 0


def _cmap_covers(fh: Any, cmap_off: int, cp: int) -> Optional[bool]:
    fh.seek(cmap_off)
    head = fh.read(4)
    if len(head) < 4:
        return None
    _ver, num = struct.unpack(">HH", head)
    recs = fh.read(8 * num)
    best = None
    for i in range(min(num, 32)):
        rec = recs[i * 8:(i + 1) * 8]
        if len(rec) < 8:
            break
        pid, eid, off = struct.unpack(">HHI", rec)
        score = 0
        if pid == 3 and eid == 10:
            score = 4
        elif pid == 3 and eid == 1:
            score = 3
        elif pid == 0:
            score = 2
        if score and (best is None or score > best[0]):
            best = (score, off)
    if best is None:
        return None
    fh.seek(cmap_off + best[1])
    fmt_raw = fh.read(2)
    if len(fmt_raw) < 2:
        return None
    fmt = struct.unpack(">H", fmt_raw)[0]
    if fmt == 4:
        hdr = fh.read(12)
        if len(hdr) < 12:
            return None
        _length, _lang, seg2, _sr, _es, _rs = struct.unpack(">6H", hdr)
        seg = seg2 // 2
        if not seg:
            return None
        end_codes = struct.unpack(">%dH" % seg, fh.read(2 * seg))
        fh.read(2)
        start_codes = struct.unpack(">%dH" % seg, fh.read(2 * seg))
        id_deltas = struct.unpack(">%dh" % seg, fh.read(2 * seg))
        range_offsets_pos = fh.tell()
        range_offsets = struct.unpack(">%dH" % seg, fh.read(2 * seg))
        if cp > 0xFFFF:
            return False
        for i in range(seg):
            if start_codes[i] <= cp <= end_codes[i]:
                if range_offsets[i] == 0:
                    glyph = (cp + id_deltas[i]) & 0xFFFF
                    return bool(glyph)
                addr = (range_offsets_pos + i * 2 + range_offsets[i]
                        + (cp - start_codes[i]) * 2)
                fh.seek(addr)
                g = fh.read(2)
                if len(g) < 2:
                    return False
                glyph = struct.unpack(">H", g)[0]
                if glyph:
                    glyph = (glyph + id_deltas[i]) & 0xFFFF
                return bool(glyph)
        return False
    if fmt == 12:
        hdr = fh.read(14)
        if len(hdr) < 14:
            return None
        _res, _length, _lang, num_groups = struct.unpack(">HIII", hdr)
        for _ in range(min(num_groups, 4096)):
            grp = fh.read(12)
            if len(grp) < 12:
                break
            start, end, start_glyph = struct.unpack(">III", grp)
            if start <= cp <= end:
                return bool(start_glyph + (cp - start))
        return False
    return None


def font_supports_char(path: str, face_index: int = 0, codepoint: int = 0x4E2D) -> bool:
    """字体是否包含指定 Unicode 字符（无法解析 cmap 时保守返回 True）。"""
    key = (str(path), int(face_index), int(codepoint))
    cached = _CHAR_CACHE.get(key)
    if cached is not None:
        return cached
    result = True
    try:
        off = _face_offset(path, int(face_index))
        with open(path, "rb") as fh:
            tables = _find_tables(fh, off)
            cmap = tables.get(b"cmap")
            if cmap:
                covered = _cmap_covers(fh, cmap[0], int(codepoint))
                if covered is not None:
                    result = bool(covered)
    except (OSError, struct.error, ValueError):
        result = True
    _CHAR_CACHE[key] = result
    return result


def font_supports_cjk(path: str, face_index: int = 0,
                      codepoint: int = 0x4E2D) -> bool:
    """字体是否包含指定汉字（如「中」），用于中文内容自动回退判断。"""
    key = (str(path), int(face_index))
    cached = _CJK_CACHE.get(key)
    if cached is not None:
        return cached
    result = font_supports_char(path, face_index, codepoint)
    _CJK_CACHE[key] = result
    return result


# ---------------------------------------------------------------------------
# Windows 系统字体选择对话框（comdlg32 ChooseFontW）
# ---------------------------------------------------------------------------
class _LOGFONTW(ctypes.Structure):
    _fields_ = [
        ("lfHeight", ctypes.c_long),
        ("lfWidth", ctypes.c_long),
        ("lfEscapement", ctypes.c_long),
        ("lfOrientation", ctypes.c_long),
        ("lfWeight", ctypes.c_long),
        ("lfItalic", ctypes.c_ubyte),
        ("lfUnderline", ctypes.c_ubyte),
        ("lfStrikeOut", ctypes.c_ubyte),
        ("lfCharSet", ctypes.c_ubyte),
        ("lfOutPrecision", ctypes.c_ubyte),
        ("lfClipPrecision", ctypes.c_ubyte),
        ("lfQuality", ctypes.c_ubyte),
        ("lfPitchAndFamily", ctypes.c_ubyte),
        ("lfFaceName", ctypes.c_wchar * 32),
    ]


class _CHOOSEFONTW(ctypes.Structure):
    _fields_ = [
        ("lStructSize", ctypes.c_uint32),
        ("hwndOwner", ctypes.c_void_p),
        ("hDC", ctypes.c_void_p),
        ("lpLogFont", ctypes.POINTER(_LOGFONTW)),
        ("iPointSize", ctypes.c_int),
        ("Flags", ctypes.c_uint32),
        ("rgbColors", ctypes.c_uint32),
        ("lCustData", ctypes.c_void_p),
        ("lpfnHook", ctypes.c_void_p),
        ("lpTemplateName", ctypes.c_wchar_p),
        ("hInstance", ctypes.c_void_p),
        ("lpszStyle", ctypes.c_wchar_p),
        ("nFontType", ctypes.c_uint16),
        ("__missing_alignment__", ctypes.c_uint16),
        ("nSizeMin", ctypes.c_int32),
        ("nSizeMax", ctypes.c_int32),
    ]


CF_SCREENFONTS = 0x00000001
CF_INITTOLOGFONTSTRUCT = 0x00000040
CF_FORCEFONTEXIST = 0x00010000
CF_NOVERTFONTS = 0x01000000
DEFAULT_CHARSET = 1


def _comdlg32() -> Any:
    if not IS_WIN:
        raise RuntimeError("仅 Windows 支持系统字体选择对话框")
    lib = ctypes.WinDLL("comdlg32")
    lib.ChooseFontW.argtypes = [ctypes.POINTER(_CHOOSEFONTW)]
    lib.ChooseFontW.restype = ctypes.c_int
    return lib


def choose_font_dialog(initial_family: str = "") -> Dict[str, Any]:
    """弹出 Windows 字体选择对话框；返回 {'font_family': ...} 或 {'cancelled': True}。"""
    logfont = _LOGFONTW()
    logfont.lfHeight = -16
    logfont.lfWeight = 400
    logfont.lfCharSet = DEFAULT_CHARSET
    logfont.lfPitchAndFamily = 0
    family = str(initial_family or "").strip()
    if family:
        logfont.lfFaceName = family[:31]
    cf = _CHOOSEFONTW()
    cf.lStructSize = ctypes.sizeof(_CHOOSEFONTW)
    cf.hwndOwner = None
    cf.hDC = None
    cf.lpLogFont = ctypes.pointer(logfont)
    cf.iPointSize = 120
    cf.Flags = (CF_SCREENFONTS | CF_INITTOLOGFONTSTRUCT
                | CF_FORCEFONTEXIST | CF_NOVERTFONTS)
    cf.rgbColors = 0
    cf.lCustData = None
    cf.lpfnHook = None
    cf.lpTemplateName = None
    cf.hInstance = None
    cf.lpszStyle = None
    cf.nSizeMin = 0
    cf.nSizeMax = 0
    lib = _comdlg32()
    started = time.time()
    ok = lib.ChooseFontW(ctypes.byref(cf))
    if not ok:
        return {"cancelled": True, "elapsed": time.time() - started}
    chosen = str(logfont.lfFaceName or "").strip()
    return {"cancelled": False, "font_family": chosen, "elapsed": time.time() - started}


def reset_cache() -> None:
    """清空字体索引缓存（测试用）。"""
    global _FAMILY_INDEX
    _FAMILY_INDEX = None
    _CJK_CACHE.clear()
    _CHAR_CACHE.clear()
    _STYLE_CACHE.clear()
