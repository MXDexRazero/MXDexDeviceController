"""生成 MXDexDeviceController 应用图标（与网页面板 brand 的蓝色渐变 M 一致）。

纯标准库实现：超采样光栅化 → 多尺寸 32bpp DIB / PNG 混合 ICO。
用法：python tools/make_icon.py
输出：bin/mxdex.ico、native/mxdex.ico
"""
from __future__ import annotations

import math
import shutil
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 与 webui/index.html brand SVG 相同的几何（40x40 视图）
M_POLY = [
    (10, 28), (10, 12), (14, 12), (20, 21), (26, 12), (30, 12),
    (30, 28), (26, 28), (26, 19), (20, 27), (14, 19), (14, 28),
]
C1 = (0x38, 0xBD, 0xF8)  # #38bdf8
C2 = (0x81, 0x8C, 0xF8)  # #818cf8


def _in_rounded_rect(x: float, y: float, x0=2.0, y0=2.0, x1=38.0, y1=38.0, r=10.0) -> bool:
    if x < x0 or x > x1 or y < y0 or y > y1:
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def _in_poly(x: float, y: float, poly) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xin = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xin:
                inside = not inside
    return inside


def _lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def render_rgba(size: int) -> bytes:
    """渲染 size x size 的 RGBA 图像（每行前置 PNG filter 字节 0）。"""
    scale = 40.0 / size
    ss = 4
    rows = bytearray()
    for py in range(size):
        rows.append(0)
        for px in range(size):
            r = g = b = 0.0
            cover = 0
            for sy in range(ss):
                for sx in range(ss):
                    ux = (px + (sx + 0.5) / ss) * scale
                    uy = (py + (sy + 0.5) / ss) * scale
                    if not _in_rounded_rect(ux, uy):
                        continue
                    if _in_poly(ux, uy, M_POLY):
                        col = (255, 255, 255)
                    else:
                        t = ((ux - 2) + (uy - 2)) / 72.0
                        col = _lerp(C1, C2, max(0.0, min(1.0, t)))
                    r += col[0]
                    g += col[1]
                    b += col[2]
                    cover += 1
            if cover:
                alpha = int(round(255 * cover / (ss * ss)))
                rows += bytes((int(round(r / cover)), int(round(g / cover)),
                               int(round(b / cover)), alpha))
            else:
                rows += bytes((0, 0, 0, 0))
    return bytes(rows)


def _png_from_rgba(size: int, rgba_rows: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(rgba_rows, 9)) + chunk(b"IEND", b""))


def _dib_from_rgba(size: int, rgba_rows: bytes) -> bytes:
    """32bpp ICO DIB：BITMAPINFOHEADER + 自底向上 BGRA + AND mask。"""
    # rgba_rows 每行: 1 字节 filter + size*4 字节 RGBA
    stride = 1 + size * 4
    xor = bytearray()
    for y in range(size - 1, -1, -1):
        base = y * stride + 1
        for x in range(size):
            off = base + x * 4
            r, g, b, a = rgba_rows[off:off + 4]
            xor += bytes((b, g, r, a))
    and_stride = ((size + 31) // 32) * 4
    and_mask = bytes(and_stride * size)
    bih = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0,
                      len(xor) + len(and_mask), 0, 0, 0, 0)
    return bih + bytes(xor) + and_mask


def build_ico(path: Path, sizes=(16, 24, 32, 48, 64, 128, 256)) -> None:
    images = []
    for size in sizes:
        rgba = render_rgba(size)
        data = _png_from_rgba(size, rgba) if size >= 128 else _dib_from_rgba(size, rgba)
        images.append((size, data))
    count = len(images)
    header = struct.pack("<HHH", 0, 1, count)
    offset = 6 + 16 * count
    entries = bytearray()
    payload = bytearray()
    for size, data in images:
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        payload += data
        offset += len(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + bytes(entries) + bytes(payload))


def main() -> None:
    bin_ico = ROOT / "bin" / "mxdex.ico"
    native_ico = ROOT / "native" / "mxdex.ico"
    build_ico(bin_ico)
    shutil.copyfile(bin_ico, native_ico)
    print(f"generated {bin_ico} ({bin_ico.stat().st_size} bytes), copied to {native_ico}")


if __name__ == "__main__":
    main()
