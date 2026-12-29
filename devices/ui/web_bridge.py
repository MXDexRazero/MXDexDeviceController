"""WebView2 面板与 Python 核心之间的本地 HTTP/JSON 桥接。

仅监听 127.0.0.1 随机端口，HTML 由本服务同源提供，避免跨域与 COM 消息桥复杂度。
提供状态查询、动作分发、素材上传与媒体流（支持 Range）接口。
"""
from __future__ import annotations

import json
import mimetypes
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from .. import about, audio_capture, autostart, battery, constants as C, dependencies, dependency_setup, elevation, gpu_oc, hardware, lcd_render, lcd_transport, preferences, rgb_takeover
from ..core import DeviceManager
from .taskbar_monitor import compute_icon_state, format_taskbar_text

WEBUI_DIR = Path(__file__).resolve().parent / "webui"
RUNTIME_DIR = Path(__file__).resolve().parents[2] / "runtime"
MEDIA_DIR = RUNTIME_DIR / C.LCD_MEDIA_DIR


class WebBridgeServer:
    def __init__(self, mgr: DeviceManager, app: Any):
        self.mgr = mgr
        self.app = app
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # noqa: A002
                pass

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)
                if path in ("/", "/index.html"):
                    body = (WEBUI_DIR / "index.html").read_bytes()
                    self._send(200, body, "text/html; charset=utf-8")
                elif path == "/api/state":
                    self._json(200, outer.state_payload())
                elif path == "/api/stats":
                    self._json(200, outer.stats_payload())
                elif path == "/api/rgb_takeover":
                    self._json(200, outer.takeover_payload())
                elif path == "/api/music":
                    self._json(200, outer.music_live_payload())
                elif path == "/api/about":
                    self._json(200, outer.about_payload())
                elif path == "/api/dependency_setup":
                    self._json(200, {"ok": True, **dependency_setup.get_manager().snapshot()})
                elif path == "/api/media":
                    self._serve_media(query.get("path", [""])[0])
                else:
                    self._json(404, {"ok": False, "error": "Not found"})

            def do_POST(self):
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)
                if path == "/api/upload":
                    try:
                        length = int(self.headers.get("Content-Length", "0") or "0")
                        if length <= 0:
                            raise ValueError("上传内容为空")
                        if length > C.LCD_MEDIA_MAX_BYTES:
                            raise ValueError("文件过大（上限 300 MB）")
                        data = self.rfile.read(length)
                        name = (query.get("name") or ["upload.bin"])[0]
                        result = outer.save_upload(name, data)
                        self._json(200, {"ok": True, "result": result})
                    except Exception as exc:  # noqa: BLE001
                        self._json(400, {"ok": False, "error": str(exc)})
                    return
                if path != "/api/action":
                    self._json(404, {"ok": False, "error": "Not found"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    result = outer.dispatch(data)
                    self._json(200, {"ok": True, "result": result})
                except Exception as exc:  # noqa: BLE001
                    self._json(400, {"ok": False, "error": str(exc),
                                     "need_takeover": "TRCC" in str(exc)})

            def _send(self, code: int, body: bytes, ctype: str, extra: Optional[Dict[str, str]] = None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _json(self, code: int, obj: Dict[str, Any]):
                self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")

            def _serve_media(self, raw_path: str):
                try:
                    path = Path(raw_path)
                    if not path.is_file() or path.suffix.lower() not in C.LCD_MEDIA_EXTENSIONS:
                        self._send(404, b"Not found", "text/plain; charset=utf-8")
                        return
                    size = path.stat().st_size
                    ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
                    start, end = 0, max(0, size - 1)
                    status = 200
                    range_header = self.headers.get("Range")
                    if range_header and range_header.startswith("bytes=") and size > 0:
                        spec = range_header[6:].split(",", 1)[0].strip()
                        first, _, last = spec.partition("-")
                        try:
                            if first:
                                start = max(0, int(first))
                                end = min(size - 1, int(last)) if last else size - 1
                            elif last:
                                start = max(0, size - int(last))
                                end = size - 1
                        except ValueError:
                            start, end = 0, size - 1
                        if start > end or start >= size:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.end_headers()
                            return
                        status = 206
                    length = max(0, end - start + 1)
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(length))
                    self.send_header("Cache-Control", "no-store")
                    if status == 206:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.end_headers()
                    remaining = length
                    with path.open("rb") as fh:
                        fh.seek(start)
                        while remaining > 0:
                            chunk = fh.read(min(65536, remaining))
                            if not chunk:
                                break
                            try:
                                self.wfile.write(chunk)
                            except (BrokenPipeError, ConnectionResetError):
                                break
                            remaining -= len(chunk)
                except OSError:
                    self._send(404, b"Not found", "text/plain; charset=utf-8")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    # ------------------------------------------------------------------ 素材
    def save_upload(self, name: str, data: bytes) -> Dict[str, Any]:
        clean = Path(urllib.parse.unquote(str(name or ""))).name
        clean = "".join(ch for ch in clean if ch not in '<>:"/\\|?*').strip()
        if not clean:
            clean = "upload.bin"
        suffix = Path(clean).suffix.lower()
        if suffix not in C.LCD_MEDIA_EXTENSIONS:
            raise ValueError("仅支持图片(png/jpg/bmp/webp)、GIF 或视频(mp4/webm/mkv/mov/avi) 文件")
        MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        dest = MEDIA_DIR / clean
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        return {
            "path": str(dest),
            "url": "/api/media?path=" + urllib.parse.quote(str(dest)),
            "name": dest.name,
            "size": len(data),
            "ext": suffix,
            "kind": ("video" if suffix in (".mp4", ".webm", ".mkv", ".mov", ".avi", ".m4v")
                     else ("gif" if suffix == ".gif" else "image")),
        }

    # ------------------------------------------------------------------ 状态
    def _device_payload(self, st) -> Dict[str, Any]:
        detail = self.mgr.device_detail(st)
        return {
            "id": st.descriptor.id,
            "name": st.descriptor.name,
            "default_name": self.mgr.default_name(st.descriptor.id),
            "custom_name": self.mgr.custom_name(st.descriptor.id),
            "controllable": self.mgr.is_controllable(st.descriptor.id),
            "fan_group": (self.mgr.in_fan_group(st.descriptor.id)
                          if st.descriptor.category == C.Category.FAN else False),
            "category": st.descriptor.category.value,
            "vendor": st.descriptor.vendor,
            "adapter": st.descriptor.adapter,
            "connection": st.descriptor.connection,
            "hardware_id": st.descriptor.hardware_id,
            "mode": st.mode,
            "online": st.online,
            "online_summary": self.mgr.online_summary(st),
            "can_delete": not st.online,
            "led_count": detail.get("led_count"),
            "fan_rpm": detail.get("fan_rpm"),
            "resolution": detail.get("resolution"),
            "gpu_core_clock": detail.get("gpu_core_clock"),
            "gpu_mem_clock": detail.get("gpu_mem_clock"),
            "gpu_core_offset": detail.get("gpu_core_offset"),
            "gpu_mem_offset": detail.get("gpu_mem_offset"),
            "gpu_applied": bool(detail.get("gpu_applied")),
            "gpu_pending": bool(detail.get("gpu_pending")),
            "control_id": st.descriptor.options.get("control_id", ""),
            "channel": st.descriptor.options.get("channel", ""),
            "temp_source": st.descriptor.options.get("temp_source", ""),
            "target": st.target,
            "actual": st.actual,
            "telemetry": st.telemetry,
            "specs": self.mgr.device_specs(st.descriptor.id),
            "error": st.last_error or str((st.telemetry or {}).get("error") or ""),
        }

    def _battery_payload(self) -> Dict[str, Any]:
        try:
            return battery.snapshot()
        except Exception as exc:  # noqa: BLE001 - 电量读取失败不影响面板其它功能
            return {"updated_at": 0.0, "devices": [],
                    "summary": {"total": 0, "online": 0, "charging": 0, "low": 0},
                    "error": str(exc)}

    def stats_payload(self) -> Dict[str, Any]:
        """轻量遥测接口：与 LCD 帧流实时使用同一份数据（供预览页高频同步）。"""
        telemetry = dict(self.mgr.telemetry)
        try:
            telemetry.update(hardware.live_stats())
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "telemetry": telemetry, "gpu_oc": self.mgr.gpu_state()}

    def about_payload(self) -> Dict[str, Any]:
        """「关于」页面数据：版本号、版本规则、致谢项目与更新日志。"""
        return about.about_payload()

    def state_payload(self) -> Dict[str, Any]:
        self.mgr.refresh()
        s = self.mgr.summary()
        virtual_on = preferences.virtual_devices_enabled()
        support = self.mgr.supported_devices()
        if not virtual_on:
            support = [item for item in support if str(item.get("adapter", "")) != "virtual"]
        trcc_procs = lcd_transport.list_trcc_processes() if lcd_transport.IS_WIN else []
        ffmpeg = lcd_render.find_ffmpeg()
        gpu = self.mgr.gpu_state()
        gpu_state = gpu.get("state") or {}
        gpu_control = {
            "supported": bool(gpu.get("online")),
            "elevated": gpu_oc.is_elevated(),
            "helper_available": bool(gpu_state.get("helper")),
            "writable": bool(gpu_state.get("writable")),
            "needs_admin": bool(gpu_state.get("needs_admin")),
            "simulated": bool(gpu_state.get("simulated")),
            "helper_file": str(gpu_oc.GPU_HELPER_FILE),
            "has_device": bool(gpu),
        }
        taskbar_cfg = preferences.taskbar_monitor()
        low_battery_cfg = preferences.low_battery_settings()
        feature_cfg = preferences.features()
        feature_cfg["taskbar_monitor"] = bool(taskbar_cfg.get("enabled"))
        taskbar_obj = getattr(self.app, "taskbar", None)
        taskbar_running = False
        taskbar_layout = {"state": "stopped", "reason": "", "available_width": 0,
                          "required_width": 0, "visible_items": [], "dropped_items": [],
                          "dropped_labels": []}
        if taskbar_obj is not None:
            try:
                taskbar_running = bool(taskbar_obj.is_running())
            except Exception:  # noqa: BLE001
                taskbar_running = False
            try:
                info = taskbar_obj.layout_info()
                if isinstance(info, dict):
                    taskbar_layout = info
            except Exception:  # noqa: BLE001
                pass
        if not taskbar_cfg.get("enabled"):
            taskbar_layout = {**taskbar_layout, "state": "disabled", "reason": "disabled"}
        return {
            "ok": True,
            "app": {"name": C.APP_NAME, "version": C.APP_VERSION},
            "summary": s,
            "telemetry": s["telemetry"],
            "devices": [
                self._device_payload(st) for st in self.mgr.statuses.values()
                if virtual_on or st.descriptor.adapter != "virtual"
            ],
            "wireless_batteries": self._battery_payload(),
            "rgb_takeover": self.takeover_payload(),
            "music": self.music_payload(include_lists=True),
            "gpu_oc": gpu,
            "gpu_control": gpu_control,
            "support": support,
            "support_file": str(self.mgr.support_path),
            "overrides_file": str(self.mgr.overrides_path),
            "deleted_devices": self.mgr.deleted_devices(),
            "logs": list(self.mgr.logs)[-80:],
            "presets": {k: v["description"] for k, v in C.PRESETS.items()},
            "fan_curves": C.FAN_CURVES,
            "lcd_control": {
                "trcc_running": bool(trcc_procs),
                "trcc_processes": trcc_procs,
                "ffmpeg": bool(ffmpeg),
                "ffmpeg_path": ffmpeg or "",
                "pillow": bool(lcd_render.HAS_PIL),
                "elevated": lcd_transport.is_elevated() if lcd_transport.IS_WIN else False,
                "scsi_ready": lcd_transport.scsi_helper_available() if lcd_transport.IS_WIN else False,
                "scsi_needs_admin": lcd_transport.scsi_needs_admin() if lcd_transport.IS_WIN else False,
                "media_dir": str(MEDIA_DIR),
            },
            "ranges": {
                "rgb_modes": [m.value for m in C.RGBMode],
                "directions": [d.value for d in C.Direction],
                "fan_strategies": [s.value for s in C.FanStrategy],
                "lcd_contents": [c.value for c in C.LCDContent],
                "lcd_gauge_sources": [g.value for g in C.LCDGaugeSource],
                "lcd_monitor_sources": list(C.LCD_MONITOR_SOURCE_KEYS),
                "lcd_monitor_item_keys": list(C.LCD_MONITOR_ITEM_KEYS),
                "lcd_source_device_kinds": dict(C.LCD_SOURCE_DEVICE_KINDS),
                "lcd_text_aligns": list(C.LCD_TEXT_ALIGNS),
                "lcd_info_items": list(C.LCD_INFO_ITEMS),
                "lcd_clock_items": list(C.LCD_CLOCK_ITEMS),
                "lcd_monitor_items": list(C.LCD_MONITOR_ITEMS),
                "lcd_media_fits": list(C.LCD_MEDIA_FITS),
                "lcd_media_items": list(C.LCD_MEDIA_ITEMS),
                "lcd_gauge_max_count": C.LCD_GAUGE_MAX_COUNT,
                "lcd_text_template_max": C.LCD_TEXT_TEMPLATE_MAX_LEN,
                "lcd_font_scale": [C.LCD_FONT_SCALE_MIN, C.LCD_FONT_SCALE_MAX],
                "lcd_font_families": list(C.LCD_FONT_FAMILIES),
                "lcd_font_line_size": [C.LCD_FONT_LINE_SIZE_MIN, C.LCD_FONT_LINE_SIZE_MAX],
                "resolutions": C.LCD_RESOLUTIONS,
                "brightness": [C.RGB_BRIGHTNESS_MIN, C.RGB_BRIGHTNESS_MAX],
                "speed": [C.RGB_SPEED_MIN, C.RGB_SPEED_MAX],
                "led_count": [C.RGB_LED_COUNT_MIN, C.RGB_LED_COUNT_MAX],
                "wave_colors": [C.RGB_WAVE_COLORS_MIN, C.RGB_WAVE_COLORS_MAX],
                "led_colors": [C.RGB_LED_COUNT_MIN, C.RGB_LED_COLORS_MAX],
                "virtual_max_rpm": [C.VIRTUAL_FAN_RPM_MIN, C.VIRTUAL_FAN_RPM_MAX],
                "duty": [C.FAN_DUTY_MIN, C.FAN_DUTY_MAX],
                "stop_temp": [C.FAN_STOP_TEMP_MIN, C.FAN_STOP_TEMP_MAX],
                "hysteresis": [C.FAN_HYSTERESIS_MIN, C.FAN_HYSTERESIS_MAX],
                "min_duty": [C.FAN_MIN_DUTY_MIN, C.FAN_MIN_DUTY_MAX],
                "lcd_fps": [C.LCD_FPS_MIN, C.LCD_FPS_MAX],
                "lcd_timeout": [C.LCD_TIMEOUT_MIN, C.LCD_TIMEOUT_MAX],
                "lcd_rotations": list(C.LCD_ROTATIONS),
                "lcd_text_max": C.LCD_TEXT_MAX_LEN,
                "gauge": [C.LCD_GAUGE_MIN, C.LCD_GAUGE_MAX],
                "gpu_core_offset": [C.GPU_OC_CORE_OFFSET_MIN, C.GPU_OC_CORE_OFFSET_MAX],
                "gpu_mem_offset": [C.GPU_OC_MEM_OFFSET_MIN, C.GPU_OC_MEM_OFFSET_MAX],
                "gpu_voltage": [C.GPU_OC_VOLTAGE_MIN, C.GPU_OC_VOLTAGE_MAX],
                "gpu_power": [C.GPU_OC_POWER_MIN, C.GPU_OC_POWER_MAX],
                "gpu_temp_limit": [C.GPU_OC_TEMP_MIN, C.GPU_OC_TEMP_MAX],
                "gpu_safety": [C.GPU_OC_SAFETY_MIN, C.GPU_OC_SAFETY_MAX],
                "gpu_fan_modes": list(C.GPU_OC_FAN_MODES),
                "gpu_fan_speed": [C.GPU_OC_FAN_SPEED_MIN, C.GPU_OC_FAN_SPEED_MAX],
            },
            "autostart": {"enabled": autostart.is_enabled(),
                          "command": autostart.get_command() or autostart.startup_command()},
            "notifications": {
                "enabled": preferences.notifications_enabled(),
                "low_battery": low_battery_cfg,
                "low_battery_limits": {
                    key: list(bounds) for key, bounds in preferences.LOW_BATTERY_LIMITS.items()
                },
                "options": [
                    {
                        "key": key,
                        "label": label,
                        "description": desc,
                        "enabled": enabled,
                    }
                    for key, (label, desc) in preferences.NOTIFICATION_OPTIONS.items()
                    for enabled in (preferences.notification_option_enabled(key),)
                ],
            },
            "virtual_devices": {"enabled": virtual_on},
            "auto_admin": {
                "enabled": preferences.auto_admin_enabled(),
                "elevated": elevation.is_elevated(),
            },
            "dependencies": {"paths": preferences.dependency_paths()},
            "dependency_setup": dependency_setup.get_manager().snapshot(),
            "nav_order": preferences.nav_order(),
            "features": {
                "enabled": feature_cfg,
                "options": [
                    {
                        "key": key,
                        "label": label,
                        "description": desc,
                        "enabled": bool(feature_cfg.get(key, True)),
                    }
                    for key, (label, desc) in preferences.FEATURE_OPTIONS.items()
                ],
            },
            "taskbar_monitor": {
                "enabled": bool(taskbar_cfg.get("enabled")),
                "running": taskbar_running,
                "preview": format_taskbar_text(s["telemetry"], taskbar_cfg),
                "order": list(taskbar_cfg.get("order") or []),
                "items": [
                    {
                        "key": key,
                        "label": preferences.TASKBAR_ITEM_OPTIONS[key][0],
                        "description": preferences.TASKBAR_ITEM_OPTIONS[key][1],
                        "enabled": bool(taskbar_cfg["items"].get(key)),
                    }
                    for key in (taskbar_cfg.get("order") or [])
                    if key in preferences.TASKBAR_ITEM_OPTIONS
                ],
                # 兼容旧前端/测试读取 options 字段（与 items 同构）
                "options": [
                    {
                        "key": key,
                        "label": preferences.TASKBAR_ITEM_OPTIONS[key][0],
                        "description": preferences.TASKBAR_ITEM_OPTIONS[key][1],
                        "enabled": bool(taskbar_cfg["items"].get(key)),
                    }
                    for key in preferences.TASKBAR_DEFAULT_ORDER
                ],
                "font": {
                    "family": taskbar_cfg.get("font_family"),
                    "size": taskbar_cfg.get("font_size"),
                    "bold": bool(taskbar_cfg.get("font_bold")),
                    "italic": bool(taskbar_cfg.get("font_italic")),
                },
                "font_families": list(preferences.TASKBAR_FONT_FAMILIES),
                "font_limits": [preferences.TASKBAR_FONT_SIZE_MIN,
                                preferences.TASKBAR_FONT_SIZE_MAX],
                "icon": compute_icon_state(s["telemetry"], taskbar_cfg),
                "right_click_passthrough": bool(taskbar_cfg.get("right_click_passthrough", True)),
                "icon_metrics": [
                    {
                        "key": key,
                        "label": label,
                        "description": desc,
                        "letter": letter,
                        "enabled": key == taskbar_cfg.get("icon_metric"),
                    }
                    for key, (label, desc, letter) in preferences.TASKBAR_ICON_METRICS.items()
                ],
                "layout": taskbar_layout,
            },
        }

    def music_payload(self, include_lists: bool = True) -> Dict[str, Any]:
        """音乐律动设置、采集状态与可选音频源列表。"""
        settings = preferences.music_settings()
        reactor = audio_capture.get_reactor()
        payload: Dict[str, Any] = {
            "settings": settings,
            "status": reactor.status(),
            "available": audio_capture.is_available(),
            "backend_error": audio_capture.backend_error(),
            "bands": [
                {"value": key, "label": label}
                for key, label in C.MUSIC_BAND_OPTIONS.items()
            ],
            "color_modes": [
                {"value": key, "label": label}
                for key, label in C.MUSIC_COLOR_MODE_LABELS.items()
            ],
            "source_types": [
                {"value": key, "label": label}
                for key, label in C.MUSIC_SOURCE_TYPE_LABELS.items()
            ],
        }
        if include_lists:
            sources = audio_capture.list_audio_sources()
            payload["devices"] = sources.get("devices", [])
            payload["programs"] = sources.get("programs", [])
        return payload

    def music_live_payload(self) -> Dict[str, Any]:
        payload = self.music_payload(include_lists=False)
        return {"ok": True, **payload}

    def takeover_payload(self) -> Dict[str, Any]:
        """RGB 硬件接管监测快照（面板弹窗轮询使用）。"""
        fn = getattr(self.app, "rgb_takeover_snapshot", None)
        if callable(fn):
            try:
                return fn()
            except Exception:  # noqa: BLE001
                pass
        try:
            return rgb_takeover.detect(self.mgr)
        except Exception as exc:  # noqa: BLE001
            return {"active": False, "devices": [], "processes": [],
                    "signature": "", "message": "", "error": str(exc),
                    "checked_at": time.time()}

    # ------------------------------------------------------------------ 动作
    def dispatch(self, data: Dict[str, Any]) -> Dict[str, Any]:
        action = data.get("action", "")
        mgr = self.mgr
        if action == "rgb":
            dev = data.get("device", "all")
            params = {k: v for k, v in data.items() if k not in ("action", "device")}
            if dev in ("all", "*"):
                ids = mgr.sync_rgb_all(**params)
                modes: Dict[str, int] = {}
                for dev_id in ids:
                    mode = mgr.get(dev_id).mode
                    modes[mode] = modes.get(mode, 0) + 1
                parts = []
                if modes.get("real"):
                    parts.append(f"硬件直控 {modes['real']} 台已生效")
                if modes.get("bridge"):
                    parts.append(f"桥接 {modes['bridge']} 台仅写桥接文件"
                                 f"（需 SignalRGB/Polychrome 等消费端运行才会亮灯）")
                if modes.get("simulated"):
                    parts.append(f"仿真 {modes['simulated']} 台")
                return {"affected": len(ids), "modes": modes, "warn": bool(modes.get("bridge")),
                        "message": f"整机 RGB 已下发：{'；'.join(parts)}"}
            st = mgr.set_rgb(dev, **params)
            if st.mode == "bridge":
                msg = (f"{st.descriptor.name}：已写入桥接文件（bridge 通道不直控硬件，"
                       f"需对应 SignalRGB/Polychrome/原厂灯控运行才会改变实灯）")
                return {"message": msg, "actual": st.actual, "mode": st.mode, "warn": True}
            if st.mode == "simulated":
                return {"message": f"{st.descriptor.name}：仿真设备已更新（仅界面预览）",
                        "actual": st.actual, "mode": st.mode}
            return {"message": f"{st.descriptor.name}：硬件直控指令已下发并确认",
                    "actual": st.actual, "mode": st.mode}
        if action == "music_settings":
            fields = {
                key: data.get(key)
                for key in ("source_type", "source_id", "band", "color_mode",
                            "min_brightness", "max_brightness")
                if key in data and data.get(key) is not None
            }
            settings = preferences.set_music_settings(**fields)
            audio_capture.get_reactor().apply_settings(settings, start=True)
            return {
                "music": self.music_payload(include_lists=True),
                "message": "音乐律动设置已保存，已切换音频采集源",
            }
        if action == "music_refresh":
            sources = audio_capture.list_audio_sources(force=True)
            settings = preferences.music_settings()
            reactor = audio_capture.get_reactor()
            if reactor.is_running():
                reactor.apply_settings(settings, start=True)
            return {
                "music": {
                    **self.music_payload(include_lists=False),
                    "devices": sources.get("devices", []),
                    "programs": sources.get("programs", []),
                },
                "message": f"已刷新音频源列表：{len(sources.get('devices', []))} 个输出设备，"
                           f"{len(sources.get('programs', []))} 个音频程序",
            }
        if action == "fan":
            dev = data.get("device") or "all"
            params = {k: v for k, v in data.items() if k not in ("action", "device")}
            if dev in ("all", "*"):
                ids = mgr.sync_fan_all(**params)
                duties = {i: mgr.get(i).actual.get("computed_duty") for i in ids}
                if not ids:
                    return {"affected": 0, "duties": {},
                            "message": "「全部风扇控制器」列表中没有可应用的控制器"}
                return {"affected": len(ids), "duties": duties,
                        "message": f"已应用到 {len(ids)} 个风扇控制器"}
            st = mgr.set_fan(dev, **params)
            return {"message": f"{st.descriptor.name} 风扇策略已应用",
                    "computed_duty": st.actual.get("computed_duty"),
                    "control_id": st.actual.get("control_id", ""),
                    "channel": st.actual.get("channel", ""),
                    "temperature": st.actual.get("temperature")}
        if action == "lcd":
            dev = data.get("device")
            params = {k: v for k, v in data.items() if k not in ("action", "device")}
            with lcd_transport.elevation_allowed(True):
                st = mgr.set_lcd(dev, **params)
            actual = st.actual or {}
            w, h = actual.get("width"), actual.get("height")
            if st.mode == "real":
                msg = (f"{st.descriptor.name}：已直连硬件实时下发"
                       f"（{actual.get('transport', '')} · {w}×{h} · 刷新 {st.target.get('fps')}fps）")
                if actual.get("note"):
                    msg += f"；{actual['note']}"
                return {"message": msg, "actual": actual, "mode": st.mode,
                        "hardware": True, "resolution": st.target.get("resolution")}
            msg = f"{st.descriptor.name}：硬件未就绪，仅写入桥接文件（{actual.get('note') or '未检测到直连硬件'}）"
            return {"message": msg, "actual": actual, "mode": st.mode, "warn": True, "hardware": False}
        if action == "gpu_oc":
            dev = data.get("device")
            if not dev:
                raise ValueError("缺少 GPU 设备 ID")
            params = {k: v for k, v in data.items() if k not in ("action", "device")}
            st = mgr.set_gpu(dev, **params)
            actual = st.actual or {}
            if actual.get("pending"):
                msg = (f"{st.descriptor.name}：超频设置已应用，请在 {actual.get('safety_seconds')} 秒内点击"
                       f"「确认保留」，否则将自动恢复默认设置")
            else:
                msg = f"{st.descriptor.name}：超频设置已应用并生效"
            return {"message": msg, "actual": actual, "target": st.target,
                    "pending": bool(actual.get("pending")),
                    "applied": bool(actual.get("applied")), "mode": st.mode}
        if action == "gpu_oc_confirm":
            dev = data.get("device")
            if not dev:
                raise ValueError("缺少 GPU 设备 ID")
            st = mgr.confirm_gpu(dev)
            return {"message": f"{st.descriptor.name}：已确认保留当前超频设置",
                    "actual": st.actual, "pending": False}
        if action == "gpu_oc_reset":
            dev = data.get("device")
            if not dev:
                raise ValueError("缺少 GPU 设备 ID")
            st = mgr.reset_gpu(dev)
            return {"message": f"{st.descriptor.name}：已恢复默认设置（频率偏移归零 / 默认功耗与温度 / 自动风扇）",
                    "actual": st.actual, "target": st.target}
        if action == "gpu_oc_grant":
            info = gpu_oc.ensure_gpu_helper(allow_launch=True)
            return {"granted": True, "port": int(info.get("port", 0)),
                    "message": "管理员授权成功：GPU 超频助手已启动，现在可以应用超频设置"}
        if action == "lcd_takeover":
            res = lcd_transport.takeover_trcc()
            still = lcd_transport.trcc_running()
            return {"stopped": bool(res.get("stopped")), "trcc_running": still,
                    "message": res.get("message") or "屏幕接管完成"}
        if action == "lcd_grant_scsi":
            info = lcd_transport.ensure_scsi_helper(allow_launch=True)
            return {"granted": True, "port": int(info.get("port", 0)),
                    "message": "管理员授权成功：寒冰堡垒 2.4 寸屏直连助手已启动，正在重新下发屏幕设置"}
        if action == "lcd_pick_font":
            from .. import lcd_fonts
            res = lcd_fonts.choose_font_dialog(str(data.get("font") or ""))
            if res.get("cancelled"):
                return {"cancelled": True, "message": "已取消字体选择"}
            fam = res.get("font_family") or ""
            return {"font_family": fam, "message": f"已选择系统字体：{fam}"}
        if action == "rgb_takeover":
            snap = None
            snap_fn = getattr(self.app, "rgb_takeover_snapshot", None)
            if callable(snap_fn):
                try:
                    candidate = snap_fn()
                    if isinstance(candidate, dict) and candidate.get("active"):
                        snap = candidate
                except Exception:  # noqa: BLE001
                    snap = None
            res = rgb_takeover.reclaim(mgr, snapshot=snap)
            clear = bool(res.get("reclaimed")) or (
                not res.get("still_active") and not res.get("failed_processes")
                and not res.get("failed_devices"))
            refresh_fn = getattr(self.app, "refresh_rgb_takeover", None)
            if callable(refresh_fn):
                try:
                    refresh_fn(clear=clear)
                except TypeError:
                    try:
                        refresh_fn()
                    except Exception:  # noqa: BLE001
                        pass
                except Exception:  # noqa: BLE001
                    pass
            try:
                if mgr is not None:
                    mgr._log("OK" if not res.get("still_active") else "WARN", "*",
                             res.get("message") or "RGB 灯光控制权处理完成",
                             category="command")
            except Exception:  # noqa: BLE001
                pass
            return res
        if action == "device_control":
            dev = data.get("device") or data.get("id")
            value = bool(data.get("controllable", True))
            st = mgr.set_controllable(dev, value)
            return {"device": st.descriptor.id, "controllable": value,
                    "message": f"{st.descriptor.name}：已{'允许' if value else '禁止'}控制"}
        if action == "fan_group":
            dev = data.get("device") or data.get("id")
            if not dev:
                raise ValueError("缺少风扇控制器 ID")
            value = bool(data.get("included", True))
            st = mgr.set_fan_group(dev, value)
            return {"device": st.descriptor.id, "fan_group": mgr.in_fan_group(st.descriptor.id),
                    "message": f"{st.descriptor.name}：已{'加入' if value else '移出'}「全部风扇控制器」列表"}
        if action == "device_rename":
            dev = data.get("device") or data.get("id")
            st = mgr.rename_device(dev, data.get("name", ""))
            return {"device": st.descriptor.id, "name": st.descriptor.name,
                    "message": f"设备名已修改为：{st.descriptor.name}"}
        if action == "device_reset_name":
            dev = data.get("device") or data.get("id")
            st = mgr.reset_device_name(dev)
            return {"device": st.descriptor.id, "name": st.descriptor.name,
                    "message": f"设备名已重置为：{st.descriptor.name}"}
        if action == "device_delete":
            dev = data.get("device") or data.get("id")
            if not dev:
                raise ValueError("缺少设备 ID")
            mgr.refresh()
            st = mgr.delete_device(dev)
            return {"device": st.descriptor.id, "name": st.descriptor.name,
                    "message": f"已删除离线设备：{st.descriptor.name}（{st.descriptor.id}）"}
        if action == "device_specs":
            dev = data.get("device") or data.get("id")
            if not dev:
                raise ValueError("缺少设备 ID")
            params = {k: data[k] for k in C.VIRTUAL_SPEC_KEYS if k in data}
            st = mgr.set_device_specs(dev, **params)
            mgr.refresh()
            specs = mgr.device_specs(dev)
            w, h = C.LCD_RESOLUTIONS.get(specs.get("resolution", ""), (0, 0))
            return {
                "device": st.descriptor.id,
                "specs": specs,
                "message": (f"{st.descriptor.name} 设备信息已更新：灯珠 {specs['led_count']} 颗 · "
                            f"风扇最大 {specs['max_rpm']} RPM · 显示屏 {w}×{h}"),
            }
        if action == "preset":
            changed = mgr.apply_preset(data["name"])
            return {"affected": len(changed), "message": f"预设 [{data['name']}] 已应用"}
        if action == "autostart":
            if data.get("enable"):
                cmd = autostart.enable()
                return {"message": "已开启开机自启动", "command": cmd}
            autostart.disable()
            return {"message": "已关闭开机自启动"}
        if action == "notifications":
            enabled = preferences.set_notifications(bool(data.get("enable")))
            return {
                "enabled": enabled,
                "message": ("已开启全部桌面通知（将通过系统托盘弹出 Windows 通知）" if enabled
                            else "已关闭全部桌面通知（不再弹出 Windows 通知）"),
            }
        if action == "notification_option":
            key = str(data.get("key", ""))
            enabled = preferences.set_notification_option(key, bool(data.get("enable")))
            label = preferences.NOTIFICATION_OPTIONS[key][0]
            return {
                "key": key,
                "enabled": enabled,
                "message": f"通知「{label}」已{'开启' if enabled else '关闭'}",
            }
        if action == "low_battery_settings":
            settings = preferences.set_low_battery_settings(
                warning_percent=data.get("warning_percent"),
                critical_percent=data.get("critical_percent"),
                repeat_minutes=data.get("repeat_minutes"),
            )
            return {
                "settings": settings,
                "message": (
                    f"低电量提示已更新：低于 {settings['warning_percent']}% 提醒一次，"
                    f"低于 {settings['critical_percent']}% 每 {settings['repeat_minutes']} 分钟重复提醒"
                ),
            }
        if action == "virtual_devices":
            enabled = preferences.set_virtual_devices(bool(data.get("enable")))
            return {
                "enabled": enabled,
                "message": ("已开启虚拟设备（设备管理、控制列表与虚拟设备页将显示仿真设备）" if enabled
                            else "已关闭虚拟设备（设备管理、控制列表与虚拟设备页不再显示仿真设备）"),
            }
        if action == "auto_admin":
            enabled = preferences.set_auto_admin(bool(data.get("enable")))
            elevated = elevation.is_elevated()
            if enabled:
                message = ("已开启自动获取管理员权限（当前已以管理员身份运行）" if elevated else
                           "已开启自动获取管理员权限（下次启动将自动请求管理员权限并连接设备）")
            else:
                message = "已关闭自动获取管理员权限（下次启动将以普通权限运行）"
            return {"enabled": enabled, "elevated": elevated, "message": message}
        if action == "nav_order":
            order = preferences.set_nav_order(data.get("order"))
            return {"order": order, "message": "左侧功能页排序已保存"}
        if action == "feature":
            key = str(data.get("key", ""))
            enabled = preferences.set_feature(key, bool(data.get("enable")))
            label = preferences.FEATURE_OPTIONS[key][0]
            if key == "taskbar_monitor":
                sync = getattr(self.app, "sync_taskbar", None)
                if callable(sync):
                    sync()
                    # 主线程消息循环每 20ms 处理一次启停请求，稍等其完成以便状态查询立刻一致
                    for _ in range(20):
                        taskbar = getattr(self.app, "taskbar", None)
                        if taskbar is None or bool(taskbar.is_running()) == enabled:
                            break
                        time.sleep(0.02)
                return {
                    "key": key,
                    "enabled": enabled,
                    "message": (f"已开启「{label}」功能（左侧显示「{label}」配置页并开始任务栏显示）"
                                if enabled else f"已关闭「{label}」功能（任务栏监控条与配置页隐藏）"),
                }
            return {
                "key": key,
                "enabled": enabled,
                "message": (f"已开启「{label}」功能" if enabled
                            else f"已关闭「{label}」功能（功能页隐藏且不再下发指令，实体设备仍保留显示）"),
            }
        if action == "taskbar_monitor":
            enabled = preferences.set_taskbar_monitor(bool(data.get("enable")))
            sync = getattr(self.app, "sync_taskbar", None)
            if callable(sync):
                sync()
                # 主线程消息循环每 20ms 处理一次启停请求，稍等其完成以便状态查询立刻一致
                for _ in range(20):
                    taskbar = getattr(self.app, "taskbar", None)
                    if taskbar is None or bool(taskbar.is_running()) == enabled:
                        break
                    time.sleep(0.02)
            return {
                "enabled": enabled,
                "message": ("已开启任务栏监控（任务栏显示处理器 / 显卡 / 内存实时状态）" if enabled
                            else "已关闭任务栏监控"),
            }
        if action == "taskbar_option":
            key = str(data.get("key", ""))
            enabled = preferences.set_taskbar_option(key, bool(data.get("enable")))
            sync_opt = getattr(self.app, "sync_taskbar_options", None)
            if callable(sync_opt):
                sync_opt()
            item_key = preferences.TASKBAR_LEGACY_OPTION_ITEMS.get(key, key)
            label = preferences.TASKBAR_ITEM_OPTIONS.get(item_key, (key, ""))[0]
            return {
                "key": item_key,
                "enabled": enabled,
                "message": f"任务栏监控「{label}」已{'显示' if enabled else '隐藏'}",
            }
        if action == "taskbar_item":
            key = str(data.get("key", ""))
            enabled = preferences.set_taskbar_item(key, bool(data.get("enable")))
            sync_opt = getattr(self.app, "sync_taskbar_options", None)
            if callable(sync_opt):
                sync_opt()
            label = preferences.TASKBAR_ITEM_OPTIONS[key][0]
            return {
                "key": key,
                "enabled": enabled,
                "message": f"任务栏监控显示项「{label}」已{'开启' if enabled else '关闭'}",
            }
        if action == "taskbar_order":
            order = preferences.set_taskbar_order(data.get("order"))
            sync_opt = getattr(self.app, "sync_taskbar_options", None)
            if callable(sync_opt):
                sync_opt()
            return {
                "order": order,
                "message": "任务栏监控显示顺序已更新",
            }
        if action == "taskbar_font":
            font = preferences.set_taskbar_font(
                family=data.get("family"), size=data.get("size"),
                bold=data.get("bold"), italic=data.get("italic"))
            sync_opt = getattr(self.app, "sync_taskbar_options", None)
            if callable(sync_opt):
                sync_opt()
            style = []
            if font["font_bold"]:
                style.append("粗体")
            if font["font_italic"]:
                style.append("斜体")
            suffix = (" · " + "/".join(style)) if style else ""
            return {
                "font": font,
                "message": f"任务栏监控字体已更新：{font['font_family']} · {font['font_size']}px{suffix}",
            }
        if action == "taskbar_icon":
            metric = preferences.set_taskbar_icon_metric(data.get("metric"))
            sync_opt = getattr(self.app, "sync_taskbar_options", None)
            if callable(sync_opt):
                sync_opt()
            label, description, letter = preferences.TASKBAR_ICON_METRICS[metric]
            return {
                "metric": metric,
                "letter": letter,
                "message": f"任务栏图标指标已切换为「{label}」（{description}；≤50 蓝 / 51–75 橙 / >75 红）",
            }
        if action == "taskbar_right_click":
            enabled = preferences.set_taskbar_right_click_passthrough(bool(data.get("enable")))
            sync_opt = getattr(self.app, "sync_taskbar_options", None)
            if callable(sync_opt):
                sync_opt()
            return {
                "enabled": enabled,
                "message": ("任务栏监控右键菜单已关闭：右键监控条将直接交给任务栏（不弹出监控菜单）" if enabled
                            else "任务栏监控右键菜单已开启：右键监控条可打开监控菜单（打开控制面板 / 隐藏任务栏监控 / 退出程序）"),
            }
        if action == "check_dependencies":
            result = dependencies.check_all()
            summary = result["summary"]
            return {
                **result,
                "message": (f"依赖检查完成：可用 {summary['ok']}/{summary['total']} 项"
                            + (f"，必需依赖缺失 {summary['missing_required']} 项" if summary["missing_required"] else "")),
            }
        if action == "set_dependency_path":
            key = str(data.get("key", ""))
            if key not in preferences.DEPENDENCY_PATH_KEYS:
                raise ValueError(f"未知依赖路径项: {key}")
            raw = str(data.get("path") or "").strip().strip('"')
            path = ""
            if raw:
                expanded = os.path.expandvars(os.path.expanduser(raw))
                target = Path(expanded)
                if not target.is_file():
                    raise ValueError(f"路径不存在或不是文件: {expanded}")
                path = str(target.resolve())
            saved = preferences.set_dependency_path(key, path)
            label = dependencies.dependency_name(key)
            if saved:
                message = f"已保存「{label}」依赖路径：{saved}（即时生效；已加载的 DLL 需重启程序）"
            else:
                message = f"已清除「{label}」自定义路径，恢复自动查找"
            return {"key": key, "path": saved, "message": message}
        if action == "dependency_setup_refresh":
            snap = dependency_setup.get_manager().refresh()
            missing = [it["name"] for it in snap["items"] if not it["found"]]
            return {
                "dependencies": snap,
                "message": ("依赖自动识别完成：全部依赖已就绪" if not missing
                            else "自动识别完成，仍缺少：" + "、".join(missing)),
            }
        if action == "dependency_setup_dismiss":
            preferences.set_dependency_setup_done(True)
            return {
                "dependencies": dependency_setup.get_manager().snapshot(),
                "message": "已跳过本次依赖检查，可稍后在「设置 → 依赖检查」中处理",
            }
        if action == "dependency_install":
            dep_id = str(data.get("id") or "")
            snap = dependency_setup.get_manager().start_install(dep_id)
            item = next((it for it in snap["items"] if it["id"] == dep_id), None)
            name = item["name"] if item else dep_id
            return {
                "dependencies": snap,
                "message": (f"{name} 已就绪" if item and item["found"]
                            else f"开始下载并自动安装 {name}…"),
            }
        if action == "dependency_install_all":
            snap = dependency_setup.get_manager().start_install_all()
            return {"dependencies": snap, "message": "已开始下载并自动安装全部缺失依赖…"}
        if action == "dependency_cancel":
            dep_id = str(data.get("id") or "")
            snap = dependency_setup.get_manager().cancel_download(dep_id)
            return {"dependencies": snap, "message": "已停止下载"}
        if action == "dependency_manual_download":
            dep_id = str(data.get("id") or "")
            res = dependency_setup.get_manager().manual_download(dep_id)
            return res
        if action == "dependency_set_path":
            dep_id = str(data.get("id") or "")
            res = dependency_setup.get_manager().set_manual_path(dep_id, data.get("path"))
            return res
        if action == "refresh":
            mgr.refresh()
            return {"message": "已刷新"}
        if action == "battery_refresh":
            snap = battery.snapshot(force=True)
            summary = snap.get("summary") or {}
            return {
                "message": (f"无线设备电量已刷新（{summary.get('online', 0)}/{summary.get('total', 0)} 台在线）"),
                "batteries": snap,
            }
        if action == "background":
            self.app.hide_to_background()
            return {"message": "已转入后台运行"}
        if action == "show":
            self.app.show_panel()
            return {"message": "已打开面板"}
        if action == "exit":
            self.app.request_exit()
            return {"message": "正在退出"}
        raise ValueError(f"未知操作: {action}")
