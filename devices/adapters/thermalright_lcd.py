"""利民水冷 LCD 显示屏适配器（真实硬件直控 + 实时帧流）。

支持两类物理屏幕：
- 87AD:70DB（Dynamic Vision 360 ARGB 5.5 寸 960×540 等）→ WinUSB Bulk 协议；
- 0402:3922（Frozen Warframe 2.4 寸 320×240 等）→ SCSI 透传（PhysicalDrive，
  需管理员权限；非提权面板通过本机回环的提权助手转发）。

适配器在后台线程按刷新率持续渲染并下发帧（支持时钟、系统监控、文本、彩虹、仪表、
图片、GIF、视频），同时兼容写入 ``runtime/lcd_frame.rgb565`` 与 ``lcd_state.json``
供 SignalRGB / TRCC 等外部桥接消费。
"""
from __future__ import annotations

import struct
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .. import constants as C, hardware, lcd_render, lcd_transport
from ..lcd_render import MediaManager, encode_wire, render_frame as _render_frame
from ..lcd_transport import LcdProfile, ScsiLcd, WinUsbBulkLcd, normalize_resolution_key
from ..models import parse_color
from .base import DeviceAdapter

# 兼容旧导出
FONT_5X7 = lcd_render.FONT_5X7


def _hsv_to_rgb(h: float, s: float, v: float) -> Tuple[int, int, int]:
    return lcd_render.hsv_to_rgb(h, s, v)


def rgb565(r: int, g: int, b: int, byte_order: str = "rgb565_le", invert: bool = False) -> bytes:
    val = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
    if invert:  # 部分面板的 BGR565 修正
        val = ((b >> 3) << 11) | ((g >> 2) << 5) | (r >> 3)
    return struct.pack("<H" if byte_order == "rgb565_le" else ">H", val)


def render_frame(target: Dict[str, Any], telemetry: Dict[str, Any] | None = None) -> bytes:
    """按目标参数渲染一帧线序 RGB565 原始像素数据（兼容旧接口）。"""
    return _render_frame(target, telemetry)


class ThermalrightLcdAdapter(DeviceAdapter):
    name = "thermalright_lcd"
    capabilities = ("lcd",)

    def __init__(self, descriptor, options=None):
        super().__init__(descriptor, options)
        self._transport_kind = self._detect_transport_kind()
        self._hw: Any = None
        self._profile: Optional[LcdProfile] = None
        self._detected_resolution_key: Optional[str] = None
        self._hw_lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._stream_lock = threading.RLock()
        self._worker: Optional[threading.Thread] = None
        self._stop_event: Optional[threading.Event] = None
        self._first_event: Optional[threading.Event] = None
        self._first_error: str = ""
        self._current_target: Dict[str, Any] = {}
        self._telemetry_ref: Dict[str, Any] = {}
        self._last_send_ok = False
        self._last_error = ""
        self._last_apply_at = 0.0
        self._frames_sent = 0
        self._last_payload: Optional[bytes] = None
        self._last_angle = 0
        self._mode = "real" if lcd_transport.IS_WIN else "bridge"
        self.connected = True

    # ------------------------------------------------------------------ 基础
    def _detect_transport_kind(self) -> str:
        explicit = str(self.options.get("transport") or "").strip().lower()
        if explicit in ("bulk", "winusb", "usb"):
            return "bulk"
        if explicit in ("scsi", "usblcd"):
            return "scsi"
        hint = " ".join(str(self.options.get(k, "")) for k in ("detect", "hardware_id", "connection"))
        hint += " " + str(getattr(self.descriptor, "hardware_id", "")) + " " + str(self.descriptor.connection)
        if "87AD" in hint.upper() or "USBDISPLAY" in hint.upper():
            return "bulk"
        if "0402" in hint or "USBLCD" in hint.upper():
            return "scsi"
        return "bulk"

    def _default_resolution_key(self) -> str:
        key = str(self.options.get("resolution") or "warframe_320")
        return key if key in C.LCD_RESOLUTIONS else "warframe_320"

    def connect(self) -> bool:
        self._mode = "real" if lcd_transport.IS_WIN else "bridge"
        self.connected = True
        return True

    def disconnect(self) -> None:
        self._stop_worker()
        with self._hw_lock:
            if self._hw is not None:
                try:
                    self._hw.close()
                except Exception:  # noqa: BLE001
                    pass
                self._hw = None
                self._profile = None
        self.connected = False

    # ------------------------------------------------------------------ 探测
    def probe(self) -> Dict[str, Any]:
        profile = self._profile
        if profile is not None:
            width, height = profile.width, profile.height
            res_key = normalize_resolution_key(width, height, self._default_resolution_key())
            pixel_order = "rgb565_be" if profile.big_endian else "rgb565_le"
            pixel_format = "JPEG" if profile.jpeg else C.LCD_PX_FORMAT
            rot = profile.wire_angle(0)
        else:
            res_key = self._default_resolution_key()
            width, height = C.LCD_RESOLUTIONS.get(res_key, (320, 320))
            pixel_order = str(self.options.get("pixel_order") or "rgb565_le")
            pixel_format = "JPEG" if res_key in ("bulk_960x540", "dv_854x480") else C.LCD_PX_FORMAT
            rot = {"dv_320x240": 90, "custom": 90, "bulk_960x540": 180}.get(res_key, 0)
        trcc_procs = lcd_transport.list_trcc_processes() if lcd_transport.IS_WIN else []
        scsi = self._transport_kind == "scsi" and lcd_transport.IS_WIN
        scsi_ready = lcd_transport.scsi_helper_available() if scsi else False
        return {
            "online": self.connected,
            "adapter": self.name,
            "mode": self.mode,
            "resolution": f"{width}x{height}",
            "resolution_key": res_key,
            "width": width,
            "height": height,
            "pixel_format": pixel_format,
            "pixel_order": pixel_order,
            "wire_rotation": rot,
            "transport": self._transport_kind,
            "hardware": bool(profile),
            "trcc_running": bool(trcc_procs),
            "trcc_processes": trcc_procs,
            "frames_sent": self._frames_sent,
            "scsi_needs_admin": bool(scsi and not scsi_ready),
            "scsi_ready": scsi_ready,
            "error": self._last_error,
            "consumer": "直连硬件 (WinUSB/SCSI)" if self.mode == "real"
                        else "TRCC / SignalRGB Thermalright LCD Controller",
        }

    # ------------------------------------------------------------------ 硬件连接
    def _reset_hardware(self) -> None:
        with self._hw_lock:
            if self._hw is not None:
                try:
                    self._hw.close()
                except Exception:  # noqa: BLE001
                    pass
            self._hw = None
            self._profile = None

    def _ensure_hardware(self) -> LcdProfile:
        with self._hw_lock:
            if self._hw is not None and self._profile is not None:
                return self._profile
            if not lcd_transport.IS_WIN:
                raise FileNotFoundError("非 Windows 平台，仅支持桥接")
            procs = lcd_transport.list_trcc_processes()
            if procs:
                names = ", ".join(f"{p['name']}({p['pid']})" for p in procs)
                raise RuntimeError(
                    f"TRCC 正在占用屏幕（{names}）。请点击『接管屏幕（结束 TRCC）』，"
                    f"或手动完全退出 TRCC 后重试")
            if self._transport_kind == "bulk":
                hw = WinUsbBulkLcd()
                hw.open()
                hw.handshake()
                profile = hw.profile
            else:
                hw = ScsiLcd()
                hw.connect()
                profile = hw.profile
            if profile is None:
                try:
                    hw.close()
                except Exception:  # noqa: BLE001
                    pass
                raise RuntimeError("未能识别屏幕参数")
            self._hw = hw
            self._profile = profile
            self._detected_resolution_key = normalize_resolution_key(
                profile.width, profile.height, self._default_resolution_key())
            self._last_error = ""
            return profile

    # ------------------------------------------------------------------ 下发
    def _write_bridge(self, target: Dict[str, Any], payload: bytes, profile: Optional[LcdProfile],
                      angle: int, stats: Optional[Dict[str, Any]] = None) -> None:
        try:
            safe_id = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in self.descriptor.id)
            width, height = (profile.width, profile.height) if profile else C.LCD_RESOLUTIONS.get(
                target.get("resolution", "warframe_320"), (320, 320))
            state = {
                "device": self.descriptor.id,
                "name": self.descriptor.name,
                "resolution": target.get("resolution", "warframe_320"),
                "width": width,
                "height": height,
                "frame_bytes": len(payload),
                "pixel_order": target.get("pixel_order", "rgb565_le"),
                "invert_rgb565": bool(target.get("invert_rgb565", False)),
                "mode": self.mode,
                "transport": self._transport_kind,
                "hardware": bool(profile),
                "wire_rotation": angle,
                "frames_sent": self._frames_sent,
                "updated": time.time(),
                **{k: v for k, v in target.items() if k != "invert_rgb565" and not str(k).startswith("_")},
            }
            # 每台屏独立桥接文件，避免两块屏同时刷新时互相覆盖
            self.write_bridge_bytes(f"lcd_frame_{safe_id}.rgb565", payload)
            self.write_bridge_json(f"lcd_state_{safe_id}.json", state)
            # 兼容旧版单文件消费端：仅主屏写入共享 lcd_frame.rgb565 / lcd_state.json
            if self.descriptor.id == "lcd.dynamic_vision" or self.options.get("legacy_bridge"):
                self.write_bridge_bytes("lcd_frame.rgb565", payload)
                self.write_bridge_json("lcd_state.json", state)
        except Exception:  # noqa: BLE001
            pass

    def _actual(self, target: Dict[str, Any], profile: Optional[LcdProfile], mode: str,
                angle: int = 0, note: str = "") -> Dict[str, Any]:
        width, height = (profile.width, profile.height) if profile else C.LCD_RESOLUTIONS.get(
            target.get("resolution", "warframe_320"), (320, 320))
        actual = {
            **target,
            "mode": mode,
            "transport": self._transport_kind,
            "hardware": bool(profile),
            "width": width,
            "height": height,
            "resolution": target.get("resolution"),
            "fbl": profile.fbl if profile else 0,
            "pm": profile.pm if profile else 0,
            "sub": profile.sub if profile else 0,
            "wire_rotation": angle,
            "frames_sent": self._frames_sent,
            "note": note,
        }
        if self._last_error and mode == "real":
            actual["error"] = self._last_error
        return actual

    def _error_payload(self, target: Dict[str, Any], profile: Optional[LcdProfile], message: str) -> bytes:
        logical = lcd_render.render_logical(
            {**target, "content": "text", "text": "MEDIA ERROR"}, {}, None, now=time.time())
        if lcd_render.HAS_PIL:
            logical = lcd_render._render_error_pil(target, message)  # type: ignore[attr-defined]
        payload, _ = encode_wire(logical, profile, target.get("rotation", 0),
                                 target.get("brightness", 100),
                                 bool(target.get("invert_rgb565", False)))
        return payload

    def apply_lcd(self, target: Dict[str, Any], telemetry: Dict[str, Any] | None = None) -> Dict[str, Any]:
        self._telemetry_ref = telemetry if telemetry is not None else {}
        content = target.get("content", "clock")
        media_path = str(target.get("media_path", "") or "").strip()

        # 媒体参数早检查，避免启动线程后才发现错误
        if content in ("image", "gif", "video"):
            if not media_path:
                raise ValueError("请先选择或上传图片 / GIF / 视频素材文件")
            if not Path(media_path).is_file():
                raise ValueError(f"素材文件不存在: {media_path}")
            if content == "video" and not lcd_render.find_ffmpeg():
                raise RuntimeError("播放视频需要 ffmpeg，请安装 ffmpeg 或将其加入 PATH")

        profile: Optional[LcdProfile] = None
        mode = "bridge"
        note = ""
        try:
            profile = self._ensure_hardware()
            mode = "real"
            # 硬件检测到的分辨率与字节序优先，自动修正历史保存的错误档位
            detected_key = normalize_resolution_key(
                profile.width, profile.height, target.get("resolution", self._default_resolution_key()))
            if target.get("resolution") != detected_key:
                note = f"已按硬件实际分辨率校正为 {profile.width}×{profile.height}"
                target["resolution"] = detected_key
            if not profile.jpeg:
                target["pixel_order"] = "rgb565_be" if profile.big_endian else "rgb565_le"
        except FileNotFoundError as exc:
            # 设备离线 / 非 Windows：退化为桥接输出（面板会提示警告）
            self._mode = "bridge"
            mode = "bridge"
            note = f"硬件不可用，仅写入桥接文件：{exc}"
        except Exception:
            self._mode = "real"
            raise

        self._mode = mode
        self._current_target = dict(target)
        self._last_apply_at = time.time()
        self._last_error = ""
        self._last_send_ok = False
        self._frames_sent = 0

        self._stop_worker()

        # 竖屏旋转（90/270）时逻辑画布与硬件原生分辨率互换，编码前再转回原生线序
        worker_target = dict(target)
        rotation = int(target.get("rotation", 0) or 0)
        if profile is not None and profile.width != profile.height and rotation in (90, 270):
            worker_target["_render_size"] = (profile.height, profile.width)

        # 关闭（off）同样使用后台帧流持续下发黑帧，避免屏幕因无帧而回落显示设备 LOGO
        self._stop_event = threading.Event()
        self._first_event = threading.Event()
        self._first_error = ""
        worker = threading.Thread(
            target=self._stream_loop,
            args=(worker_target, profile, self._stop_event, self._first_event),
            name=f"lcd-{self.descriptor.id}", daemon=True)
        self._worker = worker
        worker.start()
        if not self._first_event.wait(timeout=12.0):
            self._stop_worker()
            raise RuntimeError("屏幕首帧渲染/下发超时")
        if self._first_error:
            err = self._first_error
            self._stop_worker()
            raise RuntimeError(f"屏幕帧下发失败: {err}")
        return self._actual(target, profile, mode, self._last_angle, note)

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        ack = bool(self._last_send_ok)
        if self.mode == "bridge":
            safe_id = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in self.descriptor.id)
            saved = self.read_bridge_json(f"lcd_state_{safe_id}.json", {}) or {}
            ack = saved.get("device") == self.descriptor.id
        return {**target, "bridge_ack": ack}

    # ------------------------------------------------------------------ 后台帧流
    def _stop_worker(self) -> None:
        stop = self._stop_event
        worker = self._worker
        self._stop_event = None
        self._worker = None
        if stop is not None:
            stop.set()
        if worker is not None and worker.is_alive():
            worker.join(timeout=2.5)

    def _stream_loop(self, target: Dict[str, Any], profile: Optional[LcdProfile],
                     stop_event: threading.Event, first_event: threading.Event) -> None:
        media = MediaManager()
        fps = max(1, min(30, int(target.get("fps", 10) or 10)))
        period = 1.0 / fps
        first = True
        last_payload: Optional[bytes] = None
        last_send_at = 0.0
        last_bridge_at = 0.0
        error_frame_key: Optional[str] = None
        last_hw_try = 0.0
        send_fail_count = 0
        try:
            while not stop_event.is_set():
                t0 = time.monotonic()
                # 硬件掉线后自动重连（每 1.5s 重试一次）；桥接模式下无硬件时仍继续输出桥接文件
                if (profile is None or self._hw is None) and self.mode != "bridge":
                    if (t0 - last_hw_try) >= 1.5:
                        last_hw_try = t0
                        try:
                            profile = self._ensure_hardware()
                            self._last_error = ""
                        except Exception as exc:  # noqa: BLE001
                            self._last_send_ok = False
                            self._last_error = str(exc)
                            profile = None
                    if profile is None or self._hw is None:
                        stop_event.wait(min(0.5, period))
                        continue
                stats = {**(self._telemetry_ref or {}), **hardware.live_stats()}
                now = time.time()
                effective_target = target
                timeout_min = int(target.get("timeout", 0) or 0)
                if timeout_min > 0 and (now - self._last_apply_at) > timeout_min * 60:
                    effective_target = {**target, "content": "off"}
                try:
                    logical = lcd_render.render_logical(effective_target, stats, media, now=now)
                    payload, angle = encode_wire(
                        logical, profile, target.get("rotation", 0),
                        target.get("brightness", 100),
                        bool(target.get("invert_rgb565", False)))
                    error_frame_key = None
                except Exception as exc:  # noqa: BLE001
                    if first:
                        self._first_error = str(exc)
                        self._last_error = str(exc)
                        self._last_send_ok = False
                        return
                    # 运行中媒体错误：显示错误画面并持续重试
                    self._last_error = str(exc)
                    self._last_send_ok = False
                    key = str(exc)
                    if key != error_frame_key:
                        error_frame_key = key
                    try:
                        payload = self._error_payload(target, profile, str(exc))
                        angle = 0
                        self._write_bridge(target, payload, profile, angle, stats)
                    except Exception:  # noqa: BLE001
                        stop_event.wait(min(1.0, period))
                        continue
                    if not first_event.is_set():
                        first_event.set()
                    stop_event.wait(min(0.8, max(0.15, period)))
                    continue

                self._last_angle = angle
                changed = payload != last_payload
                keepalive_due = (t0 - last_send_at) >= 0.75
                if first or changed or keepalive_due:
                    try:
                        if profile is not None and self._hw is not None:
                            with self._send_lock:
                                self._hw.send_frame(payload)
                        self._last_send_ok = True
                        self._last_error = ""
                        self._frames_sent += 1
                        send_fail_count = 0
                        last_payload = payload
                        last_send_at = t0
                        if first or (t0 - last_bridge_at) >= 0.4:
                            self._write_bridge(target, payload, profile, angle, stats)
                            last_bridge_at = t0
                        if not first_event.is_set():
                            first_event.set()
                    except Exception as exc:  # noqa: BLE001
                        self._last_send_ok = False
                        self._last_error = str(exc)
                        if first:
                            self._first_error = str(exc)
                            if not first_event.is_set():
                                first_event.set()
                            return
                        # 单帧写失败（如 ERROR_GEN_FAILURE 31）先按软失败处理：不拆句柄，
                        # 下一轮重发整帧；连续 3 次仍失败才释放句柄并重新握手/初始化。
                        send_fail_count += 1
                        if send_fail_count >= 3:
                            self._reset_hardware()
                            profile = None
                            send_fail_count = 0
                        stop_event.wait(min(0.12, max(0.04, period * 0.5)))
                        continue
                first = False
                elapsed = time.monotonic() - t0
                wait = period - elapsed
                if wait > 0:
                    stop_event.wait(wait)
        finally:
            try:
                media.close()
            except Exception:  # noqa: BLE001
                pass
            if not first_event.is_set():
                if not self._first_error:
                    self._first_error = self._last_error or "已停止"
                first_event.set()


ADAPTER_CLASS = ThermalrightLcdAdapter
